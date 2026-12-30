import base64
import datetime
import hashlib
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
from test_runnerlight import Case  # noqa: E402
from runnerlight import ed25519, fleet, licence, migrate, report  # noqa: E402
from runnerlight.config import ConfigError  # noqa: E402
from runnerlight.gitlab import GitLabError  # noqa: E402
from runnerlight.kube import explain  # noqa: E402
from runnerlight.sites import ask  # noqa: E402
from runnerlight.store import Store  # noqa: E402
from runnerlight.watcher import Watcher  # noqa: E402
from runnerlight.web import make_server  # noqa: E402

SECRET = bytes(range(32))


class Answering:
    """A small HTTP server whose answer(method, path, query, headers, body) gives (status, value[, headers])."""

    def __init__(self, answer):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                size = int(self.headers.get("Content-Length") or 0)
                parts = urlsplit(self.path)
                got = answer(self.command, parts.path, parse_qs(parts.query), self.headers, self.rfile.read(size).decode())
                body = json.dumps(got[1]).encode()
                self.send_response(got[0])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class More(Case):
    def setUp(self):
        super().setUp()
        key, licence.KEY_FILE = licence.KEY_FILE, self.write("licence.pub", ed25519.public(SECRET).hex())
        self.addCleanup(setattr, licence, "KEY_FILE", key)

    def give_licence(self, until="2099-12-31", jobs=100, secret=SECRET):
        self.write("licence", licence.pack({"name": "Acme", "jobs": jobs, "until": until},
                                           lambda body: ed25519.sign(secret, body)))

    def answering(self, answer):
        server = Answering(answer)
        self.addCleanup(server.close)
        return server

    def dashboard(self, config, watcher):
        server = make_server(config, self.store, watcher)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d" % server.server_address[1]


def visit(url, headers=None):
    parts = urlsplit(url)
    line = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    line.request("GET", parts.path + ("?" + parts.query if parts.query else ""), headers=headers or {})
    answer = line.getresponse()
    answer.text = answer.read().decode()
    line.close()
    return answer


class Licences(More):
    def test_signatures_match_rfc_8032(self):
        for secret, public, message, signature in (
                ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
                 "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
                 "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
                ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
                 "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
                 "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")):
            secret, public, message, signature = map(bytes.fromhex, (secret, public, message, signature))
            self.assertEqual(ed25519.public(secret), public)
            self.assertEqual(ed25519.sign(secret, message), signature)
            self.assertTrue(ed25519.verify(public, message, signature))
            self.assertFalse(ed25519.verify(public, message + b"x", signature))
            self.assertFalse(ed25519.verify(public, message, signature[:-1] + bytes([signature[-1] ^ 1])))

    def test_signatures_match_another_library(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except BaseException:
            self.skipTest("cryptography is not here")
        for number in range(25):
            secret, message = hashlib.sha256(b"%d" % number).digest(), os.urandom(number * 7)
            other = Ed25519PrivateKey.from_private_bytes(secret)
            self.assertEqual(ed25519.sign(secret, message), other.sign(message))
            self.assertTrue(ed25519.verify(ed25519.public(secret), message, other.sign(message)))

    def test_the_free_size(self):
        self.assertEqual(licence.state(self.config, 20)["notice"], "")
        over = licence.state(self.config, 21)
        self.assertIn("free version covers 20. Everything keeps working", over["notice"])
        self.assertFalse(over["paid"])

    def test_a_licence_its_end_and_its_grace(self):
        self.give_licence("2027-06-30")
        at = lambda text: datetime.datetime.fromisoformat(text + "T12:00:00+00:00").timestamp()
        good = licence.state(self.config, 100, at("2027-05-01"))
        self.assertEqual((good["paid"], good["notice"], good["name"]), (True, "", "Acme"))
        self.assertIn("covers 100", licence.state(self.config, 101, at("2027-05-01"))["notice"])
        self.assertIn("ends on", licence.state(self.config, 9, at("2027-06-30"))["notice"])
        late = licence.state(self.config, 9, at("2027-07-10"))
        self.assertTrue(late["paid"])
        self.assertIn("for 21 more days", late["notice"])
        self.assertFalse(licence.state(self.config, 9, at("2027-08-15"))["paid"])

    def test_forged_and_damaged_licences(self):
        self.give_licence(secret=bytes(32))
        self.assertIn("not made by", licence.state(self.config, 1)["notice"])
        self.give_licence()
        with open(self.config.licence_file) as handle:
            body, signature = handle.read().split(".")
        more = base64.urlsafe_b64encode(base64.urlsafe_b64decode(body).replace(b"100", b"999")).decode()
        for text in (more + "." + signature, "nonsense", "a.b", "."):
            self.write("licence", text)
            state = licence.state(self.config, 1)
            self.assertFalse(state["paid"], text)
            self.assertTrue(state["notice"], text)


def pod(job, status=None, limit=None):
    return {"metadata": {"annotations": {"job.runner.gitlab.com/id": str(job)}}, "status": status or {"phase": "Running"},
            "spec": {"containers": [{"name": "build", "resources": {"limits": {"memory": limit}} if limit else {}}]}}


NO_ROOM = {"phase": "Pending", "conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
           "message": "0/3 nodes are available: 3 Insufficient memory. preemption: 0/3 nodes are available: 3 No preemption."}]}
