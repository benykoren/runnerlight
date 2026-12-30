#!/usr/bin/env python3
"""Runnerlight against a real GitLab and a real runner, both in docker on this machine. Takes about ten minutes.

  VERSION=19.7.0 python3 tests/real/gitlab.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

TOP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, TOP)
from runnerlight import cost, load  # noqa: E402
from runnerlight.config import Config  # noqa: E402
from runnerlight.gitlab import read_metrics  # noqa: E402
from runnerlight.store import Store  # noqa: E402
from runnerlight.watcher import MACHINERY, Watcher  # noqa: E402

VERSION = os.environ.get("VERSION", "19.7.0")
URL = "http://127.0.0.1:8929"
METRICS = "http://127.0.0.1:9252/metrics"
OMNIBUS = ("external_url 'http://runnerlight-gitlab'; puma['worker_processes'] = 0; sidekiq['concurrency'] = 5; "
           "prometheus_monitoring['enable'] = false; gitlab_rails['initial_root_password'] = 'Throwaway-%s'" % os.urandom(8).hex())
JOBS = """
default: {image: "alpine:3.22"}
variables: {GIT_STRATEGY: none}
long: {parallel: 4, script: ["sleep 60"]}
wrong: {script: ["exit 3"]}
no-image: {image: "alpine:there-is-no-such-tag", script: ["true"]}
nobody: {tags: [no-runner-has-this], script: ["true"]}
"""


def sh(*command, **more):
    print("+", " ".join(command)[:160], flush=True)
    return subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE, **more).stdout.strip()


def api(method, path, token, body=None):
    request = urllib.request.Request(URL + "/api/v4" + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"PRIVATE-TOKEN": token, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as answer:
        return json.load(answer)


def until(what, test, seconds, every=5):
    limit = time.time() + seconds
    while time.time() < limit:
        found = test()
        if found:
            print("ok  ", what, flush=True)
            return found
        time.sleep(every)
    raise SystemExit("FAIL %s, after %d s" % (what, seconds))


def want(what, ok, shown=""):
    print("%s %s %s" % ("ok  " if ok else "FAIL", what, shown), flush=True)
    if not ok:
        raise SystemExit(1)


def awake():
    try:
        urllib.request.urlopen(URL + "/api/v4/version", timeout=10)
    except urllib.error.HTTPError as error:
        return error.code == 401  # it answers, and wants a token
    except OSError:
        return False


def main():
    folder = tempfile.mkdtemp()
    sh("docker", "network", "create", "runnerlight")
    sh("docker", "run", "-d", "--name", "runnerlight-gitlab", "--network", "runnerlight", "-p", "127.0.0.1:8929:80", "--shm-size", "256m",
       "-e", "GITLAB_OMNIBUS_CONFIG=" + OMNIBUS, "gitlab/gitlab-ce:%s-ce.0" % VERSION)
    until("GitLab answers", awake, 900)
    made = sh("docker", "exec", "runnerlight-gitlab", "gitlab-rails", "runner", """
      root = User.find_by_username('root')
      [%w[api], %w[read_api]].each { |s| puts 'TOKEN ' + root.personal_access_tokens.create!(name: s[0], scopes: s, expires_at: 7.days.from_now).token }""")
    admin, reader = [line.split()[1] for line in made.splitlines() if line.startswith("TOKEN ")]

    group = api("POST", "/groups", admin, {"name": "team", "path": "team"})
    project = api("POST", "/projects", admin, {"name": "app", "namespace_id": group["id"]})
    runner = api("POST", "/user/runners", admin, {"runner_type": "group_type", "group_id": group["id"], "description": "build-1", "run_untagged": True})
    os.makedirs(folder + "/runner")
    with open(folder + "/runner/config.toml", "w") as out:
        out.write('concurrent = 2\ncheck_interval = 3\nlisten_address = ":9252"\n[[runners]]\nname = "build-1"\nurl = "http://runnerlight-gitlab"\ntoken = "%s"\n'
                  'executor = "docker"\n[runners.docker]\nimage = "alpine:3.22"\nnetwork_mode = "runnerlight"\n' % runner["token"])
    sh("docker", "run", "-d", "--name", "runnerlight-runner", "--network", "runnerlight", "-p", "127.0.0.1:9252:9252", "-v", folder + "/runner:/etc/gitlab-runner",
       "-v", "/var/run/docker.sock:/var/run/docker.sock", "gitlab/gitlab-runner:v" + VERSION)

    with open(folder + "/token", "w") as out:
        out.write(reader)  # Runnerlight gets the token that can only read
    with open(folder + "/runnerlight.ini", "w") as out:
        out.write("[gitlab]\nurl = %s\ntoken_file = %s/token\ngroups = team\npoll_seconds = 5\n[runner]\nmetrics_urls = %s\n[cost]\nmonth = 1000\n"
                  "[storage]\ndata_dir = %s/data\n" % (URL, folder, METRICS, folder))

    def shows():
        try:
            return read_metrics(METRICS)
        except Exception:
            return None
    seen = until("the runner shows its numbers", shows, 60, 2)
    want("the runner says its version and size", (seen["version"], seen["concurrent"]) == (VERSION, 2), seen)
    said = subprocess.run([sys.executable, TOP + "/main.py", "--config", folder + "/runnerlight.ini", "check"], capture_output=True, text=True).stdout
    print(said)
    want("`runnerlight check` reads GitLab, the group and the runner", said.count("PROBLEM") == 1 and "PROBLEM  dashboard password" in said and "group team: 1 projects" in said)

    config = Config(folder + "/runnerlight.ini")
    store = Store(config.data_dir)
    watcher = Watcher(config, store)
    watcher.look()
    want("an empty project is no problem", not watcher.state()["problem"] and not watcher.state()["warnings"], watcher.state()["warnings"])
    api("POST", "/projects/%d/repository/commits" % project["id"], admin, {
        "branch": project.get("default_branch") or "main", "commit_message": "work",
        "actions": [{"action": "create", "file_path": ".gitlab-ci.yml", "content": JOBS}]})

    full = []

    def watched():
        watcher.look()
        state, jobs = watcher.state(), store.open_jobs()
        if state["problem"]:
            raise SystemExit("FAIL " + state["problem"])
        busy = [j for j in jobs if j["status"] == "running"]
        if len(busy) == 2 and "every watched runner is full (2 of 2" in state["why_waiting"]:
            full.append(len(jobs))
        return [j["name"] for j in jobs] == ["nobody"] and state["runners"][0]["running"] == 0
    until("all jobs but the one that no runner may take are done", watched, 900)
    want("it saw the runner full while others waited", full, "%d rounds, up to %d open jobs" % (len(full), max(full, default=0)))
    want("it says what holds the last one", "check that a runner has the job's tags" in watcher.state()["why_waiting"])

    rows = {}
    for row in store._rows("SELECT * FROM jobs"):
        rows.setdefault(row["name"].split(" ")[0], []).append(row)
        print("    %-10s %-8s %-28s waited %-7s ran %-7s on %s" % (row["name"], row["status"], row["reason"], row["waited"], row["ran"], row["runner"]))
    long = rows["long"]
    want("four long jobs ran about a minute", len(long) == 4 and all(j["status"] == "success" and 58 < j["ran"] < 120 for j in long))
    want("the last of them waited for a place", max(j["waited"] for j in long) > 40, max(j["waited"] for j in long))
    want("they carry the runner's name", {j["runner"] for j in long} == {"build-1"}, {j["runner"] for j in long})
    want("a failing script is the code's fault", rows["wrong"][0]["reason"] == "script_failure")
    want("a missing image is not called a broken script", rows["no-image"][0]["status"] == "failed" and rows["no-image"][0]["reason"] != "script_failure",
         "%s, %s" % (rows["no-image"][0]["reason"], "machinery" if rows["no-image"][0]["reason"] in MACHINERY else "not machinery"))
    now = time.time()
    hours, use = load.hours(config, store, 2, now), store.use_since(now - 7200)
    busy = sum(j["ran"] for one in rows.values() for j in one if j["ran"])
    want("the runner's own numbers and the jobs tell the same story", 0.6 * busy < use["busy"] < 1.6 * busy + 60, "jobs %d s, runner %d s" % (busy, use["busy"]))
    want("the graph has them", hours and max(h["busy"] for h in hours) > 0)
    figures = cost.figures(config, store, 2, now)
    want("the project has a price", 0 < figures["projects"][project["id"]] < 5, figures)
    store.close()
    print("\nRunnerlight works with GitLab %s and its runner." % VERSION)


if __name__ == "__main__":
    main()
