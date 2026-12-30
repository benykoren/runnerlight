import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
from fake import TOKEN, Fake  # noqa: E402
from runnerlight.alerts import Teller  # noqa: E402
from runnerlight.config import Config, ConfigError  # noqa: E402
from runnerlight.gitlab import GitLab, GitLabError  # noqa: E402
from runnerlight.store import Store  # noqa: E402
from runnerlight.watcher import Watcher  # noqa: E402
from runnerlight.web import hash_password, make_server  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.write("token", TOKEN + "\n")
        self.write("password", hash_password("correct horse") + "\n")
        self.config = self.settings()
        self.store = Store(self.config.data_dir)
        self.addCleanup(self.store.close)
        self.watcher = Watcher(self.config, self.store)
        self.teller = Teller(self.config, self.store)
        self.now = time.time()

    def write(self, name, text):
        path = os.path.join(self.folder, name)
        with open(path, "w") as out:
            out.write(text)
        return path

    def settings(self, gitlab="groups = platform", more=""):
        return Config(self.write("runnerlight.ini", """
[gitlab]
url = %s
token_file = %s/token
%s
[runner]
metrics_urls = %s/metrics
[web]
listen = 127.0.0.1:0
password_file = %s/password
[alerts]
webhook_url = %s/hook
%s
[storage]
data_dir = %s/data
""" % (self.fake.url, self.folder, gitlab, self.fake.url, self.folder, self.fake.url, more, self.folder)))

    def look(self, later=0):
        self.watcher.look(self.now + later)
        self.teller.tell()


class Watching(Case):
    def test_waiting_is_counted_from_the_queue_not_from_the_pipeline(self):
        # The pipeline is 25 hours old; the job became ready 2 minutes ago.
        self.fake.job(7, 1, "pending", self.now, queued=120)
        self.look()
        self.assertAlmostEqual(self.now - self.store.open_jobs()[0]["waiting_since"], 120, delta=1)
        self.assertEqual(self.fake.hooks, [])

    def test_waiting_without_a_queue_time_counts_from_when_it_was_first_seen(self):
        self.fake.job(7, 1, "pending", self.now)
        self.look()
        self.look(601)
        self.assertEqual(len(self.fake.hooks), 1)

    def test_a_long_wait_is_told_once_with_the_reason_and_once_when_solved(self):
        self.fake.metrics.update(concurrent=4, running=4)
        self.fake.job(7, 1, "pending", self.now, queued=660, tags=["gpu"])
        self.look()
        self.look(30)
        self.assertEqual(len(self.fake.hooks), 1)
        self.assertIn("platform/billing / build has waited 11 min", self.fake.hooks[0])
        self.assertIn("full (4 of 4 jobs)", self.fake.hooks[0])
        self.fake.job(7, 1, "running", self.now, queued=700, started=self.now + 40)
        self.look(60)
        self.look(90)
        self.assertEqual(len(self.fake.hooks), 2)
        self.assertTrue(self.fake.hooks[1].startswith("Solved: "))

    def test_reason_when_runners_have_room(self):
        self.fake.job(7, 1, "pending", self.now, queued=660, tags=["gpu"])
        self.look()
        self.assertIn("tags", self.fake.hooks[0])

    def test_a_job_that_ended_beyond_the_latest_page_is_still_closed(self):
        self.fake.job(7, 1, "running", self.now, started=self.now - 60)
        self.look()
        self.fake.job(7, 1, "success", self.now, started=self.now - 60, ended=self.now, queued=3)
        for number in range(100, 160):
            self.fake.job(7, number, "success", self.now, started=self.now - 60, ended=self.now, queued=5)
        self.look(30)
        self.assertEqual(self.store.open_jobs(), [])
        self.assertEqual(self.store.job(7, 1)["status"], "success")

    def test_a_deleted_job_and_a_dropped_project_leave_the_list(self):
        self.fake.job(7, 1, "running", self.now, started=self.now)
        self.fake.job(8, 2, "running", self.now, started=self.now)
        self.look()
        del self.fake.jobs[(7, 1)]
        self.look(30)
        self.assertEqual([j["job_id"] for j in self.store.open_jobs()], [2])
        del self.fake.projects[8]
        self.look(700)
        self.assertEqual(self.store.open_jobs(), [])

    def test_more_than_one_page_of_waiting_jobs(self):
        for number in range(1, 251):
            self.fake.job(7, number, "pending", self.now, queued=5)
        self.look()
        self.assertEqual(len(self.store.open_jobs()), 250)

    def test_machinery_failures_are_told_script_failures_and_old_ones_are_not(self):
        self.fake.job(7, 1, "failed", self.now, started=self.now - 60, ended=self.now - 5, reason="script_failure")
        self.fake.job(7, 2, "failed", self.now, started=self.now - 60, ended=self.now - 5, reason="runner_system_failure")
        self.fake.job(7, 3, "failed", self.now, started=self.now - 90000, ended=self.now - 86000, reason="runner_system_failure")
        self.look()
        self.look(30)
        self.assertEqual(len(self.fake.hooks), 1)
        self.assertIn("the runner itself failed", self.fake.hooks[0])

    def test_gitlab_and_runner_down_need_two_misses(self):
        self.fake.job(7, 1, "running", self.now, started=self.now)
        self.look()
        self.fake.down, self.fake.metrics_down = 502, True
        self.look(30)
        self.assertEqual(self.fake.hooks, [])
        self.look(60)
        self.assertEqual(len(self.fake.hooks), 2)
        self.assertTrue(any("runner at" in h for h in self.fake.hooks))
        # What was known stays while GitLab is away.
        self.assertEqual(len(self.store.open_jobs()), 1)
        self.fake.down, self.fake.metrics_down = None, False
        self.look(90)
        self.assertTrue(any(h.startswith("Solved: The runner") for h in self.fake.hooks))

    def test_gitlab_out_of_reach_is_a_problem_not_a_warning(self):
        self.look()
        self.watcher._projects_at = 0
        self.fake.down = 502
        self.look(30)
        self.look(60)
        self.assertTrue(self.watcher.state()["problem"])
        self.assertTrue(any("cannot read GitLab" in h for h in self.fake.hooks))

    def test_a_refused_token_says_so(self):
        self.write("token", "expired")
        Watcher.look(watcher := Watcher(self.settings(), self.store))
        self.assertIn("token was refused", watcher.state()["problem"])

    def test_one_unknown_project_does_not_hide_the_others(self):
        watcher = Watcher(self.settings("projects = 7, no/such"), self.store)
        self.fake.job(7, 1, "running", self.now, started=self.now)
        watcher.look()
        self.assertEqual(len(self.store.open_jobs()), 1)
        self.assertIn("no/such", watcher.state()["warnings"][0])

    def test_an_alert_that_could_not_be_sent_is_sent_later(self):
        self.fake.hook_down = True
        self.fake.job(7, 1, "pending", self.now, queued=660)
        self.look()
        self.fake.hook_down = False
        self.look(30)
        self.assertEqual(len(self.fake.hooks), 1)


