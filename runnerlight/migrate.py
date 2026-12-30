"""Turns a Docker Machine setup into one for GitLab's autoscaler, and lists what needs a person.

GitLab removes Docker Machine in version 20.0. The mapping follows GitLab's own table:
https://docs.gitlab.com/runner/runner_autoscale/
"""
import copy
import math
import re

from . import fleet

OLD = ("docker+machine", "docker-ssh+machine")
SECRET = re.compile(r"secret|password|access-key|token|userdata", re.I)
CLOUDS = {"google": ("googlecloud", {"name": "PUT-THE-INSTANCE-GROUP-HERE", "project": "", "zone": ""}),
          "azure": ("azure", {"name": "PUT-THE-SCALE-SET-HERE", "subscription_id": "", "resource_group_name": ""})}
# Options of Docker Machine's AWS driver that this file moves, or that have no meaning any more.
MOVED = {"region", "zone", "vpc-id", "subnet-id", "security-group", "instance-type", "root-size", "volume-type", "tags",
         "request-spot-instance", "iam-instance-profile", "private-address-only", "use-private-address"}
GONE = {"access-key", "secret-key", "session-token", "keypair-name", "ssh-keypath", "ssh-user", "ami", "spot-price",
        "block-duration-minutes", "security-group-readonly", "retries", "device-name", "metadata-token",
        "metadata-token-response-hop-limit"}


