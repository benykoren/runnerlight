"""`runhold demo`: the dashboard with made-up jobs. No GitLab, no network, no installation."""
import datetime
import os
import random
import tempfile
import time

from .config import Config
from .store import Store
from .watcher import Watcher

PROJECTS = {7: "shop/checkout", 8: "shop/catalog", 9: "platform/images"}
NAMES = ("unit-tests", "build-image", "lint", "integration-tests", "package")
SIZE = 6


class Made:
    """Two weeks of a team whose runners are a little too few: jobs come in office hours and queue for 6 places."""

    def __init__(self, now):
        dice, self.now, self.jobs = random.Random(4), now, {}
        ready, free, number = now - 14 * 86400, [0.0] * SIZE, 100
        while True:
            hour = datetime.datetime.fromtimestamp(ready)
            busy = hour.weekday() not in (4, 5) and 8 <= hour.hour < 19
            ready += dice.expovariate(1 / (75.0 if busy else 1500.0))
            if ready > now - 60:
                break
            seconds = dice.lognormvariate(5.6, 0.75)
            free.sort()
            start = max(ready + 4, free[0])
            free[0] = start + seconds
            number += 1
            if start + seconds < now - 30:
                luck = dice.random()
                self.add(number, "failed" if luck < 0.07 else "success", ready, start, seconds,
                         None if luck >= 0.07 else "runner_system_failure" if luck < 0.012 else "script_failure")
        for place in range(SIZE):
            number += 1
            self.add(number, "running", now - 900 - place * 40, now - 60 - place * 130)
        for waited in (1120, 610, 140):
            number += 1
            self.add(number, "pending", now - waited)
        self.stuck = number - 5
        self.memory = max(n for n, j in self.jobs.items() if j["failure_reason"] == "script_failure")

    def add(self, number, status, ready, start=None, seconds=None, reason=None):
        iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat() if t else None
        project = 7 + number % 3
        self.jobs[number] = {
            "id": number, "status": status, "name": NAMES[number * 7 % 5], "stage": "test", "ref": "main" if number % 4 else "release-4.2",
            "tag_list": ["docker"], "created_at": iso(ready), "started_at": iso(start), "finished_at": iso(start + seconds) if seconds else None,
            "queued_duration": (start or self.now) - ready, "duration": seconds, "failure_reason": reason, "web_url": "", "project": project,
            "runner": {"description": "build-0%d" % (1 + number % 2)} if start else None}

    def group_projects(self, _):
        return [{"id": i, "path_with_namespace": n} for i, n in PROJECTS.items()]

    def some(self, project, *states):
        return sorted((j for j in self.jobs.values() if j["project"] == project and j["status"] in states), key=lambda j: -j["id"])

    def open_jobs(self, project):
        return self.some(project, "pending", "running")

    def finished_jobs(self, project, page=1):
        return self.some(project, "success", "failed")[(page - 1) * 100:page * 100]

    def job(self, _, number):
        return self.jobs[number]

    def notes(self):
        return {self.stuck: "No node takes it: 0/3 nodes are available: 3 Insufficient memory",
                self.memory: "Ran out of memory in container build (limit 2Gi)"}


def config(port, folder=None):
    folder = folder or tempfile.mkdtemp(prefix="runhold-demo-")
    path = os.path.join(folder, "runhold.ini")
    with open(os.path.join(folder, "token"), "w") as out:
        out.write("demo")
    with open(path, "w") as out:
        out.write("[gitlab]\nurl = https://gitlab.example.com\ntoken_file = %s/token\ngroups = demo\n[runner]\nmetrics_urls = http://build-01:9252/metrics\n"
                  "[web]\nlisten = 127.0.0.1:%d\n[storage]\ndata_dir = %s\n" % (folder, port, folder))
    return Config(path)


def watcher(settings):
    made = Made(time.time())
    out = Watcher(settings, Store(settings.data_dir), gitlab=made, metrics=lambda _: {
        "version": "19.7.0", "concurrent": SIZE, "running": SIZE, "machines": None})
    out._kube = made
    out.run = lambda stop, after=None: (out.look(), stop.wait())  # one look: made-up jobs do not move
    return out
