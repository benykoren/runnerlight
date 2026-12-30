"""What a new user meets: the questions, a look without installing, two weeks of history at once, and the advice."""
import json
import os
import pty
import random
import re
import select
import signal
import sys
import threading
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
sys.path[:0] = [HERE, TOP]
from fake import TOKEN, Fake  # noqa: E402
from test_paid_and_cloud import More, visit  # noqa: E402
from runhold import advise, demo, setup  # noqa: E402
from runhold.config import Config  # noqa: E402
from runhold.watcher import Watcher  # noqa: E402
from runhold.web import make_server, password_matches  # noqa: E402


class Terminal:
    """A person at a terminal: waits for words, then types."""

    def __init__(self, *command, env=None):
        self.seen = ""
        whole = {**os.environ, "NO_PROXY": "127.0.0.1", "BROWSER": "true", "PYTHONDONTWRITEBYTECODE": "1", **(env or {})}
        self.pid, self.end = pty.fork()
        if not self.pid:
            try:
                os.execvpe(command[0], command, whole)
            finally:
                os._exit(127)

    def until(self, words, seconds=20):
        limit = time.time() + seconds
        while words not in self.seen:
            ready, _, _ = select.select([self.end], [], [], max(0, limit - time.time()))
            try:
                part = os.read(self.end, 65536) if ready else b""
            except OSError:
                part = b""
            if not part:
                raise AssertionError("no %r in:\n%s" % (words, self.seen))
            self.seen += part.decode("utf-8", "replace")
        before, _, self.seen = self.seen.partition(words)
        return before

    def type(self, text):
        os.write(self.end, (text + "\n").encode())

    def close(self):
        try:
            os.kill(self.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        rest = ""
        while True:
            try:
                part = os.read(self.end, 65536)
            except OSError:
                break
            if not part:
                break
            rest += part.decode("utf-8", "replace")
        os.waitpid(self.pid, 0)
        os.close(self.end)
        return rest


class Questions(More):
    def test_setup_from_nothing_to_a_dashboard(self):
        folder = os.path.join(self.folder, "etc")
        os.makedirs(folder)
        with open(TOP + "/runhold.ini.example") as handle:
            text = handle.read().replace("/etc/runhold/", folder + "/").replace("/var/lib/runhold", self.folder + "/data2")
        path = os.path.join(folder, "runhold.ini")
        with open(path, "w") as out:
            out.write(text)
        os.chmod(path, 0o640)
        # This machine's systemctl must not be called from a test.
        person = Terminal(sys.executable, TOP + "/main.py", "--config", path, "setup", env={"PATH": "/nonexistent"})
        person.until("address")
        person.type("ftp://x")
        person.until("must start with http")
        person.type(self.fake.url)
        self.assertIn("personal_access_tokens?name=Runhold&scopes=read_api", person.until("hidden)"))
        person.type("wrong")
        person.until("token was refused")
        person.until("hidden)")
        person.type(TOKEN)
        shown = person.until("commas")
        self.assertNotIn(TOKEN, shown)
        self.assertIn("1  platform", shown)
        person.type("9, nope")
        person.until("Not found: 9, nope")
        person.type("1")
        person.until("skip)")
        person.type(self.fake.url + "/hook")
        password = person.until("From your own").split("shown once): ")[1].split()[0]
        person.close()
        config = Config(path)
        self.assertEqual((config.gitlab_url, config.token, config.groups, config.webhook_url), (self.fake.url, TOKEN, ["platform"], self.fake.url + "/hook"))
        with open(folder + "/password") as handle:
            self.assertTrue(password_matches(password, handle.read()))
        with open(path) as handle:
            after = handle.read()
        self.assertEqual(after.count("#"), text.count("#"))  # every comment is still there
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)

    def test_values_go_to_their_own_part(self):
        text = "[a]\n# url = no\nurl = 1\n\n[b]\nurl =\n"
        self.assertEqual(setup.with_value(text, "b", "url", "2"), "[a]\n# url = no\nurl = 1\n\n[b]\nurl = 2\n")
        self.assertIn("url = 1\nmore = x\n", setup.with_value(text, "a", "more", "x"))
        self.assertTrue(setup.with_value(text, "c", "k", "v").endswith("[c]\nk = v\n"))
        with self.assertRaises(ValueError):
            setup.with_value(text, "a", "url", "x\n[web]")

    def test_try_shows_my_own_jobs_and_leaves_nothing(self):
        self.fake.job(7, 1, "running", self.now, started=self.now - 60)
        self.fake.scopes = ["api"]
        person = Terminal(sys.executable, TOP + "/main.py", "try", "--port", "0", env={"TMPDIR": self.folder})
        person.until("address")
        person.type(self.fake.url)
        person.until("hidden)")
        person.type(TOKEN)
        self.assertIn("can do more than Runhold needs (api)", person.until("commas"))
        person.type("platform")
        person.until("Open ")
        url = person.until("   (Ctrl")
        for _ in range(50):
            seen = json.loads(visit(url + "/api/overview").text)
            if seen["open"]:
                break
            time.sleep(0.1)
        self.assertEqual(seen["open"][0]["name"], "build")
        # Another site that points its own name at this address gets nothing.
        self.assertEqual(visit(url + "/api/overview", {"Host": "evil.example:80"}).status, 401)
        person.close()
        self.assertEqual([f for f in os.listdir(self.folder) if f.startswith("runhold-")], [])


