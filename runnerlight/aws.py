"""`runnerlight aws up`: autoscaled runners for GitLab in your own AWS account, with one command.

It drives Amazon's own `aws` program with your sign-in. Runnerlight has no account of yours and keeps no key.
"""
import base64
import getpass
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

from . import __version__, aws_manager, fleet, migrate, setup
from .aws_stack import JOB_READY, template
from .config import _http_url
from .gitlab import GitLab, GitLabError, _context
from .web import hash_password

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-"
DOWNLOADS = os.environ.get("RUNNERLIGHT_RUNNER_DOWNLOADS", "https://gitlab-runner-downloads.s3.amazonaws.com")
PAUSE = float(os.environ.get("RUNNERLIGHT_PAUSE", "5"))
SETTINGS = {"type": "m7i.large", "max": 10, "idle": 0, "spot": False, "disk": 40}


class Stop(OSError):
    """Something a person has to change; shown without a traceback."""


class Aws:
    def __init__(self, region, profile):
        if not shutil.which("aws"):
            raise Stop("Amazon's command line is missing. Install it (https://aws.amazon.com/cli/) and sign in, then try again")
        self.base = ["aws"] + (["--profile", profile] if profile else [])
        self.region = region or self._plain("configure", "get", "region") or os.environ.get("AWS_DEFAULT_REGION", "")
        if not self.region:
            raise Stop("say which region, for example: --region eu-west-1")
        self.base += ["--region", self.region]

    def _plain(self, *words):
        return subprocess.run(self.base + list(words), capture_output=True, text=True).stdout.strip()

    def __call__(self, *words, quiet=False, given=None):
        """One call. Secrets go in through a private file, because other users can read a command's arguments."""
        command, file = self.base + list(words) + ["--output", "json"], None
        try:
            if given is not None:
                handle, file = tempfile.mkstemp()  # readable by its owner only
                with os.fdopen(handle, "w") as out:
                    json.dump(given, out)
                command += ["--cli-input-json", "file://" + file]
            done = subprocess.run(command, capture_output=True, text=True)
        finally:
            if file:
                os.unlink(file)
        if done.returncode:
            if quiet:
                return None
            raise Stop("AWS refused `%s`: %s" % (" ".join(words[:2]), done.stderr.strip()[-600:]))
        return json.loads(done.stdout) if done.stdout.strip() else {}


def say(text):
    print(text, flush=True)


def stack_of(aws, name):
    found = aws("cloudformation", "describe-stacks", "--stack-name", name, quiet=True)
    return found["Stacks"][0] if found and found["Stacks"] else None


def output(stack, key):
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}.get(key, "")


def wait_for_stack(aws, name, what):
    last = ""
    while True:
        stack = stack_of(aws, name)
        if stack is None:
            return None
        state = stack["StackStatus"]
        if not state.endswith("_IN_PROGRESS"):
            if state not in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
                events = (aws("cloudformation", "describe-stack-events", "--stack-name", name, quiet=True) or {}).get("StackEvents", [])
                bad = [e for e in events if e["ResourceStatus"].endswith("_FAILED") and "ResourceStatusReason" in e]
                why = "%s: %s" % (bad[-1]["LogicalResourceId"], bad[-1]["ResourceStatusReason"]) if bad else "see its events in CloudFormation"
                raise Stop("%s did not work (%s). %s%s" % (what, state, why, "" if state != "ROLLBACK_COMPLETE" else
                                                            "\nClean up with: runnerlight aws down --name " + name))
            return stack
        if state != last:
            say("  %s..." % what)
            last = state
        time.sleep(PAUSE)


