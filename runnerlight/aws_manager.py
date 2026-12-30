"""Runs on the manager machine in AWS, every two minutes: when the wanted setup in the bucket changed, applies it.

It stands alone (only the standard library, Python 3.9) because it is what installs Runnerlight in the first place.
"""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
import urllib.request

ROOT = os.environ.get("RUNNERLIGHT_ROOT", "")  # tests install into a folder
WORK = ROOT + "/var/lib/runnerlight-aws"
ETC = ROOT + "/etc/runnerlight"
RUNNER_CONFIG = ROOT + "/etc/gitlab-runner/config.toml"
AGAIN = 300


def run(*command, **more):
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **more)
    if done.returncode:
        raise RuntimeError("%s failed: %s" % (os.path.basename(command[0]), done.stdout.strip()[-800:]))
    return done.stdout


def digest(path):
    total = hashlib.sha256()
    with open(path, "rb") as handle:
        for part in iter(lambda: handle.read(1 << 20), b""):
            total.update(part)
    return total.hexdigest()


def put(path, text, mode=0o600):
    """Writes in one step; tells whether anything changed."""
    try:
        with open(path) as handle:
            if handle.read() == text:
                return False
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with os.fdopen(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as out:
        out.write(text)
    if os.path.exists(path):  # keep the owner and mode that the installer gave it
        old = os.stat(path)
        os.chown(path + ".new", old.st_uid, old.st_gid)
        os.chmod(path + ".new", old.st_mode & 0o777)
    os.replace(path + ".new", path)
    return True


class Setup:
    def __init__(self, bucket):
        self.bucket = "s3://%s/" % bucket
        self.wanted = None

    def fetch(self, name):
        """A file of the setup, checked against the list, so that a half-finished upload is never applied."""
        path = os.path.join(WORK, name)
        run("aws", "s3", "cp", "--only-show-errors", self.bucket + "setup/" + name, path)
        if name != "wanted.json" and digest(path) != self.wanted["files"][name]:
            raise RuntimeError("%s is still being uploaded" % name)
        return path

    def secret(self, name):
        return run("aws", "ssm", "get-parameter", "--with-decryption", "--name", self.wanted["secrets"] + name,
                   "--query", "Parameter.Value", "--output", "text").strip()

    def tell(self, state, words):
        path = os.path.join(WORK, "status.json")
        with open(path, "w") as out:
            json.dump({"state": state, "words": words, "serial": self.wanted["serial"], "at": time.time(),
                       "version": self.wanted["version"], "runner": self.wanted["runner"]["version"]}, out)
        run("aws", "s3", "cp", "--only-show-errors", path, self.bucket + "status/manager.json")

    def runner(self):
        """GitLab's own runner, against the checksum that was read when the setup was made."""
        want = self.wanted["runner"]
        path = os.path.join(WORK, "gitlab-runner-" + want["version"])
        if not os.path.exists(path) or digest(path) != want["sha256"]:
            with urllib.request.urlopen(want["url"], timeout=60) as response, open(path + ".new", "wb") as out:
                shutil.copyfileobj(response, out)
            if digest(path + ".new") != want["sha256"]:
                raise RuntimeError("the runner does not match GitLab's published checksum")
            os.chmod(path + ".new", 0o755)  # noqa: S103 - a program that everybody may run
            os.replace(path + ".new", path)
        return path

    def apply(self):
        bundle, folder = self.fetch("bundle.tar.gz"), os.path.join(WORK, "bundle")
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        with tarfile.open(bundle) as archive:
            if hasattr(tarfile, "data_filter"):
                archive.extractall(folder, filter="data")
            else:
                archive.extractall(folder)  # noqa: S202 - an older Python; its checksum was compared
        folder = os.path.join(folder, os.listdir(folder)[0])
        os.makedirs(folder + "/bin", exist_ok=True)
        shutil.copy2(self.runner(), folder + "/bin/gitlab-runner")
        with open(folder + "/SHA256SUMS", "a") as out:
            out.write("%s  ./bin/gitlab-runner\n" % digest(folder + "/bin/gitlab-runner"))

        with open(self.fetch("config.toml")) as handle:
            config = handle.read().replace(self.wanted["token_mark"], self.secret("runner-token"))
        with open(self.fetch("runnerlight.ini")) as handle:
            put(ETC + "/runnerlight.ini", handle.read().replace("= /etc/runnerlight/", "= %s/" % ETC).replace("= /var/lib/runnerlight", "= %s/var/lib/runnerlight" % ROOT), 0o640)
        put(ETC + "/gitlab-token", self.secret("read-token") + "\n", 0o640)
        put(ETC + "/password", self.secret("password") + "\n", 0o640)
        for name, mode in (("gitlab-ca.pem", 0o644), ("licence", 0o644)):
            if name in self.wanted["files"]:
                with open(self.fetch(name)) as handle:
                    put(ETC + "/" + name, handle.read(), mode)
        first = not os.path.exists(RUNNER_CONFIG)
        changed = put(RUNNER_CONFIG, config)
        plugins = ROOT + "/opt/runnerlight-aws/plugins"
        put(ROOT + "/etc/systemd/system/runnerlight-runner.service.d/aws.conf",
            "[Service]\nEnvironment=HOME=/root AWS_REGION=%s FLEETING_PLUGIN_PATH=%s\n" % (os.environ["AWS_REGION"], plugins), 0o644)
        run(folder + "/bin/gitlab-runner", "fleeting", "install", "--config", RUNNER_CONFIG,
            env=dict(os.environ, FLEETING_PLUGIN_PATH=plugins))
        said = run(folder + "/install.sh")
        if changed and not first:
            # It finishes its running jobs first. The autoscaler's settings are read only at a start.
            run(os.environ.get("RUNNERLIGHT_SERVICE", "systemctl"), "restart", "--no-block", "runnerlight-runner")
        return said.strip().splitlines()[-1]


def main():
    os.makedirs(WORK, mode=0o700, exist_ok=True)
    lock = open(WORK + "/lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    setup = Setup(os.environ["RUNNERLIGHT_BUCKET"])
    with open(setup.fetch("wanted.json")) as handle:
        text = handle.read()
    setup.wanted = json.loads(text)
    done, failed = WORK + "/applied.json", WORK + "/failed"
    if os.path.exists(done):
        with open(done) as handle:
            if handle.read() == text:
                return 0
    if os.path.exists(failed):
        with open(failed) as handle:
            serial = handle.read()
        if serial == str(setup.wanted["serial"]) and time.time() - os.path.getmtime(failed) < AGAIN:
            return 0
    try:
        words = setup.apply()
    except Exception as error:
        traceback.print_exc()
        with open(failed, "w") as out:
            out.write(str(setup.wanted["serial"]))
        setup.tell("failed", str(error)[-800:])
        return 1
    put(done, text)
    setup.tell("ready", words)
    print(words)
    return 0


if __name__ == "__main__":
    sys.exit(main())
