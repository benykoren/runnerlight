"""Questions instead of a settings file: `runnerlight setup` for a server, `runnerlight try` for a first look without installing."""
import getpass
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlencode

from .config import Config, ConfigError, _http_url
from .gitlab import GitLab, GitLabError, read_metrics

METRICS = "http://127.0.0.1:9252/metrics"
RUNNER_CONFIG = "/etc/gitlab-runner/config.toml"


def ask(question, default=""):
    said = input("%s%s: " % (question, " [%s]" % default if default else "")).strip()
    return said or default


def with_value(text, section, key, value):
    """The settings text with one value changed and every comment kept."""
    if "\n" in value or "\r" in value:
        raise ValueError("a setting must be one line")
    lines, inside, end = text.split("\n"), False, None
    for number, line in enumerate(lines):
        if line.startswith("["):
            inside = line.strip() == "[%s]" % section
        if inside:
            if re.match(re.escape(key) + r"\s*=", line):
                lines[number] = ("%s = %s" % (key, value)).rstrip()
                return "\n".join(lines)
            if line.strip():
                end = number
    if end is None:
        return "%s\n\n[%s]\n%s = %s\n" % (text.rstrip("\n"), section, key, value)
    lines.insert(end + 1, "%s = %s" % (key, value))
    return "\n".join(lines)


def gitlab_address(default=""):
    while True:
        try:
            said = ask("GitLab's address", default or "https://gitlab.com")
            return _http_url("The address", said if "://" in said else "https://" + said, required=True)
        except ConfigError as error:
            print("  %s" % error)


def token_link(url):
    return "%s/-/user_settings/personal_access_tokens?%s" % (url, urlencode({"name": "Runnerlight", "scopes": "read_api"}))


def sign_in(url, ca_file="", token=""):
    """Asks until GitLab accepts. Returns (GitLab, token, certificate file)."""
    print("\nRunnerlight needs an access token that can only read. This page makes one, with the right box already ticked:\n  %s" % token_link(url))
    while True:
        token = token or getpass.getpass("Token (it stays hidden): ").strip()
        if not token:
            continue
        gitlab = GitLab(url, token, ca_file)
        try:
            print("  GitLab %s says hello." % gitlab.version())
        except GitLabError as error:
            print("  %s" % error)
            if "CERTIFICATE" in str(error).upper():
                ca_file = ask("  GitLab uses your own certificate authority. File with its certificate")
                if not os.path.isfile(ca_file):
                    print("  There is no such file.")
                    ca_file = ""
            else:
                if error.status is None:
                    url = gitlab_address(url)
                token = ""
            continue
        try:
            more = set(gitlab.get("/personal_access_tokens/self").get("scopes") or []) - {"read_api", "read_user", "self_rotate"}
            if more:
                print("  Note: this token can do more than Runnerlight needs (%s). One with read_api only is safer." % ", ".join(sorted(more)))
        except GitLabError:
            pass  # group and project tokens, or an older GitLab
        return gitlab, token, ca_file, url


def choose(gitlab):
    """(groups, projects) to watch, picked from what the token can see."""
    groups = [g["full_path"] for g in gitlab.pages("/groups", [("min_access_level", 20), ("top_level_only", "true")], 3)]
    projects = [] if groups else [p["path_with_namespace"] for p in gitlab.pages(
        "/projects", [("membership", "true"), ("archived", "false"), ("simple", "true"), ("order_by", "last_activity_at")], 1)]
    names, kind = (groups, "groups") if groups else (projects, "projects")
    if not names:
        print("  This token sees no group and no project of yours.")
    for number, name in enumerate(names[:30], 1):
        print("  %2d  %s" % (number, name))
    if len(names) > 30:
        print("      and %d more; you can type a name" % (len(names) - 30))
    while True:
        said = ask("\nWhich %s to watch? Numbers or names, separated by commas" % kind, "1" if len(names) == 1 else "")
        picked, wrong = [], []
        for one in filter(None, (p.strip() for p in said.split(","))):
            if one.isdigit() and 1 <= int(one) <= min(30, len(names)):
                picked.append(names[int(one) - 1])
                continue
            try:  # a name that is not on the list: a subgroup, or a project
                if kind == "groups":
                    gitlab.group_projects(one)
                else:
                    gitlab.project(one)
                picked.append(one)
            except GitLabError:
                wrong.append(one)
        if wrong:
            print("  Not found: %s" % ", ".join(wrong))
        elif picked:
            return (picked, []) if kind == "groups" else ([], picked)