def bundle():
    """This very copy of Runnerlight as a bundle, the same bytes each time."""
    files = []
    for name in ("main.py", "VERSION", "LICENSE", "install.sh", "runnerlight.ini.example"):
        files.append((name, os.path.join(HERE, name)))
    for folder, inside, names in os.walk(os.path.join(HERE, "runnerlight")):
        inside[:] = sorted(d for d in inside if d != "__pycache__")
        files += [(os.path.relpath(os.path.join(folder, n), HERE), os.path.join(folder, n)) for n in sorted(names)]
    top, sums, buffer = "runnerlight-%s" % __version__, [], io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        def add(name, data):
            info = tarfile.TarInfo("%s/%s" % (top, name))
            info.size, info.mode = len(data), 0o755 if name == "install.sh" else 0o644
            archive.addfile(info, io.BytesIO(data))
        for name, path in files:
            with open(path, "rb") as handle:
                data = handle.read()
            sums.append("%s  ./%s\n" % (hashlib.sha256(data).hexdigest(), name))
            add(name, data)
        add("SHA256SUMS", "".join(sums).encode())
    import gzip
    return gzip.compress(buffer.getvalue(), mtime=0)


def network(aws, wanted):
    if wanted:
        found = aws("ec2", "describe-subnets", "--subnet-ids", *wanted)["Subnets"]
        if len({s["VpcId"] for s in found}) != 1:
            raise Stop("the subnets must all be in one network (VPC)")
        return found[0]["VpcId"], wanted
    vpcs = aws("ec2", "describe-vpcs", "--filters", "Name=is-default,Values=true")["Vpcs"]
    if not vpcs:
        raise Stop("this region has no default network. Name subnets that can reach GitLab: --subnets subnet-1,subnet-2")
    subnets = aws("ec2", "describe-subnets", "--filters", "Name=vpc-id,Values=" + vpcs[0]["VpcId"],
                  "Name=default-for-az,Values=true")["Subnets"]
    if not subnets:
        raise Stop("the default network has no subnets. Name some: --subnets subnet-1,subnet-2")
    return vpcs[0]["VpcId"], sorted(s["SubnetId"] for s in subnets)


def architecture(aws, kind):
    found = aws("ec2", "describe-instance-types", "--instance-types", kind, quiet=True)
    if not found or not found["InstanceTypes"]:
        raise Stop("there is no machine type %s in %s" % (kind, aws.region))
    return "arm64" if "arm64" in found["InstanceTypes"][0]["ProcessorInfo"]["SupportedArchitectures"] else "x86_64"


def image(aws, arch):
    return aws("ssm", "get-parameters", "--names", IMAGE + arch)["Parameters"][0]["Value"]


def release(version, arch="amd64"):
    """GitLab's runner of a version, with the checksum GitLab publishes; None when there is no such version."""
    base = "%s/%s" % (DOWNLOADS, version)
    try:
        with urllib.request.urlopen(base + "/release.sha256", timeout=20) as response:
            lines = response.read(1000000).decode().split("\n")
    except urllib.error.HTTPError as error:
        error.close()
        return None
    except (urllib.error.URLError, OSError) as error:
        raise Stop("GitLab's downloads cannot be reached: %s" % getattr(error, "reason", error))
    file = "binaries/gitlab-runner-linux-" + arch
    for line in lines:
        total, _, name = line.partition(" ")
        if name.strip().lstrip("*") == file:
            return {"version": version, "url": "%s/%s" % (base, file), "sha256": total}
    return None


def runner_for(gitlab_version, asked):
    if asked:
        found = release(asked if asked.startswith("v") else "v" + asked)
        if not found:
            raise Stop("GitLab has no runner %s" % asked)
        return found
    numbers = re.match(r"(\d+)\.(\d+)", gitlab_version or "")
    if not numbers:
        raise Stop("GitLab cannot be reached from here, so say which runner to use, for example --runner-version 19.7.0")
    major, minor = map(int, numbers.groups())
    for lower in range(3):  # gitlab.com runs a version that is not released yet
        found = release("v%d.%d.0" % (major, minor - lower)) if minor - lower >= 0 else None
        if found:
            return found
    raise Stop("no runner was found for GitLab %s; name one with --runner-version" % gitlab_version)


