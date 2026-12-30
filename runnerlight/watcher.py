"""Asks GitLab and the runners what is going on, keeps it, and decides what deserves an alert."""
import datetime
import logging
import threading
import time

from . import advise, cost, licence, load
from .gitlab import GitLab, GitLabError, read_metrics
from .kube import MEMORY, Kubernetes
from .sites import ask as ask_site

log = logging.getLogger("runnerlight")

# Failures of the machinery, not of the code under test.
MACHINERY = {
    "runner_system_failure": "the runner itself failed",
    "stuck_or_timeout_failure": "no runner took it in time, or it stopped answering",
    "scheduler_failure": "GitLab could not schedule it",
    "runner_unsupported": "the runner is too old for this job",
    "stale_schedule": "it waited too long and was dropped",
}
# Answers about one project or group. Anything else means GitLab itself is in trouble.
ONE_PROJECT = (403, 404)
PROJECTS_EVERY = 600
FORGET_EVERY = 3600
BACK_DAYS, BACK_PAGES, BACK_SECONDS = 14, 30, 40


def moment(text):
    if not text:
        return None
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def minutes(seconds):
    total = max(0, int(seconds // 60))
    if total < 60:
        return "%d min" % total
    return "%d h %02d min" % (total // 60, total % 60)


def row_of(raw, project_id, project, before, now, note=None):
    """One job as GitLab tells it, as the row we keep."""
    status = str(raw.get("status") or "unknown")
    queued = raw.get("queued_duration")
    if status == "pending":
        # created_at is when the pipeline was made; a job of a late stage did not wait since then.
        if queued is not None:
            since = now - float(queued)
        else:
            since = before["waiting_since"] if before and before["waiting_since"] else now
    else:
        since = before["waiting_since"] if before else None
    runner = raw.get("runner") or {}
    url = str(raw.get("web_url") or "")
    return {
        "project_id": project_id, "job_id": int(raw["id"]), "project": project,
        "name": str(raw.get("name") or ""), "stage": str(raw.get("stage") or ""), "ref": str(raw.get("ref") or ""),
        "status": status, "tags": ", ".join(str(t) for t in raw.get("tag_list") or []),
        "runner": str(runner.get("description") or ""), "reason": str(raw.get("failure_reason") or ""),
        "url": url if url.startswith(("http://", "https://")) else "",
        "waiting_since": since, "started_at": moment(raw.get("started_at")),
        "finished_at": moment(raw.get("finished_at")),
        "waited": float(queued) if queued is not None else None,
        "ran": float(raw["duration"]) if raw.get("duration") is not None else None, "updated_at": now,
        "note": note}


class Watcher:
    def __init__(self, config, store, gitlab=None, metrics=read_metrics, site=ask_site):
        self.config, self.store = config, store
        self.gitlab = gitlab or GitLab(config.gitlab_url, config.token, config.ca_file)
        self._metrics, self._site = metrics, site
        self._kube = Kubernetes(config) if config.namespaces else None
        self._projects, self._projects_at = {}, 0
        self._forgot_at = 0
        self._advice, self._advice_at = None, 0
        self._misses = {}
        self._used_at = None
        self._load, self._load_at = [], 0
        self._lock = threading.Lock()
        self._state = {"checked_at": None, "problem": "", "warnings": [], "runners": [], "projects": 0,
                       "why_waiting": "", "sites": [], "licence": licence.state(config, 0), "advice": None, "looking_back": "", "cost": None, "load": []}

    def state(self):
        with self._lock:
            return dict(self._state)

    def _find_projects(self, now, warnings):
        if self._projects and now - self._projects_at < PROJECTS_EVERY:
            return
        found, failed = {}, False
        for name in self.config.projects:
            try:
                raw = self.gitlab.project(name)
                found[int(raw["id"])] = str(raw["path_with_namespace"])
            except GitLabError as error:
                if error.status not in ONE_PROJECT:
                    raise
                failed = True
                warnings.append("Project %s: %s" % (name, error))
        for name in self.config.groups:
            try:
                for raw in self.gitlab.group_projects(name):
                    found[int(raw["id"])] = str(raw["path_with_namespace"])
            except GitLabError as error:
                if error.status not in ONE_PROJECT:
                    raise
                failed = True
                warnings.append("Group %s: %s" % (name, error))
        self._projects = found
        # With a problem, look again on the next round so that the warning stays until it is fixed.
        self._projects_at = 0 if failed else now

    def _read_jobs(self, now, warnings, notes):
        """Returns the projects that were read, so that jobs of the others are left as they were."""
        known = {}
        for job in self.store.open_jobs():
            known.setdefault(job["project_id"], {})[job["job_id"]] = job
        for project_id in set(known) - set(self._projects):
            for job_id in known[project_id]:
                self.store.drop_job(project_id, job_id)
        for project_id, project in self._projects.items():
            before = known.get(project_id, {})
            try:
                raws = {int(r["id"]): r for r in self.gitlab.finished_jobs(project_id)}
                raws.update({int(r["id"]): r for r in self.gitlab.open_jobs(project_id)})
                for job_id in set(before) - set(raws):
                    try:
                        raws[job_id] = self.gitlab.job(project_id, job_id)
                    except GitLabError as error:
                        if error.status != 404:
                            raise
                        self.store.drop_job(project_id, job_id)
            except GitLabError as error:
                if error.status not in ONE_PROJECT:
                    raise
                warnings.append("%s: %s" % (project, error))
                continue
            rows = [row_of(r, project_id, project, before.get(i), now, notes.get(i)) for i, r in raws.items()]
            self.store.save_jobs(rows)
            for row in rows:
                self._note_failure(row, now)

    def _look_back(self, now):
        """Two weeks of finished jobs, read once per project, so that the first day already has something to say.
        Works in short turns between the usual rounds."""
        began, left = time.monotonic(), [i for i in self._projects if not self.store.fact("back:%d" % i)]
        for done, project_id in enumerate(left):
            page = int(self.store.fact("back-page:%d" % project_id) or 1)
            while page <= BACK_PAGES:
                if time.monotonic() - began > BACK_SECONDS:
                    return "Reading the last two weeks: %d projects to go." % (len(left) - done)
                raws = self.gitlab.finished_jobs(project_id, page)
                self.store.save_jobs([row_of(r, project_id, self._projects[project_id], None, now) for r in raws])
                oldest = min((moment(r.get("created_at")) or now for r in raws), default=0)
                page += 1
                self.store.set_fact("back-page:%d" % project_id, page)
                if len(raws) < 100 or oldest < now - BACK_DAYS * 86400:
                    break
            self.store.set_fact("back:%d" % project_id, int(now))
        return ""

    def _advise(self, now, slots):
        if self._advice is None or now - self._advice_at > 3600 or self._advice["size"] != slots:
            self._advice = advise.advice(self.store.finished(now - advise.DAYS * 86400), slots)
            self._advice_at = now
        return self._advice

    def _note_failure(self, row, now):
        if row["status"] != "failed" or row["reason"] not in MACHINERY:
            return
        # Only what happened lately: starting Runnerlight for the first time must not send last month's failures.
        if not row["finished_at"] or now - row["finished_at"] > 900:
            return
        key = "failure:%d:%d" % (row["project_id"], row["job_id"])
        if not self.store.alert_known(key):
            self.store.open_alert(key, "failure", "%s / %s failed, and not because of its code: %s." % (
                row["project"], row["name"], MACHINERY[row["reason"]]), row["url"], now)
            self.store.close_alert(key, now)

    def _read_runners(self, now):
        runners = []
        for url in self.config.metrics_urls:
            key = "runner:" + url
            try:
                seen = self._metrics(url)
                self._misses[url] = 0
                self.store.close_alert(key, now)
                runners.append(dict(seen, url=url, up=True, problem=""))
            except GitLabError as error:
                # One miss can be a restart. Two in a row is news.
                self._misses[url] = self._misses.get(url, 0) + 1
                if self._misses[url] >= 2:
                    self.store.open_alert(key, "runner", "The runner at %s does not answer: %s." % (url, error), "", now)
                runners.append({"url": url, "up": False, "problem": str(error), "version": "",
                                "concurrent": None, "running": 0, "machines": None})
        return runners

    def _count_use(self, now, runners):
        """What the runners were doing since the last round. A gap, or a runner that does not answer, is not counted."""
        last, self._used_at = self._used_at, None
        if not runners or not all(r["up"] for r in runners):
            return
        self._used_at = now
        if last and 0 < now - last <= max(300, 3 * self.config.poll_seconds):
            self.store.add_use(now, now - last, sum(r["concurrent"] or 0 for r in runners), sum(r["running"] for r in runners),
                               sum(r["machines"] or 0 for r in runners))

    def why_waiting(self, runners):
        """The likeliest reason that jobs wait, from what this machine can see."""
        if not runners:
            return ""
        up = [r for r in runners if r["up"]]
        if not up:
            return "no watched runner answers"
        if all(r["concurrent"] and r["running"] >= r["concurrent"] for r in up):
            return "every watched runner is full (%d of %d jobs)" % (
                sum(r["running"] for r in up), sum(r["concurrent"] for r in up))
        return "watched runners have room, so check that a runner has the job's tags and may run this branch"

    def _read_pods(self, warnings):
        if not self._kube:
            return {}
        try:
            return self._kube.notes()
        except GitLabError as error:
            warnings.append(str(error))
            return {}

    def _read_sites(self, now, paid):
        """Other Runnerlights, each asked for its summary. A paid feature."""
        found = []
        for site in self.config.sites if paid else ():
            key = "site:" + site["name"]
            try:
                found.append(dict(self._site(site), name=site["name"], url=site["url"], up=True))
                self._misses[key] = 0
                self.store.close_alert(key, now)
            except GitLabError as error:
                self._misses[key] = self._misses.get(key, 0) + 1
                if self._misses[key] >= 2:
                    self.store.open_alert(key, "site", "Site %s does not answer: %s." % (site["name"], error), "", now)
                found.append({"name": site["name"], "url": site["url"], "up": False, "problem": str(error)})
        return found

    def _judge(self, now, runners):
        why = self.why_waiting(runners)
        wanted = set()
        for job in self.store.open_jobs():
            where = "%s / %s" % (job["project"], job["name"])
            if job["status"] == "pending" and job["waiting_since"]:
                waited = now - job["waiting_since"]
                if waited >= self.config.waiting_minutes * 60:
                    key = "waiting:%d:%d" % (job["project_id"], job["job_id"])
                    wanted.add(key)
                    self.store.open_alert(key, "waiting", "%s has waited %s for a runner%s." % (
                        where, minutes(waited), ": " + why if why else ""), job["url"], now)
            elif job["status"] == "running" and job["started_at"]:
                ran = now - job["started_at"]
                # GitLab calls a job running from the moment a runner took it, even while its pod cannot start.
                if job["note"] and not job["note"].startswith(MEMORY) and ran >= self.config.waiting_minutes * 60:
                    key = "pod:%d:%d" % (job["project_id"], job["job_id"])
                    wanted.add(key)
                    self.store.open_alert(key, "pod", "%s is stuck in Kubernetes for %s. %s." % (
                        where, minutes(ran), job["note"]), job["url"], now)
                if ran >= self.config.running_minutes * 60:
                    key = "long:%d:%d" % (job["project_id"], job["job_id"])
                    wanted.add(key)
                    self.store.open_alert(key, "long", "%s has been running for %s." % (where, minutes(ran)),
                                          job["url"], now)
        for alert in self.store.alerts_open():
            if alert["kind"] in ("waiting", "long", "pod") and alert["key"] not in wanted:
                self.store.close_alert(alert["key"], now)

    def look(self, now=None):
        """One round. Never raises for a problem on the other side: the dashboard says it instead."""
        now = now or time.time()
        warnings, problem = [], ""
        runners = self._read_runners(now)
        self._count_use(now, runners)
        try:
            self._find_projects(now, warnings)
            self._read_jobs(now, warnings, self._read_pods(warnings))
            self._misses["gitlab"] = 0
            self.store.close_alert("gitlab", now)
        except GitLabError as error:
            problem = str(error)
            self._misses["gitlab"] = self._misses.get("gitlab", 0) + 1
            if self._misses["gitlab"] >= 2:
                self.store.open_alert("gitlab", "gitlab", "Runnerlight cannot read GitLab: %s." % problem, "", now)
        if not problem:
            self._judge(now, runners)
        if now - self._forgot_at > FORGET_EVERY:
            self.store.forget_before(now - self.config.keep_days * 86400)
            self._forgot_at = now
        looking_back = ""
        if not problem:
            try:
                looking_back = self._look_back(now)
            except GitLabError as error:
                looking_back = "The last two weeks could not be read yet: %s." % error
        room = sum(r["concurrent"] or 0 for r in runners)
        slots = max(room,
                    sum(j["status"] == "running" for j in self.store.open_jobs()))
        rights = licence.state(self.config, slots, now)
        if (self.config.sites or self.config.sso) and not rights["paid"]:
            warnings.append("Several sites and single sign-on need a licence; they are off.")
        sites = self._read_sites(now, rights["paid"])
        advice = None if looking_back else self._advise(now, room)
        if now - self._load_at >= 300 or looking_back:
            self._load, self._load_at = load.hours(self.config, self.store, room, now), now
        with self._lock:
            self._state = {"checked_at": now if not problem else self._state["checked_at"], "problem": problem,
                           "warnings": warnings, "runners": runners, "projects": len(self._projects),
                           "why_waiting": self.why_waiting(runners), "sites": sites, "licence": rights,
                           "advice": advice, "looking_back": looking_back,
                           "cost": cost.figures(self.config, self.store, room, now, advice), "load": self._load}

    def run(self, stop, after=lambda: None):
        while not stop.is_set():
            try:
                self.look()
                after()
            except Exception:  # one bad answer must not end the watching
                log.exception("this round failed; trying again")
                with self._lock:
                    self._state = dict(self._state, problem="Runnerlight hit an unexpected error; see its log.")
            stop.wait(self.config.poll_seconds)