class Runner:
    """One [[runners]] entry on its way over, with what a person should know about it."""

    def __init__(self, old, concurrent, taken):
        self.old, self.concurrent, self.notes, self.moved = old, concurrent, [], []
        self.machine = old.get("machine") or {}
        self.name = str(old.get("name") or "runner")
        self.group = base = fleet.slug(self.name)
        number = 2
        while self.group in taken:
            self.group, number = "%s-%d" % (base, number), number + 1
        taken.add(self.group)
        self.options = self._options()
        self.driver = str(self.machine.get("MachineDriver") or "")
        self.max = int(old.get("limit") or concurrent or 1)

    def note(self, text):
        self.notes.append(text)

    def _options(self):
        found = {}
        for option in self.machine.get("MachineOptions") or []:
            key, equals, value = str(option).lstrip("-").partition("=")
            found.setdefault(key, []).append(value if equals else "true")
        return found

    def option(self, key, default=""):
        return self.options.get("amazonec2-" + key, [default])[-1]

    def yes(self, key):
        return self.option(key, "false").lower() in ("true", "1", "yes")

    def period(self, text):
        """[second] minute hour day month weekday [year] -> minute hour day month weekday"""
        parts = str(text).split()
        if len(parts) == 5:
            return " ".join(parts)
        if len(parts) not in (6, 7) or parts[0] not in ("*", "0", "0-59") or (len(parts) == 7 and parts[6] != "*"):
            self.note("The period `%s` has no exact match. It was left out; add a policy for it by hand." % text)
            return None
        return " ".join("*" if p == "?" else p for p in parts[1:6])

    def policy(self, source, periods=None, zone=None):
        count, seconds = int(source.get("IdleCount") or 0), int(source.get("IdleTime") or 0)
        factor = float(source.get("IdleScaleFactor") or 0)
        out = {}
        if periods:
            out["periods"] = periods
        if zone:
            out["timezone"] = zone
        if factor > 0 and count > 0:
            # Before: idle = factor x busy, between IdleCountMin and IdleCount.
            # Now: all machines = scale_factor x busy, up to a limit; past it, busy + idle_count.
            out["idle_count"] = int(source.get("IdleCountMin") or 1)
            out["scale_factor"] = round(1 + factor, 3)
            out["scale_factor_limit"] = math.ceil(count * (1 + 1 / factor))
            self.note("`IdleScaleFactor = %g` became `scale_factor = %g` with a limit of %d. The new rule counts busy "
                      "machines too, so compare the number of idle machines in the first days." % (
                          factor, out["scale_factor"], out["scale_factor_limit"]))
        else:
            out["idle_count"] = count
        out["idle_time"] = "%dm%ds" % divmod(seconds, 60)
        return out

    def policies(self):
        m = self.machine
        found = [self.policy(m)]
        if m.get("OffPeakPeriods"):
            periods = [p for p in map(self.period, m["OffPeakPeriods"]) if p]
            if periods:
                found.append(self.policy({"IdleCount": m.get("OffPeakIdleCount"), "IdleTime": m.get("OffPeakIdleTime")},
                                         periods, m.get("OffPeakTimezone")))
        for part in m.get("autoscaling") or []:
            periods = [p for p in map(self.period, part.get("Periods") or []) if p]
            if periods:
                found.append(self.policy(part, periods, part.get("Timezone")))
        if any(p["idle_count"] for p in found):
            self.note("With idle machines, the new runner takes a job only when a machine is ready. In a burst, jobs wait "
                      "in GitLab instead of starting a machine at once. Set `preemptive_mode = false` in a policy to change that.")
        return found

    def config(self):
        new = copy.deepcopy({k: v for k, v in self.old.items() if k not in (
            "machine", "executor", "token", "id", "token_obtained_at", "token_expires_at")})
        new.update(token=fleet.TOKEN, executor="docker-autoscaler")
        scale = {"plugin": "aws", "capacity_per_instance": 1}
        uses = int(self.machine.get("MaxBuilds") or 0)
        if uses:
            scale["max_use_count"] = uses
        else:
            self.note("`MaxBuilds` was not set, so machines are reused without end, for jobs of different projects too. "
                      "Set `max_use_count = 1` for a clean machine per job.")
        scale["max_instances"] = self.max
        self.moved += ["machines at once: %d" % self.max, "jobs per machine before it is replaced: %s" % (uses or "no limit")]
        if self.driver == "amazonec2":
            scale["plugin_config"] = {"name": self.group}
            private = self.yes("private-address-only") or self.yes("use-private-address")
            scale["connector_config"] = {"username": "ec2-user", "use_external_addr": not private}
            if not private:
                self.note("The runner connected to the machines' public addresses, and still will. If the runner manager is in "
                          "the same network, set `use_external_addr = false` and `associate_public_ip_address = false`.")
            user = self.option("ssh-user", "ubuntu")
            if user != "ec2-user":
                self.note("The login user was `%s`. The new one is `ec2-user`, as on Amazon Linux. Change `username` if your "
                          "new image has another." % user)
        elif self.driver in CLOUDS:
            plugin, values = CLOUDS[self.driver]
            values = dict(values)
            if self.driver == "google":
                values["project"] = self.options.get("google-project", [""])[-1]
                values["zone"] = self.options.get("google-zone", [""])[-1]
            else:
                values["subscription_id"] = self.options.get("azure-subscription-id", [""])[-1]
                values["resource_group_name"] = self.options.get("azure-resource-group", [""])[-1]
            scale.update(plugin=plugin, plugin_config=values, connector_config={"username": "PUT-THE-LOGIN-USER-HERE"})
            self.note("Runnerlight writes Terraform for AWS only. Create the %s yourself, with an image that has Docker, and fill in "
                      "`plugin_config`." % ("instance group" if self.driver == "google" else "scale set"))
        else:
            scale.update(plugin="PUT-THE-PLUGIN-HERE", plugin_config={"name": self.group})
            self.note("There is no official plugin for the driver `%s`. GitLab lists community plugins at "
                      "https://docs.gitlab.com/runner/fleet_scaling/fleeting/" % (self.driver or "unknown"))
        scale["policy"] = self.policies()
        if self.machine.get("MaxGrowthRate"):
            self.note("`MaxGrowthRate = %s` has no equal. To slow down the start of machines, see `scale_throttle`." % self.machine["MaxGrowthRate"])
        if self.old.get("executor") == "docker-ssh+machine":
            self.note("The old executor was `docker-ssh+machine`; jobs now run in the container directly, without SSH into it.")
        new["autoscaler"] = scale
        return new

    def terraform(self):
        if self.driver != "amazonec2":
            return None, []
        region, group = self.option("region", "us-east-1"), self.option("security-group")
        subnets = [s for s in self.options.get("amazonec2-subnet-id", []) if s]
        ids = [g for g in self.options.get("amazonec2-security-group", []) if g.startswith("sg-")]
        if group and not ids:
            self.note("The security group was named (`%s`); the new setup makes its own, open to the runner manager only." % group)
        if subnets and self.option("zone"):
            self.note("The machines stay in one zone. Add subnets in other zones so that a shortage in one does not stop your jobs.")
        if self.option("ami"):
            self.note("The old image `%s` probably has no Docker: Docker Machine installed it on each new machine." % self.option("ami"))
        if self.option("spot-price"):
            self.note("The highest spot price was left out; without one you pay the going price, at most the regular one.")
        if self.option("access-key"):
            self.note("AWS keys stood in the old file. The new setup uses the runner manager's IAM role instead. "
                      "Delete those keys once nothing uses them.")
        tags = self.option("tags").split(",") if self.option("tags") else []
        if len(tags) % 2:
            self.note("The tags could not be read as pairs and were left out.")
            tags = []
        for key in sorted(self.options):
            short = key.replace("amazonec2-", "", 1)
            if short not in MOVED | GONE:
                shown = "" if SECRET.search(key) else " = %s" % self.options[key][-1]
                self.note("The option `%s%s` was not moved. Check whether you need it." % (key, shown))
        size = self.option("root-size", "16")
        kind = self.option("instance-type", "t2.micro")
        self.moved += ["machine type: %s%s" % (kind, ", spot" if self.yes("request-spot-instance") else ""), "region: " + region]
        return fleet.terraform({
            "name": self.group, "region": region, "instance_type": kind, "subnets": subnets, "security_groups": ids,
            "max_instances": self.max, "disk_gb": max(int(size) if size.isdigit() else 16, 16),
            "disk_type": self.option("volume-type", "gp2"), "spot": self.yes("request-spot-instance"),
            "instance_profile": self.option("iam-instance-profile"), "tags": list(zip(tags[::2], tags[1::2])),
            "public": not (self.yes("private-address-only") or self.yes("use-private-address"))})