def token_works(settings, token, ca_file):
    """Does GitLab know this runner token? None when GitLab cannot be asked from here."""
    request = urllib.request.Request(settings["gitlab"] + "/api/v4/runners/verify", data=urlencode({"token": token}).encode())
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_context(ca_file)))
    try:
        with opener.open(request, timeout=20):
            return True
    except urllib.error.HTTPError as error:
        error.close()
        return False if error.code in (401, 403, 404, 422) else None
    except (urllib.error.URLError, OSError):
        return None


def one_line(path):
    with open(path, encoding="utf-8") as handle:
        text = handle.read().strip()
    if not text or "\n" in text:
        raise Stop("%s must hold one line" % path)
    return text


def from_docker_machine(path, name):
    """The settings and the [[runners]] entry of an old Docker Machine setup."""
    try:
        import tomllib
    except ImportError:
        raise Stop("--from needs Python 3.11 or newer")
    with open(path, "rb") as handle:
        try:
            old = tomllib.load(handle)
        except ValueError as error:
            raise Stop("%s cannot be read: %s" % (path, error))
    found = [r for r in old.get("runners") or [] if r.get("executor") in migrate.OLD]
    if name:
        found = [r for r in found if r.get("name") == name]
    if len(found) != 1:
        raise Stop("%s has %d such Docker Machine runners. Choose one with --runner: %s" % (
            path, len(found), ", ".join(repr(r.get("name", "")) for r in old.get("runners") or [] if r.get("executor") in migrate.OLD) or "there is none"))
    one = migrate.Runner(found[0], int(old.get("concurrent") or 1), set())
    config = one.config()
    scale = config.pop("autoscaler")
    config.pop("cache", None)
    settings = {"gitlab": config.pop("url", ""), "max": one.max, "policy": scale["policy"], "uses": scale.get("max_use_count", 0)}
    if one.driver == "amazonec2":
        size = one.option("root-size", "")
        settings.update(type=one.option("instance-type", "") or SETTINGS["type"], spot=one.yes("request-spot-instance"),
                        disk=max(int(size), 10) if size.isdigit() else SETTINGS["disk"],
                        subnets=[s for s in one.options.get("amazonec2-subnet-id", []) if s])
        profile = one.option("iam-instance-profile")
        if profile:
            one.note("The old machines had the role `%s`. The new ones have no rights in AWS. Jobs that relied on it will fail; "
                     "give them credentials through GitLab's ID tokens instead." % profile)
    dropped = ("The login user", "The runner connected", "Runnerlight writes Terraform", "There is no official plugin")
    notes = [n for n in one.notes if not n.startswith(dropped)]
    notes.append("The cache starts empty, in a new private bucket.")
    if one.option("ami"):
        notes.append("Your own image `%s` is not used: the new machines start from Amazon Linux with Docker. "
                     "Tools that jobs took from the old machine itself will be missing." % one.option("ami"))
    settings["runner"] = {k: v for k, v in config.items() if k not in ("token", "executor", "tls-ca-file")}
    return settings, notes


def runner_config(settings, name, bucket, region):
    one = dict(settings.get("runner") or {"name": name, "docker": {"image": "alpine:latest"}})
    policy = settings.get("policy") or fleet.policies(settings["idle"])
    if settings.get("ca"):
        one["tls-ca-file"] = "/etc/runnerlight/gitlab-ca.pem"
    one.update(
        url=settings["gitlab"], token=fleet.TOKEN, executor="docker-autoscaler",
        cache={"Type": "s3", "Shared": True, "Path": "cache", "s3": {
            "BucketName": bucket, "BucketLocation": region, "AuthenticationType": "iam"}},
        autoscaler={"plugin": "aws", "capacity_per_instance": 1, "max_use_count": settings.get("uses", 1),
                    "max_instances": settings["max"], "instance_ready_command": JOB_READY,
                    "plugin_config": {"name": name + "-jobs"},
                    "connector_config": {"username": "ec2-user", "use_external_addr": False}, "policy": policy})
    return "\n".join(fleet.toml({"concurrent": settings["max"], "runners": [one]})) + "\n"