OOM = {"phase": "Failed", "containerStatuses": [{"name": "build", "state": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}]}


class InKubernetes(More):
    def setUp(self):
        super().setUp()
        self.pods, self.status, self.keys = [], 200, []

        def answer(method, path, query, headers, body):
            self.keys.append(headers["Authorization"])
            if self.status != 200 or path != "/api/v1/namespaces/ci/pods":
                return self.status, {}
            first = "continue" not in query  # two pages, as a large cluster gives them
            half = len(self.pods) // 2
            return 200, {"items": self.pods[:half] if first else self.pods[half:],
                         "metadata": {"continue": "more"} if first and self.pods else {}}

        cluster = self.answering(answer)
        self.write("kube-token", "cluster-token")
        self.config = self.settings("groups = platform\n[kubernetes]\nnamespaces = ci\nurl = %s\ntoken_file = %s/kube-token" % (
            cluster.url, self.folder))
        self.watcher = Watcher(self.config, self.store)

    def test_a_pod_that_finds_no_node(self):
        self.fake.job(7, 1, "running", self.now, started=self.now - 700)
        self.fake.job(7, 2, "running", self.now, started=self.now - 700)
        self.pods = [pod(1, NO_ROOM), pod(2)]
        self.look()
        self.assertEqual(self.store.job(7, 1)["note"], "No node takes it: 0/3 nodes are available: 3 Insufficient memory")
        self.assertEqual(self.store.job(7, 2)["note"], "")
        self.assertEqual(len(self.fake.hooks), 1)
        self.assertIn("stuck in Kubernetes for 11 min", self.fake.hooks[0])
        self.assertEqual(self.keys[0], "Bearer cluster-token")
        self.pods = [pod(1), pod(2)]
        self.look(30)
        self.assertEqual(self.store.job(7, 1)["note"], "")
        self.assertTrue(self.fake.hooks[-1].startswith("Solved"))

    def test_out_of_memory_stays_known_after_the_pod_is_gone(self):
        self.fake.job(7, 1, "running", self.now, started=self.now - 700)
        self.pods = [pod(1, OOM, "2Gi")]
        self.look()
        self.assertEqual(self.fake.hooks, [])
        self.pods = []
        self.fake.job(7, 1, "failed", self.now, started=self.now - 700, ended=self.now, reason="script_failure")
        self.look(30)
        self.look(60)
        self.assertEqual(self.store.failed_since(0)[0]["note"], "Ran out of memory in container build (limit 2Gi)")

    def test_other_problems(self):
        waiting = lambda reason: {"containerStatuses": [{"name": "build", "image": "img:9", "state": {"waiting": {"reason": reason, "message": "secret \"x\" not found"}}}]}
        self.assertEqual(explain(pod(1, waiting("ImagePullBackOff"))), "The image img:9 cannot be pulled")
        self.assertIn('secret "x" not found', explain(pod(1, waiting("CreateContainerConfigError"))))
        self.assertEqual(explain(pod(1, waiting("ContainerCreating"))), "")
        self.assertIn("evicted", explain(pod(1, {"reason": "Evicted", "message": "low on disk"})))
        self.assertEqual(explain({}), "")

    def test_a_refusal_is_a_warning_and_jobs_are_still_read(self):
        self.status = 403
        self.fake.job(7, 1, "running", self.now, started=self.now)
        self.look()
        self.assertIn("not allowed to list pods", self.watcher.state()["warnings"][0])
        self.assertEqual(len(self.store.open_jobs()), 1)


