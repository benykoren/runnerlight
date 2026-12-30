"use strict";
// The same as runnerlight/migrate.py and runnerlight/fleet.py, for the browser. tests/test_site.py holds the two together:
// it gives both the same files and wants the same answer, letter for letter.
const Convert = (() => {
  const TOKEN = "PUT-THE-NEW-RUNNER-TOKEN-HERE";
  const OLD = ["docker+machine", "docker-ssh+machine"];
  const SECRET = /secret|password|access-key|token|userdata/i;
  const CLOUDS = {google: ["googlecloud", {name: "PUT-THE-INSTANCE-GROUP-HERE", project: "", zone: ""}],
    azure: ["azure", {name: "PUT-THE-SCALE-SET-HERE", subscription_id: "", resource_group_name: ""}]};
  const MOVED = ["region", "zone", "vpc-id", "subnet-id", "security-group", "instance-type", "root-size", "volume-type", "tags",
    "request-spot-instance", "iam-instance-profile", "private-address-only", "use-private-address"];
  const GONE = ["access-key", "secret-key", "session-token", "keypair-name", "ssh-keypath", "ssh-user", "ami", "spot-price",
    "block-duration-minutes", "security-group-readonly", "retries", "device-name", "metadata-token",
    "metadata-token-response-hop-limit"];
  const IMAGE_HELP = `The machines need an image that already has Docker, with the login user in the \`docker\` group.
Docker Machine installed Docker by itself; the autoscaler does not. One way to make such an image:

1. Start a small machine from Amazon Linux 2023.
2. On it: \`sudo dnf install -y docker && sudo systemctl enable docker && sudo usermod -aG docker ec2-user\`
3. Create an image (AMI) from that machine, then remove the machine.
4. Give the image's id to Terraform as \`image_id\`.`;

  // Whole numbers travel as BigInt and the others as Number, so that 2.0 does not come out as 2.
  const whole = v => BigInt(Math.trunc(Number(v) || 0));
  const isTable = v => v !== null && typeof v === "object" && !Array.isArray(v) && !(v instanceof Date);
  const plain = n => String(Number(Number(n).toPrecision(6)));  // like %g
  function three(n) {  // to three decimals, a tie to the even one, as Python does
    const scaled = n * 1000, low = Math.floor(scaled);
    return scaled - low === 0.5 && scaled / 1000 === n ? (low + low % 2) / 1000 : Number(n.toFixed(3));
  }
  function decimal(n) {
    if (Number.isNaN(n)) return "nan";
    if (!Number.isFinite(n)) return n > 0 ? "inf" : "-inf";
    if (Object.is(n, -0)) return "-0.0";
    const size = Math.abs(n);
    if (size !== 0 && (size < 1e-4 || size >= 1e16)) return n.toExponential().replace(/e([+-])(\d)$/, "e$10$2");
    return Number.isInteger(n) ? n.toFixed(1) : String(n);
  }

  function literal(v) {
    if (typeof v === "boolean") return v ? "true" : "false";
    if (typeof v === "bigint") return String(v);
    if (typeof v === "number") return decimal(v);
    if (typeof v === "string") return JSON.stringify(v).replaceAll("\x7f", "\\u007f");
    if (Array.isArray(v)) return `[${v.map(literal).join(", ")}]`;
    if (v instanceof Date) return v.toISOString();
    return `{${Object.entries(v).map(([k, one]) => `${name(k)} = ${literal(one)}`).join(", ")}}`;
  }
  const name = key => /^[A-Za-z0-9_-]+$/.test(key) ? key : literal(key);

  function toml(table, path = [], depth = 0) {
    const pad = "  ".repeat(depth), lines = [], later = [];
    for (const [key, value] of Object.entries(table)) {
      if (isTable(value)) later.push([key, [value], false]);
      else if (Array.isArray(value) && value.length && value.every(isTable)) later.push([key, value, true]);
      else lines.push(`${pad}${name(key)} = ${literal(value)}`);
    }
    for (const [key, tables, many] of later) {
      const where = [...path, name(key)], inner = "  ".repeat(where.length - 1);
      for (const one of tables) {
        lines.push("", inner + (many ? `[[${where.join(".")}]]` : `[${where.join(".")}]`), ...toml(one, where, where.length - 1));
      }
    }
    return lines;
  }

  const hcl = text => JSON.stringify(String(text)).replaceAll("${", () => "$${").replaceAll("%{", () => "%%{");
  const slug = text => text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "runner";

  function terraform(f) {
    const todo = [["image_id", "An image with Docker, and the login user in the docker group.", "string"]];
    if (!f.subnets.length) todo.push(["subnet_ids", "Subnets for the job machines; they must reach GitLab.", "list(string)"]);
    if (!f.security_groups.length) {
      todo.push(["vpc_id", "The network of those subnets.", "string"],
        ["manager_security_group_id", "Security group of the machine that runs gitlab-runner.", "string"]);
    }
    todo.push(["manager_role_name", "IAM role of the machine that runs gitlab-runner.", "string"]);
    const out = ["# Written by Runnerlight. Read it before you apply it: it creates machines that cost money.",
      "terraform {", "  required_providers {", "    aws = { source = \"hashicorp/aws\" }", "  }", "}", "",
      "provider \"aws\" {", `  region = ${hcl(f.region)}`, "}", ""];
    for (const [key, words, kind] of todo) out.push(`variable "${key}" {`, `  description = ${hcl(words)}`, `  type        = ${kind}`, "}", "");
    const groups = f.security_groups.length ? `[${f.security_groups.map(hcl).join(", ")}]` : "[aws_security_group.jobs.id]";
    const subnets = f.subnets.length ? `[${f.subnets.map(hcl).join(", ")}]` : "var.subnet_ids";
    if (!f.security_groups.length) {
      out.push("# Only the runner manager may connect to the job machines.",
        "resource \"aws_security_group\" \"jobs\" {", `  name   = ${hcl(f.name)}`, "  vpc_id = var.vpc_id",
        "  ingress {", "    from_port       = 22", "    to_port         = 22", "    protocol        = \"tcp\"",
        "    security_groups = [var.manager_security_group_id]", "  }",
        "  egress {", "    from_port   = 0", "    to_port     = 0", "    protocol    = \"-1\"",
        "    cidr_blocks = [\"0.0.0.0/0\"]", "  }", "}", "");
    }
    out.push("resource \"aws_launch_template\" \"jobs\" {", `  name_prefix   = ${hcl(f.name + "-")}`, "  image_id      = var.image_id");
    if (!f.spot) out.push(`  instance_type = ${hcl(f.instance_type)}`);
    out.push("  network_interfaces {", `    associate_public_ip_address = ${f.public ? "true" : "false"}`,
      `    security_groups             = ${groups}`, "  }", "  metadata_options {", "    http_tokens                 = \"required\"");
    if (f.instance_profile) {
      out.push("    # 2, so that jobs in containers can still use the machine's role, as they did before.", "    http_put_response_hop_limit = 2");
    }
    out.push("  }");
    if (f.instance_profile) out.push("  iam_instance_profile {", `    name = ${hcl(f.instance_profile)}`, "  }");
    out.push("  block_device_mappings {", "    device_name = \"/dev/xvda\" # the image's own root device; Ubuntu uses /dev/sda1",
      "    ebs {", `      volume_size           = ${f.disk_gb}`, `      volume_type           = ${hcl(f.disk_type)}`,
      "      encrypted             = true", "      delete_on_termination = true", "    }", "  }", "}", "",
      "resource \"aws_autoscaling_group\" \"jobs\" {", `  name                  = ${hcl(f.name)}`,
      "  min_size              = 0", "  desired_capacity      = 0", `  max_size              = ${f.max_instances}`,
      `  vpc_zone_identifier   = ${subnets}`,
      "  # The runner decides how many machines there are. These three keep AWS from ending one mid-job.",
      "  protect_from_scale_in = true", "  suspended_processes   = [\"AZRebalance\"]",
      "  lifecycle {", "    ignore_changes = [desired_capacity]", "  }");
    if (f.spot) {
      out.push("  mixed_instances_policy {", "    instances_distribution {", "      on_demand_base_capacity                  = 0",
        "      on_demand_percentage_above_base_capacity = 0", "      spot_allocation_strategy                 = \"price-capacity-optimized\"",
        "    }", "    launch_template {", "      launch_template_specification {",
        "        launch_template_id = aws_launch_template.jobs.id", "        version            = aws_launch_template.jobs.latest_version",
        "      }", "      # Add similar types here: more choice means fewer interruptions.",
        "      override {", `        instance_type = ${hcl(f.instance_type)}`, "      }", "    }", "  }");
    } else {
      out.push("  launch_template {", "    id      = aws_launch_template.jobs.id", "    version = aws_launch_template.jobs.latest_version", "  }");
    }
    for (const [key, value] of [["Name", f.name], ...f.tags.filter(t => t[0] !== "Name")]) {
      out.push("  tag {", `    key                 = ${hcl(key)}`, `    value               = ${hcl(value)}`, "    propagate_at_launch = true", "  }");
    }
    out.push("}", "", "data \"aws_caller_identity\" \"me\" {}", "data \"aws_partition\" \"here\" {}", "",
      "# What GitLab's AWS plugin asks for, limited to this one group.",
      "resource \"aws_iam_role_policy\" \"manager\" {", `  name = ${hcl(f.name)}`, "  role = var.manager_role_name",
      "  policy = jsonencode({", "    Version = \"2012-10-17\"", "    Statement = [",
      "      {", "        Effect   = \"Allow\"",
      "        Action   = [\"autoscaling:SetDesiredCapacity\", \"autoscaling:TerminateInstanceInAutoScalingGroup\"]",
      "        Resource = aws_autoscaling_group.jobs.arn", "      },",
      "      {", "        Effect   = \"Allow\"",
      "        Action   = [\"autoscaling:DescribeAutoScalingGroups\", \"ec2:DescribeInstances\"]",
      "        Resource = \"*\"", "      },",
      "      {", "        Effect   = \"Allow\"", "        Action   = [\"ec2-instance-connect:SendSSHPublicKey\"]",
      "        Resource = \"arn:${data.aws_partition.here.partition}:ec2:" + f.region + ":${data.aws_caller_identity.me.account_id}:instance/*\"",
      "        Condition = {", `          StringEquals = { "ec2:ResourceTag/aws:autoscaling:groupName" = ${hcl(f.name)} }`,
      "        }", "      },", "    ]", "  })", "}", "");
    return [out.join("\n"), todo.map(t => t[0])];
  }

  function steps(variables, tf) {
    const todo = [];
    if (tf) {
      todo.push("Make an image with Docker (see below).",
        `Read \`${tf}\`, then run \`terraform init\` and \`terraform apply\`. It asks for: ${variables.map(v => `\`${v}\``).join(", ")}.`);
    }
    todo.push("In GitLab, create a new runner with the same scope and tags. Give it a test tag only, for now.",
      "On the runner manager, put the new runner's token in `config.toml` and copy its `[[runners]]` part into `/etc/gitlab-runner/config.toml`, next to what is there.",
      "Run `gitlab-runner fleeting install`, then restart gitlab-runner.",
      "Run one job with the test tag. When it works, move the real tags to the new runner.");
    return todo;
  }

  class Runner {
    constructor(old, concurrent, taken) {
      this.old = old; this.notes = []; this.moved = [];
      this.machine = old.machine || {};
      this.name = String(old.name || "runner");
      const base = slug(this.name);
      this.group = base;
      for (let number = 2; taken.has(this.group); number++) this.group = `${base}-${number}`;
      taken.add(this.group);
      this.options = new Map();
      for (const option of this.machine.MachineOptions || []) {
        const text = String(option).replace(/^-+/, ""), at = text.indexOf("=");
        const key = at < 0 ? text : text.slice(0, at);
        this.options.set(key, [...(this.options.get(key) || []), at < 0 ? "true" : text.slice(at + 1)]);
      }
      this.driver = String(this.machine.MachineDriver || "");
      this.max = Number(old.limit || concurrent || 1);
    }
    note(text) { this.notes.push(text); }
    last(key, other = "") { return this.options.has(key) ? this.options.get(key).at(-1) : other; }
    option(key, other = "") { return this.last("amazonec2-" + key, other); }
    yes(key) { return ["true", "1", "yes"].includes(this.option(key, "false").toLowerCase()); }

    period(text) {
      const parts = String(text).trim().split(/\s+/).filter(Boolean);
      if (parts.length === 5) return parts.join(" ");
      if (![6, 7].includes(parts.length) || !["*", "0", "0-59"].includes(parts[0]) || (parts.length === 7 && parts[6] !== "*")) {
        this.note(`The period \`${text}\` has no exact match. It was left out; add a policy for it by hand.`);
        return null;
      }
      return parts.slice(1, 6).map(p => p === "?" ? "*" : p).join(" ");
    }

    policy(source, periods, zone) {
      const count = Number(whole(source.IdleCount)), seconds = Number(whole(source.IdleTime)), factor = Number(source.IdleScaleFactor || 0), out = {};
      if (periods && periods.length) out.periods = periods;
      if (zone) out.timezone = zone;
      if (factor > 0 && count > 0) {
        out.idle_count = whole(source.IdleCountMin || 1);
        out.scale_factor = three(1 + factor);
        out.scale_factor_limit = BigInt(Math.ceil(count * (1 + 1 / factor)));
        this.note(`\`IdleScaleFactor = ${plain(factor)}\` became \`scale_factor = ${plain(out.scale_factor)}\` with a limit of ${out.scale_factor_limit}. ` +
          "The new rule counts busy machines too, so compare the number of idle machines in the first days.");
      } else out.idle_count = BigInt(count);
      out.idle_time = `${Math.floor(seconds / 60)}m${seconds % 60}s`;
      return out;
    }

    policies() {
      const m = this.machine, found = [this.policy(m)], good = list => list.map(p => this.period(p)).filter(Boolean);
      if (m.OffPeakPeriods && m.OffPeakPeriods.length) {
        const periods = good(m.OffPeakPeriods);
        if (periods.length) found.push(this.policy({IdleCount: m.OffPeakIdleCount, IdleTime: m.OffPeakIdleTime}, periods, m.OffPeakTimezone));
      }
      for (const part of m.autoscaling || []) {
        const periods = good(part.Periods || []);
        if (periods.length) found.push(this.policy(part, periods, part.Timezone));
      }
      if (found.some(p => p.idle_count)) {
        this.note("With idle machines, the new runner takes a job only when a machine is ready. In a burst, jobs wait " +
          "in GitLab instead of starting a machine at once. Set `preemptive_mode = false` in a policy to change that.");
      }
      return found;
    }

    config() {
      const fresh = {};
      for (const [key, value] of Object.entries(this.old)) {
        if (!["machine", "executor", "token", "id", "token_obtained_at", "token_expires_at"].includes(key)) fresh[key] = value;
      }
      fresh.token = TOKEN; fresh.executor = "docker-autoscaler";
      const scale = {plugin: "aws", capacity_per_instance: 1n}, uses = whole(this.machine.MaxBuilds);
      if (uses) scale.max_use_count = uses;
      else {
        this.note("`MaxBuilds` was not set, so machines are reused without end, for jobs of different projects too. " +
          "Set `max_use_count = 1` for a clean machine per job.");
      }
      scale.max_instances = BigInt(this.max);
      this.moved.push(`machines at once: ${this.max}`, `jobs per machine before it is replaced: ${uses || "no limit"}`);
      if (this.driver === "amazonec2") {
        scale.plugin_config = {name: this.group};
        const inside = this.yes("private-address-only") || this.yes("use-private-address");
        scale.connector_config = {username: "ec2-user", use_external_addr: !inside};
        if (!inside) {
          this.note("The runner connected to the machines' public addresses, and still will. If the runner manager is in " +
            "the same network, set `use_external_addr = false` and `associate_public_ip_address = false`.");
        }
        const user = this.option("ssh-user", "ubuntu");
        if (user !== "ec2-user") {
          this.note(`The login user was \`${user}\`. The new one is \`ec2-user\`, as on Amazon Linux. Change \`username\` if your new image has another.`);
        }
      } else if (Object.hasOwn(CLOUDS, this.driver)) {
        const [plugin, empty] = CLOUDS[this.driver], values = {...empty};
        if (this.driver === "google") { values.project = this.last("google-project"); values.zone = this.last("google-zone"); }
        else { values.subscription_id = this.last("azure-subscription-id"); values.resource_group_name = this.last("azure-resource-group"); }
        Object.assign(scale, {plugin, plugin_config: values, connector_config: {username: "PUT-THE-LOGIN-USER-HERE"}});
        this.note(`Runnerlight writes Terraform for AWS only. Create the ${this.driver === "google" ? "instance group" : "scale set"} yourself, with an image that has Docker, and fill in \`plugin_config\`.`);
      } else {
        Object.assign(scale, {plugin: "PUT-THE-PLUGIN-HERE", plugin_config: {name: this.group}});
        this.note(`There is no official plugin for the driver \`${this.driver || "unknown"}\`. GitLab lists community plugins at https://docs.gitlab.com/runner/fleet_scaling/fleeting/`);
      }
      scale.policy = this.policies();
      if (this.machine.MaxGrowthRate) this.note(`\`MaxGrowthRate = ${this.machine.MaxGrowthRate}\` has no equal. To slow down the start of machines, see \`scale_throttle\`.`);
      if (this.old.executor === "docker-ssh+machine") this.note("The old executor was `docker-ssh+machine`; jobs now run in the container directly, without SSH into it.");
      fresh.autoscaler = scale;
      return fresh;
    }

    terraform() {
      if (this.driver !== "amazonec2") return [null, []];
      const region = this.option("region", "us-east-1"), group = this.option("security-group");
      const subnets = (this.options.get("amazonec2-subnet-id") || []).filter(Boolean);
      const ids = (this.options.get("amazonec2-security-group") || []).filter(g => g.startsWith("sg-"));
      if (group && !ids.length) this.note(`The security group was named (\`${group}\`); the new setup makes its own, open to the runner manager only.`);
      if (subnets.length && this.option("zone")) this.note("The machines stay in one zone. Add subnets in other zones so that a shortage in one does not stop your jobs.");
      if (this.option("ami")) this.note(`The old image \`${this.option("ami")}\` probably has no Docker: Docker Machine installed it on each new machine.`);
      if (this.option("spot-price")) this.note("The highest spot price was left out; without one you pay the going price, at most the regular one.");
      if (this.option("access-key")) {
        this.note("AWS keys stood in the old file. The new setup uses the runner manager's IAM role instead. Delete those keys once nothing uses them.");
      }
      let tags = this.option("tags") ? this.option("tags").split(",") : [];
      if (tags.length % 2) { this.note("The tags could not be read as pairs and were left out."); tags = []; }
      for (const key of [...this.options.keys()].sort()) {
        const short = key.replace("amazonec2-", "");
        if (!MOVED.includes(short) && !GONE.includes(short)) {
          this.note(`The option \`${key}${SECRET.test(key) ? "" : " = " + this.last(key)}\` was not moved. Check whether you need it.`);
        }
      }
      const size = this.option("root-size", "16"), kind = this.option("instance-type", "t2.micro"), spot = this.yes("request-spot-instance");
      this.moved.push(`machine type: ${kind}${spot ? ", spot" : ""}`, "region: " + region);
      return terraform({name: this.group, region, instance_type: kind, subnets, security_groups: ids, max_instances: this.max,
        disk_gb: Math.max(/^\d+$/.test(size) ? Number(size) : 16, 16), disk_type: this.option("volume-type", "gp2"), spot,
        instance_profile: this.option("iam-instance-profile"), tags: tags.flatMap((t, i) => i % 2 ? [] : [[t, tags[i + 1]]]),
        public: !(this.yes("private-address-only") || this.yes("use-private-address"))});
    }
  }

  // {files: {name: text}, moved, others, runners: [{name, moved, notes}], steps}
  function convert(text) {
    const old = TOML.parse(text, {integersAsBigInt: true}), runners = old.runners || [];
    const todo = runners.filter(r => OLD.includes(r.executor)), others = runners.length - todo.length;
    if (!todo.length) return {files: {}, moved: 0, others, runners: [], steps: []};
    const concurrent = whole(old.concurrent || 1), taken = new Set(), files = {}, fresh = [], told = [], variables = [];
    const lines = ["# From Docker Machine to GitLab's autoscaler", "",
      "GitLab removes Docker Machine in version 20.0, planned for May 2027. The old and the new runner can work side by side, so nothing has to stop.", ""];
    if (others) lines.push(others === 1 ? "One other runner in this file does not use Docker Machine. Leave it as it is." : `${others} other runners in this file do not use Docker Machine. Leave them as they are.`, "");
    for (const raw of todo) {
      const one = new Runner(raw, concurrent, taken), config = one.config(), [tf, asks] = one.terraform();
      if (tf) {
        files[todo.length > 1 ? `${one.group}.tf` : "main.tf"] = tf;
        for (const a of asks) if (!variables.includes(a)) variables.push(a);
      }
      fresh.push(config);
      told.push({name: one.name, moved: one.moved, notes: one.notes});
      lines.push(`## Runner: ${one.name}`, "", `Moved: ${one.moved.join("; ")}.`, "", "Look at these yourself:", "", ...one.notes.map(n => "- " + n), "");
    }
    if (Object.keys(files).length > 1) lines.push("> Put each `.tf` file in a folder of its own before you run Terraform.", "");
    const some = Object.keys(files).length > 0, list = steps(variables, "main.tf" in files ? "main.tf" : some ? "the .tf files" : "");
    lines.push("## Steps", "", ...list.map((t, i) => `${i + 1}. ${t}`), "",
      "When the new runner has done all the work for a few days: unregister the old one, and remove the machines that `docker-machine ls` still shows. They cost money until you do.", "");
    if (some) lines.push("## The image", "", IMAGE_HELP, "");
    lines.push("`config.toml` here may hold secrets copied from your old file, such as cache keys. Do not send it to anybody. This file and the `.tf` files hold none.");
    files["config.toml"] = toml({concurrent, runners: fresh}).join("\n");
    files["README.md"] = lines.join("\n");
    return {files, moved: todo.length, others, runners: told, steps: list, image: some ? IMAGE_HELP : ""};
  }
  return {convert};
})();
if (typeof module !== "undefined") module.exports = Convert;