def dashboard_config(settings):
    return ("[gitlab]\nurl = %s\ntoken_file = /etc/runnerlight/gitlab-token\ngroups = %s\nprojects = %s\nca_file = %s\n\n"
            "[runner]\nmetrics_urls = http://127.0.0.1:9252/metrics\n\n[web]\nlisten = 127.0.0.1:8080\n"
            "password_file = /etc/runnerlight/password\n\n[alerts]\nwebhook_url = %s\n\n[storage]\ndata_dir = /var/lib/runnerlight\n" % (
                settings["gitlab"], ", ".join(settings["groups"]), ", ".join(settings["projects"]),
                "/etc/runnerlight/gitlab-ca.pem" if settings.get("ca") else "", settings.get("webhook", "")))


def upload(aws, bucket, files):
    """Everything first, the list last: the manager acts only on a complete list."""
    with tempfile.TemporaryDirectory() as folder:
        for name, data in files:
            path = os.path.join(folder, name)
            with open(path, "wb") as out:
                out.write(data)
            aws("s3api", "put-object", "--bucket", bucket, "--key", "setup/" + name, "--body", path)


def read_object(aws, bucket, key):
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "object")
        if aws("s3api", "get-object", "--bucket", bucket, "--key", key, path, quiet=True) is None:
            return None
        with open(path, "rb") as handle:
            return handle.read()


def agreed(question, yes):
    if yes:
        return True
    if not sys.stdin.isatty():
        raise Stop("nobody is here to confirm; add --yes")
    return input(question + " [y/N] ").strip().lower() in ("y", "yes")


def gather(given, aws, stack):
    """The settings: what was set before, then the old file, then the options of this run."""
    settings, notes = dict(SETTINGS, groups=[], projects=[], subnets=[]), []
    if stack:
        saved = read_object(aws, output(stack, "Bucket"), "setup/settings.json")
        if saved:
            settings.update(json.loads(saved))
    if given.old_file:
        found, notes = from_docker_machine(given.old_file, given.runner)
        settings.update({k: v for k, v in found.items() if v != ""})
    for key in ("gitlab", "type", "max", "disk", "webhook"):
        if getattr(given, key) is not None:
            settings[key] = getattr(given, key)
    if given.idle is not None:
        settings["idle"] = given.idle
        settings.pop("policy", None)
    if given.spot is not None:
        settings["spot"] = given.spot
    for key in ("groups", "projects", "subnets"):
        if getattr(given, key) is not None:
            settings[key] = [v.strip() for v in getattr(given, key).split(",") if v.strip()]
    if not settings.get("gitlab"):
        raise Stop("say where GitLab is: --gitlab https://gitlab.example.com")
    try:
        settings["gitlab"] = _http_url("--gitlab", settings["gitlab"], required=True)
        settings["webhook"] = _http_url("--webhook", settings.get("webhook") or "")
    except Exception as error:
        raise Stop(str(error))
    if not settings["groups"] and not settings["projects"]:
        raise Stop("say what the dashboard should watch: --groups my-group, or --projects my-group/app")
    if any("\n" in v for v in settings["groups"] + settings["projects"]):
        raise Stop("a group or project name holds a line break")
    if not 1 <= settings["max"] <= 1000 or not 0 <= settings["idle"] <= settings["max"] or not 10 <= settings["disk"] <= 2000:
        raise Stop("--max must be 1 to 1000, --idle at most --max, and --disk 10 to 2000")
    return settings, notes


