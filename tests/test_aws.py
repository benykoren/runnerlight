"""`runnerlight aws` from start to end against moto, a simulation of AWS, with Amazon's own command line.

  pip install awscli 'moto[server]' ; python3 tests/test_aws.py

The manager's part runs here too, in a folder: the real installer, the real dashboard, a stand-in for GitLab's runner.
"""
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
sys.path[:0] = [HERE, TOP]
from fake import TOKEN, Fake  # noqa: E402
from test_first_day import Terminal  # noqa: E402
from test_paid_and_cloud import OLD  # noqa: E402
from runnerlight import __version__  # noqa: E402


def free_port():
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


@unittest.skipUnless(shutil.which("aws") and shutil.which("moto_server"), "needs awscli and moto")
class Aws(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        port = free_port()
        self.env = dict(os.environ, AWS_ENDPOINT_URL="http://127.0.0.1:%d" % port, AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x",
                        AWS_DEFAULT_REGION="eu-west-1", AWS_EC2_METADATA_DISABLED="true", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
                        RUNNERLIGHT_PAUSE="0.2", PYTHONDONTWRITEBYTECODE="1")
        cloud = subprocess.Popen(["moto_server", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(cloud.wait)
        self.addCleanup(cloud.terminate)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.1)
        # GitLab's download site, with a runner that only writes down how it was called.
        site = os.path.join(self.folder, "site")
        self.calls = os.path.join(self.folder, "runner-calls")
        for version in ("v19.6.0", "v19.7.0"):
            os.makedirs(site + "/%s/binaries" % version)
            text = "#!/bin/sh\necho \"%s $*\" >>%s\n" % (version, self.calls)
            with open(site + "/%s/binaries/gitlab-runner-linux-amd64" % version, "w") as out:
                out.write(text)
            with open(site + "/%s/release.sha256" % version, "w") as out:
                out.write("%s *binaries/gitlab-runner-linux-arm64\n%s *binaries/gitlab-runner-linux-amd64\n" % ("0" * 64, hashlib.sha256(text.encode()).hexdigest()))

        class Quiet(SimpleHTTPRequestHandler):
            def __init__(self, *args):
                super().__init__(*args, directory=site)

            def log_message(self, *_):
                pass

        downloads = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        self.addCleanup(downloads.server_close)
        self.addCleanup(downloads.shutdown)
        threading.Thread(target=downloads.serve_forever, daemon=True).start()
        self.env["RUNNERLIGHT_RUNNER_DOWNLOADS"] = "http://127.0.0.1:%d" % downloads.server_address[1]
        self.runner_token, self.read_token = self.write("runner-token", "glrt-new\n"), self.write("read-token", TOKEN)

    def write(self, name, text):
        path = os.path.join(self.folder, name)
        with open(path, "w") as out:
            out.write(text)
        return path

    def aws(self, *words):
        done = subprocess.run(["aws", *words, "--output", "json"], env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout or "{}")

    def runnerlight(self, *words):
        return subprocess.run([sys.executable, TOP + "/main.py", "aws", *words], env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def be_the_manager(self):
        """What the machine in AWS does every two minutes, done here every half second until the test ends."""
        root, port = os.path.join(self.folder, "root"), free_port()
        service = self.write("service", """#!/bin/sh
echo "$*" >>%(f)s/service-calls
[ "$*" = "restart runnerlight" ] || exit 0
[ ! -f %(f)s/pid ] || kill $(cat %(f)s/pid) 2>/dev/null; sleep 1
sed -i 's/^listen = .*/listen = 127.0.0.1:%(p)d/' %(f)s/root/etc/runnerlight/runnerlight.ini
%(f)s/root/usr/local/bin/runnerlight serve >>%(f)s/log 2>&1 & echo $! >%(f)s/pid
""" % {"f": self.folder, "p": port})
        os.chmod(service, 0o755)
        stop = threading.Event()

        def work():
            while not stop.wait(0.5):
                buckets = subprocess.run(["aws", "s3api", "list-buckets", "--query", "Buckets[].Name", "--output", "text"], env=self.env, capture_output=True, text=True).stdout.split()
                script = os.path.join(self.folder, "manager.py")
                for bucket in buckets:
                    if subprocess.run(["aws", "s3", "cp", "--only-show-errors", "s3://%s/setup/manager.py" % bucket, script], env=self.env, capture_output=True).returncode == 0:
                        done = subprocess.run([sys.executable, script], capture_output=True, text=True, env=dict(
                            self.env, RUNNERLIGHT_BUCKET=bucket, RUNNERLIGHT_ROOT=root, RUNNERLIGHT_SERVICE=service, AWS_REGION="eu-west-1", RUNNERLIGHT_TRIES="8"))
                        self.manager_said = done.stdout + done.stderr

        thread = threading.Thread(target=work)
        thread.start()

        def finish():
            stop.set()
            thread.join()
            if os.path.exists(self.folder + "/pid"):
                with open(self.folder + "/pid") as handle:
                    try:
                        os.kill(int(handle.read()), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
        self.addCleanup(finish)
        self.port = port
        return root

    def read(self, path):
        with open(path) as handle:
            return handle.read()

    def said(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return json.load(opener.open("http://127.0.0.1:%d/healthz" % self.port, timeout=5))

    def test_the_whole_life(self):
        root = self.be_the_manager()
        first = ("up", "--yes", "--gitlab", self.fake.url, "--groups", "platform", "--runner-token-file", self.runner_token,
                 "--read-token-file", self.read_token, "--max", "8", "--idle", "2", "--spot", "--wait", "2")
        made = self.runnerlight(*first)
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr + getattr(self, "manager_said", ""))
        self.assertIn("Ready: Runnerlight %s is running" % __version__, made.stdout)
        self.assertTrue(self.said()["ok"])
        for secret in ("glrt-new", TOKEN):
            self.assertNotIn(secret, made.stdout)
        password = made.stdout.split("shown once): ")[1].split()[0]

        # What stands in the account.
        group = self.aws("autoscaling", "describe-auto-scaling-groups")["AutoScalingGroups"][0]
        self.assertEqual((group["AutoScalingGroupName"], group["MinSize"], group["DesiredCapacity"], group["MaxSize"]), ("runnerlight-jobs", 0, 0, 8))
        self.assertTrue(group["NewInstancesProtectedFromScaleIn"])
        self.assertEqual([p["ProcessName"] for p in group["SuspendedProcesses"]], ["AZRebalance"])
        for one in self.aws("ec2", "describe-security-groups", "--filters", "Name=tag-key,Values=runnerlight")["SecurityGroups"]:
            for rule in one["IpPermissions"]:
                self.assertEqual((rule["FromPort"], rule.get("IpRanges"), len(rule["UserIdGroupPairs"])), (22, [], 1))
        kept = self.aws("ssm", "get-parameter", "--name", "/runnerlight/runnerlight/runner-token")["Parameter"]
        self.assertEqual(kept["Type"], "SecureString")

        # What stands on the manager.
        runner = tomllib.loads(self.read(root + "/etc/gitlab-runner/config.toml"))["runners"][0]
        self.assertEqual((runner["token"], runner["executor"], runner["url"]), ("glrt-new", "docker-autoscaler", self.fake.url))
        self.assertEqual(runner["autoscaler"]["plugin_config"]["name"], "runnerlight-jobs")
        self.assertEqual(runner["autoscaler"]["policy"][1]["idle_count"], 2)
        self.assertEqual(runner["cache"]["s3"]["AuthenticationType"], "iam")
        self.assertEqual(os.stat(root + "/etc/gitlab-runner/config.toml").st_mode & 0o777, 0o600)
        self.assertIn("v19.7.0 fleeting install --config", self.read(self.calls))
        self.assertNotIn(password, self.read(root + "/etc/runnerlight/password"))
        self.assertIn("restart --no-block runnerlight-runner", self.read(self.folder + "/service-calls"))

        # The same again changes nothing; a new size reaches the group and the runner.
        os.remove(self.folder + "/service-calls")
        again = self.runnerlight("up", "--yes", "--wait", "1")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        time.sleep(2)
        self.assertFalse(os.path.exists(self.folder + "/service-calls"))
        manager = self.aws("ec2", "describe-instances", "--filters", "Name=tag:Name,Values=runnerlight-manager", "Name=instance-state-name,Values=running")["Reservations"][0]["Instances"][0]["InstanceId"]
        more = self.runnerlight("up", "--yes", "--max", "12", "--runner-version", "19.6.0", "--wait", "2")
        self.assertEqual(more.returncode, 0, more.stdout + more.stderr)
        self.assertNotIn("password", more.stdout)
        self.assertEqual(self.aws("autoscaling", "describe-auto-scaling-groups")["AutoScalingGroups"][0]["MaxSize"], 12)
        config = tomllib.loads(self.read(root + "/etc/gitlab-runner/config.toml"))
        self.assertEqual((config["concurrent"], config["runners"][0]["autoscaler"]["max_instances"]), (12, 12))
        self.assertIn("v19.6.0", self.read(root + "/opt/runnerlight/current/bin/gitlab-runner"))
        self.assertIn("restart --no-block runnerlight-runner", self.read(self.folder + "/service-calls"))
        same = self.aws("ec2", "describe-instances", "--filters", "Name=tag:Name,Values=runnerlight-manager", "Name=instance-state-name,Values=running")["Reservations"][0]["Instances"][0]["InstanceId"]
        self.assertEqual(same, manager)
        state = self.runnerlight("status")
        self.assertEqual(state.returncode, 0, state.stdout + state.stderr)
        self.assertIn("Manager: ready", state.stdout)

        # Machines at work, protected as the runner's are.
        self.aws("autoscaling", "set-desired-capacity", "--auto-scaling-group-name", "runnerlight-jobs", "--desired-capacity", "3")
        busy = self.aws("autoscaling", "describe-auto-scaling-groups")["AutoScalingGroups"][0]["Instances"]
        self.assertEqual([i["ProtectedFromScaleIn"] for i in busy], [True] * 3)

        # And away, with nothing left that costs money or holds a secret.
        gone = self.runnerlight("down", "--yes")
        self.assertEqual(gone.returncode, 0, gone.stdout + gone.stderr)
        self.assertEqual(self.aws("autoscaling", "describe-auto-scaling-groups")["AutoScalingGroups"], [])
        self.assertEqual(self.aws("s3api", "list-buckets")["Buckets"], [])
        self.assertEqual([p for p in self.aws("ssm", "describe-parameters")["Parameters"] if p["Name"].startswith("/runnerlight")], [])
        left = [i["State"]["Name"] for r in self.aws("ec2", "describe-instances")["Reservations"] for i in r["Instances"]]
        self.assertEqual(set(left) - {"terminated"}, set())

    def test_from_docker_machine(self):
        root = self.be_the_manager()
        subnet = self.aws("ec2", "describe-subnets")["Subnets"][0]["SubnetId"]
        old = self.write("config.toml", OLD.replace("subnet-1", subnet).replace("https://gitlab.example.internal", self.fake.url))
        made = self.runnerlight("up", "--yes", "--from", old, "--groups", "platform", "--runner-token-file", self.runner_token, "--read-token-file", self.read_token, "--wait", "2")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr + getattr(self, "manager_said", ""))
        self.assertIn("up to 30 job machines (m5.xlarge, spot)", made.stdout)
        for secret in ("OLDTOKEN", "CACHESECRET", "AWSSECRET", "SECRETDATA"):
            self.assertNotIn(secret, made.stdout)
        text = self.read(root + "/etc/gitlab-runner/config.toml")
        self.assertNotIn("CACHESECRET", text)
        runner = tomllib.loads(text)["runners"][0]
        self.assertEqual(runner["docker"], tomllib.loads(OLD)["runners"][0]["docker"])
        self.assertEqual((runner["limit"], runner["autoscaler"]["max_use_count"], runner["autoscaler"]["policy"][1]["scale_factor"]), (30, 20, 1.5))

    def test_with_questions_only(self):
        self.be_the_manager()
        person = Terminal(sys.executable, TOP + "/main.py", "aws", "up", env=self.env)
        self.addCleanup(person.close)
        person.until("address")
        person.type(self.fake.url)
        person.until("hidden)")
        person.type(TOKEN)
        person.until("commas")
        person.type("1")
        self.assertIn(self.fake.url + "/groups/platform/-/runners/new", person.until("Runner token"))
        person.type("glrt-new")
        self.assertIn("up to 10 job machines (m7i.large)", person.until("[y/N]"))
        person.type("y")
        person.until("Ready: Runnerlight", 120)

    def test_mistakes_are_said_before_anything_is_made(self):
        good = {"--gitlab": self.fake.url, "--groups": "platform", "--runner-token-file": self.runner_token, "--read-token-file": self.read_token}
        bad = self.write("bad", "wrong")
        for change, words in (({"--runner-token-file": bad}, "does not know this runner token"), ({"--read-token-file": bad}, "token was refused"),
                              ({"--gitlab": "gitlab"}, "must start with http"), ({"--type": "m99.huge"}, "no machine type"),
                              ({"--max": "0"}, "--max must be"), ({"--subnets": "subnet-none"}, "AWS refused"),
                              ({"--runner-version": "1.2.3"}, "no runner 1.2.3"), ({"--name": "Bad_Name"}, "--name")):
            done = self.runnerlight("up", "--yes", *[w for pair in dict(good, **change).items() for w in pair])
            self.assertEqual(done.returncode, 1, words)
            self.assertIn(words, done.stderr)
            self.assertNotIn("Traceback", done.stderr)
        self.assertIn("add --yes", self.runnerlight("up", *[w for pair in good.items() for w in pair]).stderr)
        self.assertEqual(self.aws("cloudformation", "describe-stacks")["Stacks"], [])
        self.assertEqual([p for p in self.aws("ssm", "describe-parameters")["Parameters"] if p["Name"].startswith("/runnerlight")], [])
        self.assertIn("no setup named", self.runnerlight("status").stderr)


if __name__ == "__main__":
    unittest.main()
