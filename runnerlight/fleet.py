"""Writes the files for GitLab's own autoscaler: a config.toml for the runner manager, and Terraform for AWS.

Runnerlight only writes files. It never touches a cloud account.
"""
import json
import os
import re

TOKEN = "PUT-THE-NEW-RUNNER-TOKEN-HERE"

IMAGE_HELP = """The machines need an image that already has Docker, with the login user in the `docker` group.
Docker Machine installed Docker by itself; the autoscaler does not. One way to make such an image:

1. Start a small machine from Amazon Linux 2023.
2. On it: `sudo dnf install -y docker && sudo systemctl enable docker && sudo usermod -aG docker ec2-user`
3. Create an image (AMI) from that machine, then remove the machine.
4. Give the image's id to Terraform as `image_id`."""


def literal(value):
    """A value as TOML writes it. JSON's text form is also valid in TOML, apart from the DEL character."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, list):
        return "[%s]" % ", ".join(literal(v) for v in value)
    if isinstance(value, dict):
        return "{%s}" % ", ".join("%s = %s" % (name(k), literal(v)) for k, v in value.items())
    return value.isoformat()  # dates and times


def name(key):
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else literal(key)


def toml(table, path=(), depth=0):
    """Plain values first, then tables, as TOML needs them."""
    pad, lines, later = "  " * depth, [], []
    for key, value in table.items():
        if isinstance(value, dict):
            later.append((key, [value], False))
        elif isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            later.append((key, value, True))
        else:
            lines.append("%s%s = %s" % (pad, name(key), literal(value)))
    for key, tables, many in later:
        where = path + (name(key),)
        for one in tables:
            head = ("[[%s]]" if many else "[%s]") % ".".join(where)
            lines += ["", "  " * (len(where) - 1) + head] + toml(one, where, len(where) - 1)
    return lines


def hcl(text):
    """Text as Terraform writes it: like JSON, with its own markers for templates doubled."""
    return json.dumps(str(text), ensure_ascii=False).replace("${", "$${").replace("%{", "%%{")


def terraform(f):
    """f: name, region, instance_type, subnets, security_groups, vpc, max_instances, disk_gb, disk_type, spot,
    zone, instance_profile, tags, public"""
    todo = [("image_id", "An image with Docker, and the login user in the docker group.", "string")]
    if not f["subnets"]:
        todo.append(("subnet_ids", "Subnets for the job machines; they must reach GitLab.", "list(string)"))
    if not f["security_groups"]:
        todo.append(("vpc_id", "The network of those subnets.", "string"))
        todo.append(("manager_security_group_id", "Security group of the machine that runs gitlab-runner.", "string"))
    todo.append(("manager_role_name", "IAM role of the machine that runs gitlab-runner.", "string"))
    out = ["# Written by Runnerlight. Read it before you apply it: it creates machines that cost money.",
           "terraform {", "  required_providers {", "    aws = { source = \"hashicorp/aws\" }", "  }", "}", "",
           "provider \"aws\" {", "  region = %s" % hcl(f["region"]), "}", ""]
    for key, words, kind in todo:
        out += ["variable \"%s\" {" % key, "  description = %s" % hcl(words), "  type        = %s" % kind, "}", ""]
    groups = "[%s]" % ", ".join(hcl(g) for g in f["security_groups"]) if f["security_groups"] else "[aws_security_group.jobs.id]"
    subnets = "[%s]" % ", ".join(hcl(s) for s in f["subnets"]) if f["subnets"] else "var.subnet_ids"
    if not f["security_groups"]:
        out += ["# Only the runner manager may connect to the job machines.",
                "resource \"aws_security_group\" \"jobs\" {", "  name   = %s" % hcl(f["name"]), "  vpc_id = var.vpc_id",
                "  ingress {", "    from_port       = 22", "    to_port         = 22", "    protocol        = \"tcp\"",
                "    security_groups = [var.manager_security_group_id]", "  }",
                "  egress {", "    from_port   = 0", "    to_port     = 0", "    protocol    = \"-1\"",
                "    cidr_blocks = [\"0.0.0.0/0\"]", "  }", "}", ""]
    out += ["resource \"aws_launch_template\" \"jobs\" {", "  name_prefix   = %s" % hcl(f["name"] + "-"),
            "  image_id      = var.image_id"]
    if not f["spot"]:
        out.append("  instance_type = %s" % hcl(f["instance_type"]))
    out += ["  network_interfaces {", "    associate_public_ip_address = %s" % ("true" if f["public"] else "false"),
            "    security_groups             = %s" % groups, "  }",
            "  metadata_options {", "    http_tokens                 = \"required\""]
    if f["instance_profile"]:
        out += ["    # 2, so that jobs in containers can still use the machine's role, as they did before.",
                "    http_put_response_hop_limit = 2"]
    out += ["  }"]
    if f["instance_profile"]:
        out += ["  iam_instance_profile {", "    name = %s" % hcl(f["instance_profile"]), "  }"]
    out += ["  block_device_mappings {", "    device_name = \"/dev/xvda\" # the image's own root device; Ubuntu uses /dev/sda1",
            "    ebs {", "      volume_size           = %d" % f["disk_gb"], "      volume_type           = %s" % hcl(f["disk_type"]),
            "      encrypted             = true", "      delete_on_termination = true", "    }", "  }", "}", "",
            "resource \"aws_autoscaling_group\" \"jobs\" {", "  name                  = %s" % hcl(f["name"]),
            "  min_size              = 0", "  desired_capacity      = 0", "  max_size              = %d" % f["max_instances"],
            "  vpc_zone_identifier   = %s" % subnets,
            "  # The runner decides how many machines there are. These three keep AWS from ending one mid-job.",
            "  protect_from_scale_in = true", "  suspended_processes   = [\"AZRebalance\"]",
            "  lifecycle {", "    ignore_changes = [desired_capacity]", "  }"]
    if f["spot"]:
        out += ["  mixed_instances_policy {", "    instances_distribution {", "      on_demand_base_capacity                  = 0",
                "      on_demand_percentage_above_base_capacity = 0", "      spot_allocation_strategy                 = \"price-capacity-optimized\"",
                "    }", "    launch_template {", "      launch_template_specification {",
                "        launch_template_id = aws_launch_template.jobs.id", "        version            = aws_launch_template.jobs.latest_version",
                "      }", "      # Add similar types here: more choice means fewer interruptions.",
                "      override {", "        instance_type = %s" % hcl(f["instance_type"]), "      }", "    }", "  }"]
    else:
        out += ["  launch_template {", "    id      = aws_launch_template.jobs.id",
                "    version = aws_launch_template.jobs.latest_version", "  }"]
    for key, value in [("Name", f["name"])] + [t for t in f["tags"] if t[0] != "Name"]:
        out += ["  tag {", "    key                 = %s" % hcl(key), "    value               = %s" % hcl(value),
                "    propagate_at_launch = true", "  }"]
    out += ["}", "", "data \"aws_caller_identity\" \"me\" {}", "data \"aws_partition\" \"here\" {}", "",
            "# What GitLab's AWS plugin asks for, limited to this one group.",
            "resource \"aws_iam_role_policy\" \"manager\" {", "  name = %s" % hcl(f["name"]), "  role = var.manager_role_name",
            "  policy = jsonencode({", "    Version = \"2012-10-17\"", "    Statement = [",
            "      {", "        Effect   = \"Allow\"",
            "        Action   = [\"autoscaling:SetDesiredCapacity\", \"autoscaling:TerminateInstanceInAutoScalingGroup\"]",
            "        Resource = aws_autoscaling_group.jobs.arn", "      },",
            "      {", "        Effect   = \"Allow\"",
            "        Action   = [\"autoscaling:DescribeAutoScalingGroups\", \"ec2:DescribeInstances\"]",
            "        Resource = \"*\"", "      },",
            "      {", "        Effect   = \"Allow\"", "        Action   = [\"ec2-instance-connect:SendSSHPublicKey\"]",
            "        Resource = \"arn:${data.aws_partition.here.partition}:ec2:%s:${data.aws_caller_identity.me.account_id}:instance/*\"" % f["region"],
            "        Condition = {", "          StringEquals = { \"ec2:ResourceTag/aws:autoscaling:groupName\" = %s }" % hcl(f["name"]),
            "        }", "      },", "    ]", "  })", "}", ""]
    return "\n".join(out), [key for key, _, _ in todo]


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "runner"


def write(folder, files):
    """Refuses to replace anything. The files may hold secrets, so only their owner can read them."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    there = [n for n in files if os.path.exists(os.path.join(folder, n))]
    if there:
        raise OSError("%s already holds %s; choose another --out" % (folder, ", ".join(there)))
    for file, text in files.items():
        with os.fdopen(os.open(os.path.join(folder, file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                       encoding="utf-8") as out:
            out.write(text.rstrip("\n") + "\n")


def steps(variables, tf):
    lines = ["## Steps", ""]
    todo = []
    if tf:
        todo += ["Make an image with Docker (see below).",
                 "Read `%s`, then run `terraform init` and `terraform apply`. It asks for: %s." % (
                     tf, ", ".join("`%s`" % v for v in variables))]
    todo += ["In GitLab, create a new runner with the same scope and tags. Give it a test tag only, for now.",
             "On the runner manager, put the new runner's token in `config.toml` and copy its `[[runners]]` part into "
             "`/etc/gitlab-runner/config.toml`, next to what is there.",
             "Run `gitlab-runner fleeting install`, then restart gitlab-runner.",
             "Run one job with the test tag. When it works, move the real tags to the new runner."]
    return lines + ["%d. %s" % (i, t) for i, t in enumerate(todo, 1)]


def policies(idle):
    found = [{"idle_count": 0, "idle_time": "0s"}]
    if idle:
        found.append({"periods": ["* 8-17 * * mon-fri"], "timezone": "UTC", "idle_count": idle, "idle_time": "20m0s"})
    return found


def arguments(parser):
    parser.description = "Writes config.toml and main.tf for a new autoscaled setup on AWS. Creates nothing in the cloud."
    parser.add_argument("--gitlab", required=True, help="GitLab's address")
    parser.add_argument("--region", required=True)
    parser.add_argument("--type", default="m7i.large", help="machine type (default: %(default)s)")
    parser.add_argument("--max", type=int, default=10, help="most machines at once, one job on each (default: %(default)s)")
    parser.add_argument("--idle", type=int, default=0, help="machines kept ready on working days, 8:00 to 18:00 UTC (default: %(default)s)")
    parser.add_argument("--spot", action="store_true", help="cheaper machines that AWS may take back during a job")
    parser.add_argument("--name", default="gitlab-jobs", help="name of the group (default: %(default)s)")
    parser.add_argument("--out", default="runnerlight-cloud", help="folder for the files (default: %(default)s)")


def run(given):
    if not 1 <= given.max <= 1000 or not 0 <= given.idle <= given.max:
        raise OSError("--max must be 1 to 1000, and --idle at most --max")
    group = slug(given.name)
    tf, variables = terraform({
        "name": group, "region": given.region, "instance_type": given.type, "subnets": [], "security_groups": [],
        "max_instances": given.max, "disk_gb": 40, "disk_type": "gp3", "spot": given.spot, "instance_profile": "",
        "tags": [], "public": False})
    config = {"concurrent": given.max, "runners": [{
        "name": group, "url": given.gitlab, "token": TOKEN, "executor": "docker-autoscaler",
        "docker": {"image": "alpine:latest"},
        "autoscaler": {"plugin": "aws", "capacity_per_instance": 1, "max_use_count": 1, "max_instances": given.max,
                       "plugin_config": {"name": group},
                       "connector_config": {"username": "ec2-user", "use_external_addr": False}, "policy": policies(given.idle)}}]}
    text = ["# A new autoscaled setup on AWS", "",
            "Up to %d machines of type %s%s, one job on each, removed after it." % (
                given.max, given.type, ", spot" if given.spot else ""), ""]
    write(given.out, {"config.toml": "\n".join(toml(config)), "main.tf": tf, "README.md": "\n".join(
        text + steps(variables, "main.tf") + ["", "## The image", "", IMAGE_HELP])})
    print("Written to %s. Start with README.md." % given.out)
    return 0