class Reports(More):
    def test_the_week_and_the_one_before(self):
        for number in range(1, 11):
            self.fake.job(7, number, "failed" if number <= 2 else "success", self.now, queued=number * 60, started=self.now - 3600,
                          ended=self.now - 3000, reason="runner_system_failure" if number == 1 else "script_failure" if number == 2 else None)
        self.fake.job(8, 20, "success", self.now, queued=30, started=self.now - 9 * 86400, ended=self.now - 9 * 86400 + 60)
        self.fake.job(8, 21, "success", self.now, queued=30, started=self.now - 14 * 86400 + 60, ended=self.now - 14 * 86400 + 120)
        self.look()
        text = report.text(self.store, self.now)
        for line in ("Jobs: 10 (the week before: 2)", "Failed: 2 (the week before: 0)", "not the code: 1 (the week before: 0)",
                     "together: 55 min (the week before: 1 min)", "Half of the jobs waited 5 min", "platform/billing: 55 min over 10 jobs, 2 failed"):
            self.assertIn(line, text)

    def test_no_comparison_with_a_week_that_was_not_watched(self):
        self.fake.job(7, 1, "success", self.now, queued=5, started=self.now - 100, ended=self.now - 60)
        self.look()
        self.assertNotIn("before", report.text(self.store, self.now))
        self.assertIn("No job finished", report.text(self.store, self.now - 30 * 86400))

    def test_it_goes_out_once_a_week_even_after_a_failure(self):
        self.config.report_day, self.config.report_hour = "sunday", 8
        sunday = datetime.datetime(2027, 1, 3, 8, 0).timestamp()
        send = lambda moment: report.send_when_due(self.config, self.store, self.teller, moment)
        send(sunday - 3 * 86400)
        send(sunday - 60)
        self.assertEqual(self.fake.hooks, [])
        self.fake.hook_down = True
        send(sunday + 5)
        self.fake.hook_down = False
        send(sunday + 60)
        send(sunday + 90)
        send(sunday + 6 * 86400)
        self.assertEqual(len(self.fake.hooks), 1)
        send(sunday + 7 * 86400 + 30)
        self.assertEqual(len(self.fake.hooks), 2)


class SeveralSites(More):
    KEY = "k" * 40

    def test_one_page_over_another_site(self):
        self.write("site-key", self.KEY)
        far = self.settings()
        far.site_key = self.KEY
        watcher = Watcher(far, self.store)
        self.fake.job(7, 1, "pending", self.now, queued=5000)
        self.fake.job(7, 2, "running", self.now, started=self.now)
        watcher.look(self.now)
        url = self.dashboard(far, watcher)
        site = {"name": "haifa", "url": url, "key": self.KEY, "ca_file": ""}
        seen = ask(site)
        self.assertEqual((seen["waiting"], seen["late"], seen["running"]), (1, 1, 1))
        self.assertNotIn("billing", visit(url + "/api/site", {"Authorization": "Bearer " + self.KEY}).text)
        with self.assertRaisesRegex(GitLabError, "refused the key"):
            ask(dict(site, key="x" * 40))
        self.assertEqual(visit(url + "/api/site").status, 401)

        near = self.settings("groups = platform\n[site:haifa]\nurl = %s\nkey_file = %s/site-key" % (url, self.folder))
        middle = Watcher(near, self.store)
        middle.look(self.now)
        self.assertEqual(middle.state()["sites"], [])
        self.assertTrue(any("need a licence" in w for w in middle.state()["warnings"]))
        self.give_licence()
        middle.look(self.now)
        self.assertEqual((middle.state()["sites"][0]["name"], middle.state()["sites"][0]["up"]), ("haifa", True))

    def test_without_a_key_nobody_reads_it(self):
        url = self.dashboard(self.config, self.watcher)
        self.assertEqual(visit(url + "/api/site", {"Authorization": "Bearer "}).status, 401)


