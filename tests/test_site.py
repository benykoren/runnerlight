"""The converter in the browser says exactly what `runnerlight migrate` says. Needs node and Python 3.11."""
import json
import os
import random
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
sys.path[:0] = [HERE, TOP]
from runnerlight import fleet, migrate  # noqa: E402
from test_paid_and_cloud import OLD  # noqa: E402

RUN = """
const fs = require("fs"), vm = require("vm"), box = {};
vm.createContext(box);
for (const f of ["toml.js", "convert.js"]) vm.runInContext(fs.readFileSync(process.argv[1] + "/" + f, "utf8"), box);
vm.runInContext("globalThis.go = t => { try { const r = Convert.convert(t); return JSON.stringify([r.files, r.moved]); } catch (e) { return JSON.stringify(['refused', String(e)]); } }", box);
const all = JSON.parse(fs.readFileSync(0, "utf8"));
console.log("[" + all.map(t => box.go(t)).join(",") + "]");
"""
OPTIONS = ["amazonec2-region=eu-central-1", "amazonec2-region=us-gov-west-1", "amazonec2-instance-type=c7i.4xlarge", "amazonec2-subnet-id=subnet-a", "amazonec2-subnet-id=subnet-b",
           "amazonec2-subnet-id=", "amazonec2-zone=b", "amazonec2-security-group=sg-1", "amazonec2-security-group=named", "amazonec2-request-spot-instance=true", "amazonec2-request-spot-instance",
           "amazonec2-spot-price=0.2", "amazonec2-tags=a,1,Name,x,b,${y} %{z} \"q\"", "amazonec2-tags=odd,one,out", "amazonec2-private-address-only=true", "amazonec2-use-private-address=False",
           "amazonec2-iam-instance-profile=ci", "amazonec2-root-size=200", "amazonec2-root-size=big", "amazonec2-volume-type=gp3", "amazonec2-ami=ami-1", "amazonec2-ssh-user=ec2-user",
           "amazonec2-access-key=K", "amazonec2-userdata=/x", "amazonec2-monitoring=true", "--amazonec2-keypair-name=k", "engine-registry-mirror=http://m:5000/?a=b", "google-project=p",
           "google-zone=z", "azure-subscription-id=s", "azure-resource-group=g", "azure-client-secret=HIDE", "tls-san=שלום 🚀"]


def made(dice):
    """A file somebody could have, and some that nobody should."""
    some = lambda *values: dice.choice(values)
    maybe = lambda key, value: ["%s = %s" % (key, value)] if dice.random() < 0.6 else []
    text = lambda value: fleet.literal(value)
    lines = maybe("concurrent", some(0, 1, 40, 1000)) + maybe("log_level", '"info"')
    for number in range(some(1, 1, 1, 2, 3)):
        lines += ["[[runners]]"] + maybe("name", text(some("Big Jobs", "a", "ראנר", "x" * 60, "🚀 fast!", "with \"quotes\" and \\"))) + maybe("limit", some(0, 5, 70))
        lines += maybe("environment", text(["A=${B}", "C=\t\x7f\u2028é"])) + maybe("output_limit", some(4096, "1_000")) + maybe("odd", some("1.0", "0.1", "1e30", "1e-7", "inf", "true", "2.50", "-0.0"))
        lines += ['executor = "%s"' % some("docker+machine", "docker+machine", "docker-ssh+machine", "docker"), "[runners.docker]", 'image = "alpine"']
        lines += maybe("volumes", '["/cache", "/a:/b"]') + ["[[runners.docker.services]]", 'name = "redis"', "[runners.custom_build_dir]"]
        lines += ["[runners.cache.s3]", 'SecretKey = "S"', '"strange key ü🚀" = 1'] if dice.random() < 0.5 else []
        lines += ["[runners.machine]", "MachineDriver = " + text(some("amazonec2", "amazonec2", "amazonec2", "google", "azure", "vmwarevsphere", ""))]
        lines += maybe("IdleCount", some(0, 1, 7, 50)) + maybe("IdleTime", some(0, 59, 60, 1830)) + maybe("IdleScaleFactor", some("0.0", "0.5", "1.3333", "0.0625", "2", "0.7", "1.0"))
        lines += maybe("IdleCountMin", some(0, 1, 5)) + maybe("MaxBuilds", some(0, 1, 100)) + maybe("MaxGrowthRate", some(0, 3))
        lines += ["MachineOptions = " + text(dice.sample(OPTIONS, dice.randrange(len(OPTIONS))))]
        periods = lambda: text(dice.sample(["* * 9-17 * * mon-fri *", "* * 0-8,18-23 * * mon-fri *", "0 30 7 ? * sun", "30 * * * * * *", "* 8 * * 1", "* * * * * * 2027", "bad"], dice.randrange(4)))
        lines += maybe("OffPeakPeriods", periods()) + maybe("OffPeakIdleCount", some(0, 4)) + maybe("OffPeakTimezone", '"Asia/Jerusalem"')
        for _ in range(dice.randrange(3)):
            lines += ["[[runners.machine.autoscaling]]"] + maybe("Periods", periods()) + maybe("IdleCount", some(0, 9)) + maybe("IdleTime", some(1, 3600))
            lines += maybe("IdleScaleFactor", some("0.25", "1.1")) + maybe("Timezone", '"UTC"')
    return "\n".join(lines)


@unittest.skipIf(sys.version_info < (3, 11) or not shutil.which("node"), "needs node and tomllib")
class Browser(unittest.TestCase):
    maxDiff = 3000

    def test_the_same_answers(self):
        import tomllib
        dice = random.Random(7)
        texts = [OLD, "", "a = 1", '[[runners]]\nexecutor = "docker"'] + [made(dice) for _ in range(600)]
        done = subprocess.run(["node", "-e", RUN, TOP + "/site/src"], input=json.dumps(texts), capture_output=True, text=True, check=True)
        for text, (files, moved) in zip(texts, json.loads(done.stdout), strict=True):
            self.assertNotEqual(files, "refused", (moved, text))
            wanted, count = migrate.convert(text)
            self.assertEqual(moved, count)
            self.assertEqual(sorted(files), sorted(wanted), text)
            for name in wanted:
                self.assertEqual(files[name], wanted[name], text)
            if wanted:
                tomllib.loads(files["config.toml"])

    def test_broken_files_are_refused(self):
        texts = ["[[runners", "a = ", 'a = "x\n', "a = 1\na = 2", "a = 01"]
        done = subprocess.run(["node", "-e", RUN, TOP + "/site/src"], input=json.dumps(texts), capture_output=True, text=True, check=True)
        for text, (answer, _) in zip(texts, json.loads(done.stdout), strict=True):
            self.assertEqual(answer, "refused", text)
            with self.assertRaises(ValueError):
                migrate.convert(text)


if __name__ == "__main__":
    unittest.main()
