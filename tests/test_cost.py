"""What the runners cost: prices, empty places, jobs elsewhere, and what is said when too little is known."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
from runnerlight import cost, load, report  # noqa: E402
from runnerlight.config import Config, ConfigError  # noqa: E402
from runnerlight.store import Store  # noqa: E402
from runnerlight.gitlab import GitLabError  # noqa: E402
from runnerlight.watcher import Watcher  # noqa: E402

NOW = 1_800_000_000.0
WEEK = 7 * 86400


class Costs(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.store = Store(self.folder)
        self.addCleanup(self.store.close)

    def config(self, prices):
        path = os.path.join(self.folder, "runnerlight.ini")
        with open(path, "w") as out:
            out.write("[gitlab]\nurl = http://127.0.0.1\ntoken_file = %s\nprojects = a/b\n[runner]\nmetrics_urls = http://r1/metrics\n"
                      "[cost]\n%s\n[storage]\ndata_dir = %s\n" % (path + "-token", prices, self.folder))
        with open(path + "-token", "w") as out:
            out.write("x")
        return Config(path)

    def job(self, number, hours, project=7, runner="build-1", ended=NOW - 3600):
        self.store.save_jobs([{"project_id": project, "job_id": number, "project": "p/%d" % project, "name": "test", "stage": "", "ref": "main",
                               "status": "success", "tags": "", "runner": runner, "reason": "", "url": "", "waiting_since": None,
                               "started_at": ended - hours * 3600, "finished_at": ended, "waited": 1.0, "ran": hours * 3600.0,
                               "updated_at": NOW, "note": None}])

    def watched(self, places, busy, machines=0, hours=168):
        for hour in range(hours):
            self.store.add_use(NOW - hour * 3600, 3600, places, busy, machines)

    def test_machines_that_are_always_on(self):
        config = self.config("month = 730.5\ncurrency = €")  # one euro an hour, for 10 places
        self.watched(10, 4)
        self.job(1, 600)
        self.job(2, 72, project=8)
        found = cost.figures(config, self.store, 10, NOW)
        self.assertAlmostEqual(found["total"], 168, delta=1.1)
        self.assertAlmostEqual(found["empty"], 100.8, delta=0.7)
        self.assertAlmostEqual(found["projects"][7], 60)
        self.assertAlmostEqual(found["projects"][8], 7.2)
        self.assertIn("(last 7 days)", found["words"])
        self.assertIn("60%", found["words"])
        self.assertEqual(found["note"], "")  # 67.20 of 67.20 is accounted for

    def test_machines_of_an_autoscaler(self):
        config = self.config("machine_hour = 0.50\njobs_per_machine = 2")
        self.watched(40, 3, machines=2)  # room for 4 jobs is paid for, 3 are used
        self.job(1, 10)
        found = cost.figures(config, self.store, 0, NOW)
        self.assertAlmostEqual(found["total"], 168, delta=1.1)
        self.assertAlmostEqual(found["empty"], 42, delta=0.3)
        self.assertAlmostEqual(found["projects"][7], 2.5)
        self.assertNotIn("change", found)

    def test_jobs_that_ran_elsewhere_or_belong_to_others(self):
        self.watched(10, 1)
        self.job(1, 168, runner="build-1")
        self.job(2, 500, runner="somebody else's")
        plain = cost.figures(self.config("month = 730.5"), self.store, 10, NOW)
        self.assertIn("ran elsewhere", plain["note"])
        named = cost.figures(self.config("month = 730.5\nrunners = build-1"), self.store, 10, NOW)
        self.assertEqual(named["note"], "")
        self.assertAlmostEqual(named["projects"][7], 16.8)
        self.assertIn("does not watch", cost.figures(self.config("month = 730.5\nrunners = none"), self.store, 10, NOW)["note"])

    def test_it_waits_until_it_knows(self):
        config = self.config("month = 730.5")
        self.assertIsNone(cost.figures(self.config(""), self.store, 10, NOW))
        self.job(1, 10)
        first = cost.figures(config, self.store, 10, NOW)
        self.assertEqual((first["total"], first["projects"]), (None, {7: 1.0}))  # projects at once, the rest after watching
        self.assertIn("after an hour", first["words"])
        self.assertIn("metrics_urls", cost.figures(config, self.store, 0, NOW)["words"])
        self.watched(10, 5, hours=5)
        some = cost.figures(config, self.store, 10, NOW)
        self.assertIn("5 hours measured so far", some["words"])
        self.assertAlmostEqual(some["total"], 5)
        self.assertEqual(some["note"], "")  # five hours cannot be compared with a week of jobs

    def test_what_the_advice_would_cost(self):
        config = self.config("month = 600")
        self.watched(6, 3)
        self.assertIn("8 instead of 6 is about $200 a month more", cost.figures(config, self.store, 6, NOW, {"size": 6, "better": 8})["change"])
        self.assertIn("about $200 a month less", cost.figures(config, self.store, 6, NOW, {"size": 6, "better": 4})["change"])
        self.assertNotIn("change", cost.figures(config, self.store, 6, NOW, {"size": 6, "better": 6}))

    def test_only_time_that_was_watched_counts(self):
        up = [True]

        def metrics(_):
            if not up[0]:
                raise GitLabError("down")
            return {"version": "", "concurrent": 4, "running": 1, "machines": None}

        class Quiet:
            project = staticmethod(lambda name: {"id": 7, "path_with_namespace": name})
            open_jobs = staticmethod(lambda project: [])
            finished_jobs = staticmethod(lambda project, page=1: [])

        watcher = Watcher(self.config("month = 730.5"), self.store, gitlab=Quiet, metrics=metrics)
        begin = NOW + 10
        for after, answers in ((0, True), (30, True), (60, True), (90, False), (120, True), (150, True), (9000, True), (9030, True)):
            up[0] = answers
            watcher.look(begin + after)
        use = self.store.use_since(NOW - 3600 * 3)
        # 30+30, nothing around the silence, 30, nothing over the gap, 30
        self.assertEqual((use["seconds"], use["places"], use["busy"]), (120, 480, 120))
        self.store.forget_before(NOW + 86400)
        self.assertEqual(self.store.use_since(0)["seconds"], 0)

    def test_the_graph(self):
        config = self.config("")
        self.assertEqual(load.hours(config, self.store, 4, NOW), [])
        self.job(1, 2, ended=NOW - 100 * 3600 + 1800)  # half an hour, an hour, half an hour... by the clock
        self.job(2, 1, ended=NOW - 100 * 3600)
        self.watched(4, 3, hours=10)
        got = load.hours(config, self.store, 4, NOW + 1800)
        self.assertEqual(len(got), 168)
        self.assertEqual([h["measured"] for h in got], [False] * 158 + [True] * 10)
        self.assertAlmostEqual(sum(h["busy"] for h in got if not h["measured"]), 3, delta=0.05)
        self.assertEqual((got[-2]["busy"], got[-2]["places"]), (3, 4))
        self.watched(40, 0, machines=2, hours=1)
        self.assertEqual(load.hours(self.config("jobs_per_machine = 3"), self.store, 40, NOW + 3599)[-1]["places"], 3)

    def test_wrong_prices_and_the_report(self):
        for wrong in ("month = $400", "month = 1,200", "month = -1", "machine_hour = nan", "month = 1\nmachine_hour = 1", "jobs_per_machine = 0"):
            with self.assertRaises(ConfigError, msg=wrong):
                self.config(wrong)
        config = self.config("month = 730.5")
        self.watched(10, 5)
        self.job(1, 100)
        text = report.text(self.store, NOW, cost=cost.figures(config, self.store, 10, NOW))
        self.assertIn("50%, went to places with no job", text)
        self.assertIn("  p/7: $10", text)
        self.assertNotIn("$", report.text(self.store, NOW))

    def test_an_older_history_gets_the_new_table(self):
        self.store._db.execute("DROP TABLE use")
        self.store.close()
        self.store = Store(self.folder)
        self.assertEqual(self.store.use_since(0)["seconds"], 0)
        self.assertEqual(self.store._db.execute("PRAGMA user_version").fetchone()[0], 2)  # 0.3 still opens it after a rollback


if __name__ == "__main__":
    unittest.main()