class History(More):
    def test_two_weeks_come_in_at_the_start_and_only_once(self):
        for number in range(1, 351):
            ended = self.now - number * 3000  # 12 days
            self.fake.job(7, 1000 - number, "success", self.now, queued=5, started=ended - 60, ended=ended, created=ended - 70)
        for number in range(1, 401):
            ended = self.now - 15 * 86400 - number * 60
            self.fake.job(7, 600 - number, "success", self.now, queued=5, started=ended - 60, ended=ended, created=ended - 70)
        self.look()
        self.assertGreaterEqual(len(self.store.finished(self.now - 14 * 86400)), 350)
        self.assertFalse(any("page=6" in a for a in self.fake.asked))  # stopped at the end of the two weeks
        self.assertEqual(self.watcher.state()["looking_back"], "")
        self.fake.asked.clear()
        self.look(30)
        self.assertEqual(len([a for a in self.fake.asked if "success" in a]), 2)  # one usual page for each project
        self.assertEqual(self.fake.hooks, [])  # old failures and old waits make no noise


def queue(size, count, seed=1, gap=60.0, length=300.0, pickup=4):
    """Jobs as a real queue of this size would have treated them."""
    dice, ready, free, out = random.Random(seed), 1e9, [0.0] * size, []
    for _ in range(count):
        ready += dice.expovariate(1 / gap)
        seconds = dice.expovariate(1 / length)
        free.sort()
        start = max(ready, free[0]) + pickup
        free[0] = start + seconds
        out.append((start, start - ready, seconds))
    return out


class Advice(unittest.TestCase):
    def test_too_small_right_and_too_large(self):
        busy = queue(6, 5000)
        found = advise.advice(busy, 6)
        self.assertIn("instead of 6", found["words"])
        # What it promises for the better size is what a queue of that size really does.
        real = advise.at(sorted(w for _, w, _ in queue(found["better"], 5000)), 95)
        said = next(r["wait"] for r in found["table"] if r["size"] == found["better"])
        self.assertAlmostEqual(said, real, delta=max(20, real * 0.25))
        large = advise.advice(queue(24, 5000), 24)
        self.assertLess(large["better"], 24)
        self.assertIn("would do; you have 24", large["words"])
        self.assertIn("is right", advise.advice(queue(9, 5000), 9)["words"])

    def test_no_advice_when_something_else_decides(self):
        # Long waits although there is always room: tags, or machines that start slowly.
        rows = [(start + 900, waited + 900, ran) for start, waited, ran in queue(30, 2000)]
        found = advise.advice(rows, 30)
        self.assertIn("No advice", found["words"])
        self.assertIsNone(found["better"])
        self.assertEqual(found["table"], [])

    def test_too_early_and_unknown_size(self):
        self.assertIn("Too early", advise.advice(queue(6, 50), 6)["words"])
        self.assertIn("metrics_urls", advise.advice(queue(6, 500), 0)["words"])


class Demo(unittest.TestCase):
    def test_it_shows_something_worth_seeing(self):
        settings = demo.config(0)
        watcher = demo.watcher(settings)
        watcher.look()
        state = watcher.state()
        self.assertEqual((state["problem"], state["warnings"]), ("", []))
        self.assertIn("instead of 6", state["advice"]["words"])
        server = make_server(settings, watcher.store, watcher, no_password=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d" % server.server_address[1]
        self.assertIn("With room for", visit(url + "/report.txt").text)
        self.assertGreater(len(json.loads(visit(url + "/api/overview").text)["failed"]), 0)
        server.shutdown()
        server.server_close()
        print(state["advice"]["words"], state["advice"].get("real"))


if __name__ == "__main__":
    unittest.main()