class SignOn(More):
    def setUp(self):
        super().setUp()
        self.give_licence()
        self.claims, self.person, self.forms = {}, {"sub": "42", "name": "Dana", "groups": ["platform", "x/y"]}, []

        def answer(method, path, query, headers, body):
            if path == "/.well-known/openid-configuration":
                return 200, {"issuer": self.idp.url, "authorization_endpoint": self.idp.url + "/auth",
                             "token_endpoint": self.idp.url + "/token", "userinfo_endpoint": self.idp.url + "/me",
                             "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"]}
            if path == "/token":
                form = {k: v[0] for k, v in parse_qs(body).items()}
                self.forms.append((form, headers["Authorization"]))
                proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                if form["code"] != "good" or proof != self.challenge:
                    return 400, {}
                claims = dict({"iss": self.idp.url, "aud": "runnerlight", "sub": "42", "nonce": self.nonce, "exp": time.time() + 60}, **self.claims)
                part = lambda v: base64.urlsafe_b64encode(json.dumps(v).encode()).rstrip(b"=").decode()
                return 200, {"access_token": "at", "id_token": "%s.%s.sig" % (part({}), part(claims))}
            if path == "/me" and headers["Authorization"] == "Bearer at":
                return 200, self.person
            return 404, {}

        self.idp = self.answering(answer)
        self.write("client-secret", "s3cret:/?")
        config = self.settings("groups = platform\n[sso]\nissuer = %s\nclient_id = runnerlight\nclient_secret_file = %s/client-secret\n"
                               "public_url = http://localhost:8080\nallowed_groups = platform\nallowed_emails = Boss@x.internal" % (
                                   self.idp.url, self.folder))
        watcher = Watcher(config, self.store)
        watcher.look()
        self.url = self.dashboard(config, watcher)

    def begin(self):
        go = visit(self.url + "/sso/start")
        query = {k: v[0] for k, v in parse_qs(urlsplit(go.getheader("Location")).query).items()}
        self.nonce, self.challenge = query["nonce"], query["code_challenge"]
        return query, go.getheader("Set-Cookie").split(";")[0]

    def back(self, query, cookie, code="good"):
        return visit("%s/sso/back?state=%s&code=%s" % (self.url, query["state"], code), {"Cookie": cookie})

    def refused(self, words, **more):
        answer = self.back(*self.begin(), **more)
        self.assertIn(words, unquote(answer.getheader("Location")).replace("+", " "))
        self.assertNotIn("runnerlight=", answer.getheader("Set-Cookie") or "")

    def test_a_member_gets_in(self):
        query, cookie = self.begin()
        self.assertEqual(query["redirect_uri"], "http://localhost:8080/sso/back")
        answer = self.back(query, cookie)
        self.assertEqual(answer.getheader("Location"), "/")
        session = [v for k, v in answer.getheaders() if k == "Set-Cookie"][0].split(";")[0]
        self.assertEqual(visit(self.url + "/api/overview", {"Cookie": session}).status, 200)
        self.assertEqual(base64.b64decode(self.forms[0][1].split()[1]).decode(), "runnerlight:s3cret%3A%2F%3F")
        # The same way back works once.
        self.assertIn("too old", unquote(self.back(query, cookie).getheader("Location")).replace("+", " "))

    def test_who_does_not_get_in(self):
        query, _ = self.begin()
        self.assertIn("another browser", unquote(self.back(query, "runnerlight_sso=other").getheader("Location")).replace("+", " "))
        self.refused("provider answered 400", code="bad")
        for claims, words in (({"nonce": "other"}, "not for this sign-in"), ({"aud": "app2"}, "another application"),
                              ({"aud": ["runnerlight", "app2"], "azp": "app2"}, "another application"), ({"exp": 1}, "expired"),
                              ({"exp": None}, "expired"), ({"iss": "https://evil"}, "another provider"), ({"sub": "43"}, "two different people")):
            self.claims = claims
            self.refused(words)
        self.claims = {}
        self.person = {"sub": "42", "groups": ["platform2"], "email": "boss@x.internal", "email_verified": False}
        self.refused("not on the list")
        self.person["email_verified"] = True
        self.assertEqual(self.back(*self.begin()).getheader("Location"), "/")

    def test_off_without_a_licence_and_bad_settings(self):
        os.remove(os.path.join(self.folder, "licence"))
        config = self.settings()
        watcher = Watcher(config, self.store)
        watcher.look()
        self.assertEqual(visit(self.dashboard(config, watcher) + "/sso/start").status, 404)
        with self.assertRaisesRegex(ConfigError, "who may enter"):
            self.settings("groups = a\n[sso]\nissuer = https://x\nclient_id = a\nclient_secret_file = %s/client-secret\npublic_url = https://y" % self.folder)
        with self.assertRaisesRegex(ConfigError, "https"):
            self.settings("groups = a\n[sso]\nissuer = http://x\nclient_id = a\nclient_secret_file = %s/client-secret\npublic_url = https://y\nallowed_groups = z" % self.folder)


