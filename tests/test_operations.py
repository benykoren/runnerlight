"""What people who run Runnerlight rely on: numbers for Prometheus, a password from a plain file, and https in front."""
import os
import re
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
from test_paid_and_cloud import More  # noqa: E402
from runnerlight.config import Config, ConfigError  # noqa: E402
from runnerlight.watcher import Watcher  # noqa: E402
from runnerlight.web import make_server  # noqa: E402


class Operations(More):
    def start(self, web):
        path = os.path.join(self.folder, "own.ini")
        for name, text in (("tok", "read-only-token"), ("plain", "a plain password\n")):
            with open(os.path.join(self.folder, name), "w") as out:
                out.write(text)
        with open(path, "w") as out:
            out.write("[gitlab]\nurl = %s\ntoken_file = %s/tok\ngroups = platform\n[runner]\nmetrics_urls = %s/metrics\n[web]\nlisten = 127.0.0.1:0\n%s\n" % (
                self.fake.url, self.folder, self.fake.url, web))
        config = Config(path)
        watcher = Watcher(config, self.store)
        watcher.look()
        server = make_server(config, self.store, watcher)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d" % server.server_address[1]

    def get(self, url, data=None):
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, data) as answer:
                return answer.status, answer.read().decode(), answer.headers
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode(), error.headers

    def test_numbers_only_when_asked_for_and_without_names(self):
        self.assertEqual(self.get(self.start("") + "/metrics")[0], 401)
        code, text, headers = self.get(self.start("metrics = yes") + "/metrics")
        self.assertEqual((code, headers["Content-Type"]), (200, "text/plain; version=0.0.4; charset=utf-8"))
        self.assertIn("\nrunnerlight_up 1\n", text)
        self.assertRegex(text, r'runnerlight_runner_places\{runner="http[^"]+/metrics"\} 4\n')
        for line in text.splitlines():
            self.assertRegex(line, r'^(# (HELP|TYPE) runnerlight_\w+ .+|runnerlight_\w+(\{\w+="[^"]*"\})? -?[0-9.]+)$')
        self.assertNotRegex(text, re.compile("platform|billing"))

    def test_a_password_in_plain_text(self):
        url = self.start("password_text_file = %s/plain" % self.folder)
        said = lambda word: self.get(url + "/login", urllib.parse.urlencode({"password": word}).encode())[0]
        self.assertEqual((said("wrong"), said(""), said("a plain password")), (403, 403, 200))
        with open(os.path.join(self.folder, "short"), "w") as out:
            out.write("short")
        with self.assertRaisesRegex(ConfigError, "at least 10"):
            self.start("password_text_file = %s/short" % self.folder)

    def test_https_at_a_proxy_in_front(self):
        with open(os.path.join(self.folder, "secret"), "w") as out:
            out.write("s")
        url = self.start("password_text_file = %s/plain\n[sso]\nissuer = https://id.example.com\nclient_id = a\nclient_secret_file = %s/secret\n"
                         "public_url = https://runnerlight.example.com\nallowed_groups = ops" % (self.folder, self.folder))
        code, _, headers = self.get(url + "/login", b"password=a+plain+password")
        self.assertEqual(code, 200)
        self.assertIn("; Secure", headers["Set-Cookie"])


if __name__ == "__main__":
    unittest.main()