class Safety(Case):
    def test_the_token_never_follows_a_redirect_elsewhere(self):
        other = Fake()
        self.addCleanup(other.close)
        self.fake.redirect = other.url + "/stolen"
        with self.assertRaises(GitLabError):
            GitLab(self.fake.url, TOKEN).version()
        self.assertEqual(other.leaked, [])

    def test_nothing_shows_without_the_password(self):
        server = make_server(self.config, self.store, self.watcher)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def ask(method, path, body=None, cookie=""):
            line = http.client.HTTPConnection(*server.server_address[:2], timeout=10)
            line.request(method, path, body, {"Cookie": cookie})
            answer = line.getresponse()
            text = answer.read()
            line.close()
            return answer, text

        self.fake.job(7, 1, "running", self.now, started=self.now)
        self.look()
        self.assertEqual(ask("GET", "/healthz")[0].status, 200)
        self.assertEqual(ask("GET", "/")[0].getheader("Location"), "/login")
        self.assertEqual(ask("GET", "/api/overview")[0].status, 401)
        self.assertEqual(ask("GET", "/../config.py")[0].status, 401)
        self.assertEqual(ask("POST", "/login", "password=wrong")[0].status, 403)
        good = ask("POST", "/login", "password=correct+horse")[0]
        self.assertEqual(good.status, 200)
        cookie = good.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        cookie = cookie.split(";")[0]
        answer, text = ask("GET", "/api/overview", cookie=cookie)
        self.assertEqual((answer.status, len(json.loads(text)["open"])), (200, 1))
        self.assertNotIn(TOKEN.encode(), text)
        ask("POST", "/logout", "", cookie)
        self.assertEqual(ask("GET", "/api/overview", cookie=cookie)[0].status, 401)
        self.assertEqual(ask("POST", "/login", "x" * 5000)[0].status, 413)
        codes = [ask("POST", "/login", "password=wrong")[1] for _ in range(9)]
        self.assertIn(b"Too many tries", codes[-1])

    def test_bad_settings_are_explained(self):
        for text, said in (("groups =", "at least one project"), ("groups = a\npoll_seconds = soon", "whole number"),
                           ("groups = a\nca_file = /no/such", "ca_file")):
            with self.assertRaisesRegex(ConfigError, said):
                self.settings(text)

    def test_a_newer_history_is_set_aside_not_deleted(self):
        folder = os.path.join(self.folder, "old")
        Store(folder).close()
        with sqlite3.connect(os.path.join(folder, "history.db")) as db:
            db.execute("PRAGMA user_version = 99")
        db.close()
        store = Store(folder)
        self.assertEqual(store.open_jobs(), [])
        store.close()
        self.assertEqual(len([f for f in os.listdir(folder) if ".newer-" in f]), 1)


if __name__ == "__main__":
    unittest.main()