OLD = '''
concurrent = 50
check_interval = 0
[session_server]
  session_timeout = 1800
[[runners]]
  name = "Big Jobs"
  url = "https://gitlab.example.internal"
  id = 12
  token = "glrt-OLDTOKEN"
  executor = "docker+machine"
  limit = 30
  environment = ["A=b \\"c\\"", "PATH_X=C:\\\\x"]
  [runners.docker]
    image = "alpine:3.22"
    privileged = true
    volumes = ["/cache", "/certs/client"]
  [runners.cache]
    Type = "s3"
    Shared = true
    [runners.cache.s3]
      BucketName = "ci-cache"
      SecretKey = "CACHESECRET"
  [runners.machine]
    IdleCount = 2
    IdleTime = 1830
    MaxBuilds = 20
    MaxGrowthRate = 5
    MachineDriver = "amazonec2"
    MachineName = "ci-%s"
    MachineOptions = ["amazonec2-access-key=AKIAOLD", "amazonec2-secret-key=AWSSECRET", "amazonec2-region=eu-west-1",
      "amazonec2-subnet-id=subnet-1", "amazonec2-zone=a", "amazonec2-security-group=ci-machines", "amazonec2-instance-type=m5.xlarge",
      "amazonec2-request-spot-instance=true", "amazonec2-spot-price=0.1", "amazonec2-tags=team,ci,why,${x}", "amazonec2-private-address-only=true",
      "amazonec2-userdata=/root/SECRETDATA", "amazonec2-monitoring=true", "engine-registry-mirror=http://mirror:5000"]
    [[runners.machine.autoscaling]]
      Periods = ["* * 9-17 * * mon-fri *", "30 * * * * * *"]
      IdleCount = 50
      IdleCountMin = 5
      IdleScaleFactor = 0.5
      IdleTime = 3600
      Timezone = "UTC"
[[runners]]
  name = "plain"
  token = "glrt-KEEP"
  executor = "docker"
'''