def questions(given, runner_token, read_token):
    """At a terminal, what is missing is asked for instead of refused."""
    if not given.gitlab:
        old = from_docker_machine(given.old_file, given.runner)[0]["gitlab"] if given.old_file else ""
        given.gitlab = setup.gitlab_address(old)
    if not read_token or not (given.groups or given.projects):
        gitlab, read_token, ca_file, given.gitlab = setup.sign_in(given.gitlab, given.ca_file or "", read_token)
        given.ca_file = ca_file or None
        if not (given.groups or given.projects):
            print()
            groups, projects = setup.choose(gitlab)
            given.groups, given.projects = ",".join(groups), ",".join(projects)
    if not runner_token:
        where = ("groups/" + given.groups.split(",")[0]) if given.groups else given.projects.split(",")[0]
        print("\nNow make a runner in GitLab. Give it a test tag for the start, such as aws-test, and copy its token (glrt-...):\n  %s/%s/-/runners/new" % (
            given.gitlab, where))
        while not runner_token:
            runner_token = getpass.getpass("Runner token (it stays hidden): ").strip()
    print()
    return runner_token, read_token


def up(given):
    aws, name = Aws(given.region, given.profile), given.name
    account = aws("sts", "get-caller-identity")["Account"]
    stack = stack_of(aws, name)
    if stack and stack["StackStatus"] in ("ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "DELETE_FAILED"):
        raise Stop("an earlier try is left over. Remove it first: runnerlight aws down --name " + name)
    if stack and not output(stack, "Bucket"):
        raise Stop("there is already a stack named %s that Runnerlight did not make, or that is being changed now" % name)
    runner_token = one_line(given.runner_token_file) if given.runner_token_file else ""
    read_token = one_line(given.read_token_file) if given.read_token_file else ""
    if not stack and sys.stdin.isatty():
        runner_token, read_token = questions(given, runner_token, read_token)
    settings, notes = gather(given, aws, stack)
    if not stack and not (runner_token and read_token):
        raise Stop("two files are needed: --runner-token-file (from GitLab: create a runner, with a test tag for now) and "
                   "--read-token-file (an access token with the read_api scope)")
    ca = b""
    if given.ca_file:
        with open(given.ca_file, "rb") as handle:
            ca = handle.read()
        settings["ca"] = base64.b64encode(ca).decode()
    ca = base64.b64decode(settings.get("ca", ""))
    with tempfile.TemporaryDirectory() as folder:
        ca_path = ""
        if ca:
            ca_path = os.path.join(folder, "ca.pem")
            with open(ca_path, "wb") as out:
                out.write(ca)
        version = ""
        if read_token:
            try:
                version = GitLab(settings["gitlab"], read_token, ca_path).version()
            except GitLabError as error:
                if error.status:
                    raise Stop("--read-token-file: %s" % error)
                say("Note: %s from here. The machines in AWS must reach it." % error)
        if runner_token and token_works(settings, runner_token, ca_path) is False:
            raise Stop("--runner-token-file: GitLab does not know this runner token")
    if given.runner_version or not settings.get("release") or version:
        settings["release"] = runner_for(version, given.runner_version)

    vpc, subnets = network(aws, settings["subnets"])
    settings["subnets"] = subnets
    arch = architecture(aws, settings["type"])
    old = {p["ParameterKey"]: p["ParameterValue"] for p in (stack or {}).get("Parameters", [])}
    if old and old["Vpc"] != vpc:
        raise Stop("the network cannot be changed. Make a second setup with another --name, then remove this one")

    say("%s in account %s, region %s:" % ("Change" if stack else "Make", account, aws.region))
    say("  1 small machine (t3.small) that is always on, with GitLab's runner %s and the dashboard" % settings["release"]["version"])
    say("  up to %d job machines (%s%s), one job on each, only while there is work%s" % (
        settings["max"], settings["type"], ", spot" if settings["spot"] else "",
        ", plus idle ones as your schedule asks" if any(p["idle_count"] for p in settings.get("policy") or fleet.policies(settings["idle"])) else ""))
    say("  1 private bucket, 1 role, 2 security groups. No open port.")
    say("AWS charges you for the machines, disks and traffic. `runnerlight aws down` removes everything.")
    for note in notes:
        say("Check: " + note)
    if not agreed("Go on?", given.yes):
        say("Nothing was done.")
        return 1

    password = ""
    if not stack:
        password = secrets.token_urlsafe(15)
    path = "/runnerlight/%s/" % name
    changed = settings.get("secrets_at", "")
    for key, value in (("runner-token", runner_token), ("read-token", read_token), ("password", password and hash_password(password))):
        if value:
            aws("ssm", "put-parameter", given={"Name": path + key, "Value": value, "Type": "SecureString", "Overwrite": True})
            changed = str(time.time())
    settings["secrets_at"] = changed

    parameters = {"Vpc": vpc, "Subnets": ",".join(subnets), "JobType": settings["type"], "JobDisk": str(settings["disk"]),
                  "JobMachines": str(settings["max"]), "JobSpot": "yes" if settings["spot"] else "no", "JobImage": image(aws, arch),
                  # A new image for the manager would replace it, with its history. It keeps the one it has.
                  "ManagerImage": old.get("ManagerImage") or image(aws, "x86_64")}
    order = {"StackName": name, "TemplateBody": template(), "Capabilities": ["CAPABILITY_IAM"],
             "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in parameters.items()]}
    if stack:
        try:
            aws("cloudformation", "update-stack", given=order)
        except Stop as error:
            if "No updates are to be performed" not in str(error):
                raise
        bucket = output(stack, "Bucket")
    else:
        aws("cloudformation", "create-stack", given=order)
        bucket = ""
        while not bucket:
            made = aws("cloudformation", "describe-stack-resource", "--stack-name", name, "--logical-resource-id", "Bucket", quiet=True)
            detail = (made or {}).get("StackResourceDetail", {})
            if detail.get("ResourceStatus") == "CREATE_COMPLETE":
                bucket = detail["PhysicalResourceId"]
            else:
                now = stack_of(aws, name)
                if not now or not now["StackStatus"].startswith("CREATE"):
                    wait_for_stack(aws, name, "Making it")
                    raise Stop("the setup was not made; see CloudFormation in the AWS console")
                time.sleep(PAUSE)

    files = {"bundle.tar.gz": bundle(), "config.toml": runner_config(settings, name, bucket, aws.region).encode(),
             "runnerlight.ini": dashboard_config(settings).encode()}
    if ca:
        files["gitlab-ca.pem"] = ca
    if given.licence:
        with open(given.licence, "rb") as handle:
            settings["licence"] = handle.read().decode()
    if settings.get("licence"):
        files["licence"] = settings["licence"].encode()
    wanted = {"version": __version__, "runner": settings["release"], "secrets": path, "secrets_at": changed, "token_mark": fleet.TOKEN,
              "files": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
    serial = hashlib.sha256(json.dumps(wanted, sort_keys=True).encode()).hexdigest()[:16]
    with open(aws_manager.__file__, "rb") as handle:
        manager = handle.read()
    upload(aws, bucket, [("manager.py", manager)] + sorted(files.items()) + [
        ("settings.json", json.dumps(settings).encode()), ("wanted.json", json.dumps(dict(wanted, serial=serial), sort_keys=True).encode())])
    stack = wait_for_stack(aws, name, "Changing it" if old else "Making it")
    # AWS must not end machines to even out its zones: a job may be running there. CloudFormation cannot say this.
    aws("autoscaling", "suspend-processes", "--auto-scaling-group-name", name + "-jobs", "--scaling-processes", "AZRebalance")
    if password:
        say("Dashboard password (shown once): " + password)

    say("  Waiting for the manager to install itself...")
    until = time.time() + given.wait * 60
    while time.time() < until:
        told = json.loads(read_object(aws, bucket, "status/manager.json") or b"{}")
        if told.get("serial") == serial:
            if told["state"] == "ready":
                say("Ready: %s" % told["words"])
                say("Run a job with the runner's test tag. Watch it here: runnerlight aws open --name %s --region %s" % (name, aws.region))
                return 0
            raise Stop("the manager could not finish: %s\nIt tries again every five minutes. After a change here, run the same command again" % told["words"])
        time.sleep(PAUSE * 2)
    raise Stop("the manager has not answered in %d minutes. Can its subnet reach the internet and GitLab?\n"
               "Look again later with: runnerlight aws status --name %s --region %s" % (given.wait, name, aws.region))


def need_stack(aws, name):
    stack = stack_of(aws, name)
    if not stack:
        raise Stop("there is no setup named %s in %s" % (name, aws.region))
    return stack


def status(given):
    aws = Aws(given.region, given.profile)
    stack = need_stack(aws, given.name)
    say("Setup: %s" % stack["StackStatus"])
    group = (aws("autoscaling", "describe-auto-scaling-groups", "--auto-scaling-group-names", given.name + "-jobs") or {}).get("AutoScalingGroups")
    if group:
        say("Job machines: %d now, up to %d" % (len(group[0]["Instances"]), group[0]["MaxSize"]))
    bucket = output(stack, "Bucket")
    told = json.loads(read_object(aws, bucket, "status/manager.json") or b"{}") if bucket else {}
    wanted = json.loads(read_object(aws, bucket, "setup/wanted.json") or b"{}") if bucket else {}
    if not told:
        say("Manager: no word from it yet")
        return 1
    say("Manager: %s, %s (Runnerlight %s, runner %s)" % (
        told["state"] if told["serial"] == wanted.get("serial") else "a newer setup is on its way; last word: " + told["state"],
        time.strftime("%d %b %H:%M", time.localtime(told["at"])), told["version"], told["runner"]))
    say("  " + told["words"])
    return 0 if told["state"] == "ready" else 1


def open_dashboard(given):
    aws = Aws(given.region, given.profile)
    stack = need_stack(aws, given.name)
    if not shutil.which("session-manager-plugin"):
        raise Stop("Amazon's Session Manager plugin is missing. Install it: "
                   "https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html")
    say("Open http://127.0.0.1:%d in your browser. Stop with Ctrl+C." % given.port)
    return subprocess.call(aws.base + ["ssm", "start-session", "--target", output(stack, "Manager"),
                                       "--document-name", "AWS-StartPortForwardingSession", "--parameters",
                                       json.dumps({"portNumber": ["8080"], "localPortNumber": [str(given.port)]})])


def empty_group(aws, group):
    """Its machines are protected from being removed, which would hold up CloudFormation for an hour. Lets them go."""
    if aws("autoscaling", "update-auto-scaling-group", "--auto-scaling-group-name", group, "--min-size", "0", "--max-size", "0",
           "--desired-capacity", "0", "--no-new-instances-protected-from-scale-in", quiet=True) is None:
        return  # there is no such group (any more)
    for _ in range(120):
        found = aws("autoscaling", "describe-auto-scaling-groups", "--auto-scaling-group-names", group)["AutoScalingGroups"]
        left = found[0]["Instances"] if found else []
        if not left:
            return
        held = [i["InstanceId"] for i in left if i["ProtectedFromScaleIn"] and i["LifecycleState"] == "InService"]
        for start in range(0, len(held), 50):  # AWS takes 50 at a time
            aws("autoscaling", "set-instance-protection", "--auto-scaling-group-name", group, "--no-protected-from-scale-in",
                "--instance-ids", *held[start:start + 50], quiet=True)
        time.sleep(PAUSE)


def down(given):
    aws, name = Aws(given.region, given.profile), given.name
    stack = need_stack(aws, name)
    if "/runnerlight" not in json.dumps(aws("cloudformation", "get-template", "--stack-name", name)):
        raise Stop("the stack %s was not made by Runnerlight" % name)
    say("This ends every running job and removes the machines, the cache and the dashboard's history of %s in %s." % (name, aws.region))
    if not agreed("Remove it?", given.yes):
        say("Nothing was done.")
        return 1
    manager, bucket = output(stack, "Manager"), output(stack, "Bucket")
    if not bucket:  # a setup that failed half way
        made = aws("cloudformation", "describe-stack-resource", "--stack-name", name, "--logical-resource-id", "Bucket", quiet=True) or {}
        bucket = made.get("StackResourceDetail", {}).get("PhysicalResourceId", "")
    if manager:
        # First the manager, so that it starts no new machines.
        aws("ec2", "stop-instances", "--instance-ids", manager, quiet=True)
    empty_group(aws, name + "-jobs")
    if bucket:
        subprocess.run(aws.base + ["s3", "rm", "--recursive", "--only-show-errors", "s3://%s/" % bucket], check=False)
    aws("cloudformation", "delete-stack", "--stack-name", name)
    while True:
        left = stack_of(aws, name)
        if not left or left["StackStatus"] == "DELETE_COMPLETE":
            break
        if left["StackStatus"] == "DELETE_FAILED":
            raise Stop("AWS could not remove everything. Run the same command again, or see CloudFormation in the console")
        time.sleep(PAUSE)
    for key in ("runner-token", "read-token", "password"):
        aws("ssm", "delete-parameter", "--name", "/runnerlight/%s/%s" % (name, key), quiet=True)
    say("Removed. Delete the runner in GitLab too, and the two tokens.")
    return 0


def arguments(parser):
    parser.description = "Autoscaled runners in your own AWS account. Uses Amazon's `aws` program and your sign-in."
    actions = parser.add_subparsers(dest="action", required=True, metavar="action")
    common = {"--name": {"default": "runnerlight", "help": "name of the setup (default: %(default)s)"},
              "--region": {"help": "AWS region (default: the one of your aws program)"}, "--profile": {"help": "profile of your aws program"}}
    made = {}
    for action, words in (("up", "make it, or change it: run it again with new options"), ("status", "how it is doing"),
                          ("open", "open the dashboard through AWS, without an open port"), ("down", "remove everything")):
        made[action] = one = actions.add_parser(action, help=words, description=words[0].upper() + words[1:])
        for option, more in common.items():
            one.add_argument(option, **more)
    for action in ("up", "down"):
        made[action].add_argument("--yes", action="store_true", help="do not ask")
    made["open"].add_argument("--port", type=int, default=8080, help="port on this machine (default: %(default)s)")
    add = made["up"].add_argument
    add("--from", dest="old_file", metavar="FILE", help="take the settings from a config.toml that uses Docker Machine")
    add("--runner", help="with --from: which runner, by its name")
    add("--gitlab", help="GitLab's address")
    add("--runner-token-file", help="file with the token of a new runner (glrt-...)")
    add("--read-token-file", help="file with an access token with the read_api scope, for the dashboard")
    add("--groups", help="GitLab groups to watch, separated by commas")
    add("--projects", help="GitLab projects to watch, separated by commas")
    add("--type", help="type of the job machines (default: %s)" % SETTINGS["type"])
    add("--max", type=int, help="most jobs at once, each on its own machine (default: %d)" % SETTINGS["max"])
    add("--idle", type=int, help="machines kept ready on working days, 8:00 to 18:00 UTC (default: 0)")
    add("--spot", action="store_true", default=None, help="cheaper machines that AWS may take back during a job")
    add("--no-spot", dest="spot", action="store_false", help="regular machines")
    add("--disk", type=int, help="disk of a job machine in GB (default: %d)" % SETTINGS["disk"])
    add("--subnets", help="subnets to use, separated by commas (default: those of the default network)")
    add("--webhook", help="address for alerts (Mattermost, Slack)")
    add("--ca-file", help="your own certificate authority, if GitLab's certificate comes from one")
    add("--licence", help="licence file, for more than 20 jobs at once")
    add("--runner-version", help="version of GitLab's runner (default: the one that matches GitLab)")
    add("--wait", type=int, default=20, help="minutes to wait for the manager (default: %(default)s)")


def run(given):
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", given.name):
        raise Stop("--name: 2 to 31 small letters, digits and dashes, beginning with a letter")
    return {"up": up, "status": status, "open": open_dashboard, "down": down}[given.action](given)