def convert(text):
    """{file name: content}, and the number of runners that were moved"""
    import tomllib
    old = tomllib.loads(text)
    runners = old.get("runners") or []
    todo = [r for r in runners if r.get("executor") in OLD]
    if not todo:
        return {}, 0
    concurrent, taken, files, new = int(old.get("concurrent") or 1), set(), {}, []
    lines = ["# From Docker Machine to GitLab's autoscaler", "",
             "GitLab removes Docker Machine in version 20.0, planned for May 2027. The old and the new runner can work side by side, "
             "so nothing has to stop.", ""]
    if len(runners) > len(todo):
        others = len(runners) - len(todo)
        lines += ["One other runner in this file does not use Docker Machine. Leave it as it is." if others == 1 else
                  "%d other runners in this file do not use Docker Machine. Leave them as they are." % others, ""]
    variables = []
    for raw in todo:
        one = Runner(raw, concurrent, taken)
        config = one.config()
        tf, asks = one.terraform()
        if tf:
            files["%s.tf" % one.group if len(todo) > 1 else "main.tf"] = tf
            variables += [a for a in asks if a not in variables]
        new.append(config)
        lines += ["## Runner: %s" % one.name, "", "Moved: %s." % "; ".join(one.moved), "", "Look at these yourself:", ""]
        lines += ["- " + n for n in one.notes] + [""]
    # Each file is complete by itself, and Terraform wants one such setup per folder.
    if len([f for f in files if f.endswith(".tf")]) > 1:
        lines += ["> Put each `.tf` file in a folder of its own before you run Terraform.", ""]
    where = "main.tf" if "main.tf" in files else "the .tf files" if files else ""
    lines += fleet.steps(variables, where)
    lines += ["", "When the new runner has done all the work for a few days: unregister the old one, and remove the machines that "
              "`docker-machine ls` still shows. They cost money until you do.", ""]
    if files:
        lines += ["## The image", "", fleet.IMAGE_HELP, ""]
    lines += ["`config.toml` here may hold secrets copied from your old file, such as cache keys. Do not send it to anybody. "
              "This file and the `.tf` files hold none."]
    files["config.toml"] = "\n".join(fleet.toml({"concurrent": concurrent, "runners": new}))
    files["README.md"] = "\n".join(lines)
    return files, len(todo)


def arguments(parser):
    parser.description = ("Reads a config.toml that uses Docker Machine and writes the new one, Terraform for AWS and a list "
                          "of what to check. The old file stays as it is, and nothing is sent anywhere.")
    parser.add_argument("file", help="usually /etc/gitlab-runner/config.toml")
    parser.add_argument("--out", default="runnerlight-migration", help="folder for the files (default: %(default)s)")


def run(given):
    try:
        __import__("tomllib")
    except ImportError:
        raise OSError("this command needs Python 3.11 or newer; it can run on any machine that has a copy of the file")
    with open(given.file, encoding="utf-8") as handle:
        text = handle.read()
    try:
        files, moved = convert(text)
    except ValueError as error:
        raise OSError("%s cannot be read: %s" % (given.file, error))
    if not moved:
        print("No runner in %s uses Docker Machine. GitLab 20.0 does not affect it in this way." % given.file)
        return 0
    fleet.write(given.out, files)
    print("%d runner%s moved. Start with %s/README.md: it lists what to check." % (moved, "" if moved == 1 else "s", given.out))
    return 0