@unittest.skipIf(sys.version_info < (3, 11), "needs tomllib")
class Moving(unittest.TestCase):
    def tf(self, text):
        try:
            import hcl2
        except ImportError:
            self.skipTest("python-hcl2 is not here")
        return hcl2.loads(text + "\n")

    def test_a_real_looking_file(self):
        import tomllib
        files, moved = migrate.convert(OLD)
        self.assertEqual((moved, sorted(files)), (1, ["README.md", "config.toml", "main.tf"]))
        config = tomllib.loads(files["config.toml"])
        runner = config["runners"][0]
        old = tomllib.loads(OLD)["runners"][0]
        self.assertEqual((config["concurrent"], len(config["runners"]), runner["token"]), (50, 1, fleet.TOKEN))
        for same in ("docker", "cache", "environment", "limit", "url"):
            self.assertEqual(runner[same], old[same])
        self.assertNotIn("machine", runner)
        scale = runner["autoscaler"]
        self.assertEqual((scale["max_instances"], scale["max_use_count"], scale["capacity_per_instance"]), (30, 20, 1))
        self.assertEqual(scale["connector_config"]["use_external_addr"], False)
        self.assertEqual(scale["policy"][0], {"idle_count": 2, "idle_time": "30m30s"})
        self.assertEqual(scale["policy"][1], {"periods": ["* 9-17 * * mon-fri"], "timezone": "UTC", "idle_count": 5,
                                              "scale_factor": 1.5, "scale_factor_limit": 150, "idle_time": "60m0s"})
        shown = files["README.md"] + files["main.tf"]
        for secret in ("OLDTOKEN", "CACHESECRET", "AKIAOLD", "AWSSECRET", "SECRETDATA", "KEEP"):
            self.assertNotIn(secret, shown)
        for words in ("`30 * * * * * *` has no exact match", "MaxGrowthRate = 5", "amazonec2-monitoring = true", "`amazonec2-userdata`",
                      "engine-registry-mirror = http://mirror:5000", "AWS keys stood", "highest spot price", "One other runner in"):
            self.assertIn(words, files["README.md"])
        tree = json.dumps(self.tf(files["main.tf"]))
        for words in ("m5.xlarge", "subnet-1", "AZRebalance", "price-capacity-optimized", "$${x}"):
            self.assertIn(words, tree)

    def test_idle_machines_match_the_old_rule_below_and_at_its_cap(self):
        policy = migrate.Runner({"machine": {"IdleCount": 50, "IdleCountMin": 5, "IdleScaleFactor": 0.5}}, 500, set()).policies()[0]
        for busy in range(0, 101):
            old = min(50, max(5, busy * 0.5))
            new = max(min(policy["scale_factor"] * busy, policy["scale_factor_limit"]), busy + policy["idle_count"]) - busy
            self.assertAlmostEqual(old, new, delta=0.5, msg=busy)

    def test_other_clouds_several_runners_and_nothing_to_do(self):
        import tomllib
        two = '\n'.join('[[runners]]\nname = "a"\nexecutor = "docker+machine"\n[runners.machine]\nMachineDriver = "%s"\n'
                        'MachineOptions = ["google-project=p1", "google-zone=z1"]' % d for d in ("google", "amazonec2", "amazonec2", "vmware"))
        files, moved = migrate.convert(two)
        self.assertEqual((moved, sorted(f for f in files if f.endswith(".tf"))), (4, ["a-2.tf", "a-3.tf"]))
        runners = tomllib.loads(files["config.toml"])["runners"]
        self.assertEqual(runners[0]["autoscaler"]["plugin_config"]["project"], "p1")
        self.assertIn("no official plugin for the driver `vmware`", files["README.md"])
        self.assertEqual(migrate.convert('[[runners]]\nexecutor = "docker"')[1], 0)

    def test_the_commands(self):
        main = os.path.join(os.path.dirname(HERE), "main.py")
        with tempfile.TemporaryDirectory() as folder:
            path, out = os.path.join(folder, "config.toml"), os.path.join(folder, "out")
            with open(path, "w") as handle:
                handle.write(OLD)
            go = lambda *args: subprocess.run([sys.executable, main, *args], capture_output=True, text=True)
            self.assertIn("1 runner moved", go("migrate", path, "--out", out).stdout)
            self.assertEqual(os.stat(os.path.join(out, "config.toml")).st_mode & 0o777, 0o600)
            again = go("migrate", path, "--out", out)
            self.assertEqual((again.returncode, "already holds" in again.stderr), (1, True))
            for extra in ((), ("--spot", "--idle", "3")):
                cloud = os.path.join(folder, "cloud%d" % len(extra))
                self.assertEqual(go("cloud-setup", "--gitlab", "https://g", "--region", "eu-west-1", "--out", cloud, *extra).returncode, 0)
                with open(os.path.join(cloud, "main.tf")) as handle:
                    self.tf(handle.read())
            self.assertEqual(go("cloud-setup", "--gitlab", "https://g", "--region", "x", "--max", "0").returncode, 1)


class Upgrade(unittest.TestCase):
    def test_the_history_of_0_1_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            db = sqlite3.connect(os.path.join(folder, "history.db"))
            db.executescript("""CREATE TABLE jobs (project_id INTEGER NOT NULL, job_id INTEGER NOT NULL, project TEXT NOT NULL,
              name TEXT NOT NULL, stage TEXT NOT NULL, ref TEXT NOT NULL, status TEXT NOT NULL, tags TEXT NOT NULL, runner TEXT NOT NULL,
              reason TEXT NOT NULL, url TEXT NOT NULL, waiting_since REAL, started_at REAL, finished_at REAL, waited REAL, ran REAL,
              updated_at REAL NOT NULL, PRIMARY KEY (project_id, job_id));
              INSERT INTO jobs VALUES (7, 1, 'p', 'old job', '', '', 'failed', '', '', '', '', 1, 2, 3, 4, 5, 6);
              PRAGMA user_version = 1;""")
            db.close()
            for _ in range(2):  # the second start must not migrate again
                store = Store(folder)
                self.assertEqual(store.failed_since(0)[0]["name"], "old job")
                self.assertIsNone(store.fact("report_sent"))
                store.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