def local_runner():
    """The metrics address of a runner on this machine, or advice on how to show them."""
    try:
        seen = read_metrics(METRICS)
        print("  Found a runner here: %s, up to %s jobs at once." % (seen["version"], seen["concurrent"]))
        return METRICS
    except GitLabError:
        pass
    if os.path.exists(RUNNER_CONFIG):
        print("  There is a runner here, but it does not show its numbers. Add this as the first line of %s\n"
              "  and restart it, then Runnerlight can say when it is full:  listen_address = \"127.0.0.1:9252\"" % RUNNER_CONFIG)
        return METRICS
    return ""


def write(path, text, mode=0o640):
    """Through the existing file, so that the owner and mode the installer gave it stay."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as out:
        out.write(text)


def setup(path, start):
    """Fills in the settings of an installed Runnerlight. start(config) checks them, and tells whether all is well."""
    from .web import hash_password
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    folder = os.path.dirname(path)
    found = re.search(r"^url = (\S+)", text, re.M)
    known = found.group(1) if found and "example.internal" not in found.group(1) else ""
    print("Five questions, then you have a dashboard. Nothing is sent anywhere but to your GitLab.\n")
    url = gitlab_address(known)
    gitlab, token, ca_file, url = sign_in(url)
    print()
    groups, projects = choose(gitlab)
    metrics = local_runner()
    webhook = ""
    while True:
        said = ask("\nA webhook for alerts, Mattermost or Slack (Enter to skip)")
        try:
            webhook = _http_url("The webhook", said)
            break
        except ConfigError as error:
            print("  %s" % error)
    for section, key, value in (("gitlab", "url", url), ("gitlab", "groups", ", ".join(groups)), ("gitlab", "projects", ", ".join(projects)),
                                ("gitlab", "ca_file", ca_file), ("runner", "metrics_urls", metrics), ("alerts", "webhook_url", webhook)):
        text = with_value(text, section, key, value)
    write(os.path.join(folder, "gitlab-token"), token + "\n")
    write(path, text)
    password_file, password = os.path.join(folder, "password"), ""
    if not os.path.exists(password_file) or not os.path.getsize(password_file):
        password = secrets.token_urlsafe(12)
        write(password_file, hash_password(password) + "\n")
    print()
    config = Config(path)
    good = start(config)
    address = "http%s://%s:%d" % ("s" if config.tls_cert else "", config.listen_host, config.listen_port)
    print("\nDashboard: %s" % address)
    if password:
        print("Password (shown once): %s" % password)
    if config.listen_host in ("127.0.0.1", "::1") and sys.stdout.isatty():
        print("From your own computer: ssh -L %d:127.0.0.1:%d this-machine, then open the address." % (config.listen_port, config.listen_port))
    return 0 if good else 1


def try_it(serve, port):
    """The dashboard for this user, on this machine, until Ctrl+C. Leaves nothing behind."""
    url = gitlab_address()
    gitlab, token, ca_file, url = sign_in(url)
    print()
    groups, projects = choose(gitlab)
    metrics = local_runner()
    folder = tempfile.mkdtemp(prefix="runnerlight-")  # readable by this user only
    try:
        write(os.path.join(folder, "token"), token, 0o600)
        text = ""
        for section, key, value in (("gitlab", "url", url), ("gitlab", "token_file", folder + "/token"), ("gitlab", "groups", ", ".join(groups)),
                                    ("gitlab", "projects", ", ".join(projects)), ("gitlab", "ca_file", ca_file), ("runner", "metrics_urls", metrics),
                                    ("web", "listen", "127.0.0.1:%d" % port), ("storage", "data_dir", folder)):
            text = with_value(text, section, key, value)
        write(os.path.join(folder, "runnerlight.ini"), text.lstrip("\n"), 0o600)
        return serve(Config(os.path.join(folder, "runnerlight.ini")))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def restart():
    if shutil.which("systemctl"):
        return subprocess.run(["systemctl", "restart", "runnerlight"]).returncode == 0
    return False
