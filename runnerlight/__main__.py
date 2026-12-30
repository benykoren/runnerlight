"""Runnerlight's command line."""
import argparse
import getpass
import logging
import os
import secrets
import signal
import sys
import threading
import time
import webbrowser

from . import __version__, advise, aws, cost, demo, fleet, licence, migrate, report, setup
from .alerts import Teller
from .config import DEFAULT_PATH, Config, ConfigError
from .gitlab import GitLab, GitLabError, read_metrics
from .kube import Kubernetes
from .sites import ask as ask_site
from .sso import Refused, SingleSignOn
from .store import Store
from .watcher import Watcher
from .web import hash_password, make_server


def has_password(config):
    return bool(config.password_text) or bool(config.password_file) and os.path.isfile(config.password_file)


def serve(config, no_password=False, watcher=None):
    if not no_password and not has_password(config):
        print("No dashboard password yet. Run: runnerlight set-password", file=sys.stderr)
    store = watcher.store if watcher else Store(config.data_dir)
    watcher, teller, stop = watcher or Watcher(config, store), Teller(config, store), threading.Event()
    server = make_server(config, store, watcher, no_password)
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())

    def after():
        teller.tell()
        state = watcher.state()
        report.send_when_due(config, store, teller, advice=state["advice"], cost=state["cost"])

    watching = threading.Thread(target=watcher.run, args=(stop, after), daemon=True)
    watching.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if no_password:
        address = "http://127.0.0.1:%d" % server.server_address[1]
        print("\nOpen %s   (Ctrl+C ends it)" % address, flush=True)
        if sys.stdout.isatty():
            webbrowser.open(address)
    else:
        logging.info("runnerlight %s on %s:%d", __version__, *server.server_address[:2])
    stop.wait()
    server.shutdown()
    watching.join(timeout=30)
    if not watching.is_alive():
        store.close()
    return 0


def check(config):
    """Everything that can be wrong in the settings, tried now and said plainly."""
    bad = 0

    def line(ok, text):
        nonlocal bad
        bad += not ok
        print("%s  %s" % ("ok     " if ok else "PROBLEM", text))

    line(True, "settings read from %s" % config.path)
    try:
        gitlab = GitLab(config.gitlab_url, config.token, config.ca_file)
    except (OSError, ValueError) as error:
        line(False, "ca_file: %s" % error)
        return 1
    try:
        line(True, "GitLab %s answers at %s" % (gitlab.version(), config.gitlab_url))
    except GitLabError as error:
        line(False, str(error))
        return 1
    for name in config.projects:
        try:
            project = gitlab.project(name)
            gitlab.finished_jobs(int(project["id"]))
            line(True, "project %s: jobs can be read" % project["path_with_namespace"])
        except GitLabError as error:
            line(False, "project %s: %s" % (name, error))
    for name in config.groups:
        try:
            line(True, "group %s: %d projects" % (name, len(gitlab.group_projects(name))))
        except GitLabError as error:
            line(False, "group %s: %s" % (name, error))
    for url in config.metrics_urls:
        try:
            seen = read_metrics(url)
            line(True, "runner %s at %s, up to %s jobs at once" % (seen["version"], url, seen["concurrent"]))
        except GitLabError as error:
            line(False, "runner at %s: %s" % (url, error))
    if config.namespaces:
        try:
            line(True, "Kubernetes: %d job pods seen now in %s" % (
                len(Kubernetes(config).notes()), ", ".join(config.namespaces)))
        except (GitLabError, OSError) as error:
            line(False, str(error))
    for site in config.sites:
        try:
            line(True, "site %s: Runnerlight %s" % (site["name"], ask_site(site)["version"]))
        except (GitLabError, OSError) as error:
            line(False, "site %s: %s" % (site["name"], error))
    if config.sso:
        try:
            SingleSignOn(config.sso).start()
            line(True, "single sign-on: %s answers. Its application needs this address: %s/sso/back" % (
                config.sso["issuer"], config.sso["public_url"]))
        except (Refused, OSError) as error:
            line(False, "single sign-on: %s" % error)
    rights = licence.state(config, 0)
    line(not rights["notice"] or rights["paid"], "licence: %s" % (
        rights["notice"] or ("%s, up to %d jobs at once, until %s" % (rights["name"], rights["jobs"], rights["until"])
                             if rights["paid"] else "free version, up to %d jobs at once" % rights["jobs"])))
    if (config.sites or config.sso) and not rights["paid"]:
        line(False, "several sites and single sign-on need a licence; they stay off")
    if not config.metrics_urls:
        print("note     no runner is watched directly ([runner] metrics_urls is empty)")
    if not (config.webhook_url or config.smtp_host):
        print("note     alerts show on the dashboard only (no webhook or mail server is set)")
    line(has_password(config), "dashboard password is set")
    return 1 if bad else 0


def set_password(config):
    if not config.password_file:
        print("[web] password_file is empty in %s" % config.path, file=sys.stderr)
        return 1
    if sys.stdin.isatty():
        password = getpass.getpass("New dashboard password: ")
        if getpass.getpass("Again: ") != password:
            print("The two do not match.", file=sys.stderr)
            return 1
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 10:
        print("Use at least 10 characters.", file=sys.stderr)
        return 1
    # Written through the existing file, so that its owner and permissions stay as the installer made them.
    handle = os.open(config.password_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(handle, "w") as out:
        out.write(hash_password(password) + "\n")
    print("Saved.")
    return 0


def test_alert(config):
    teller = Teller(config, None)
    if not teller.ways():
        print("No webhook or mail server is set under [alerts].", file=sys.stderr)
        return 1
    worked = teller.send("Test from Runnerlight: alerts reach you.")
    print("Sent." if worked else "Nothing was sent; see the lines above.")
    return 0 if worked else 1


def room_now(config):
    """How many jobs the watched runners take at once."""
    room = 0
    for url in config.metrics_urls:
        try:
            room += read_metrics(url)["concurrent"] or 0
        except GitLabError as error:
            print("The runner at %s: %s" % (url, error), file=sys.stderr)
    return room


def show_report(config):
    store = Store(config.data_dir)
    print(report.text(store, cost=cost.figures(config, store, room_now(config) if config.cost_month else 0, time.time())))
    store.close()
    return 0


def show_advice(config):
    store = Store(config.data_dir)
    found = advise.advice(store.finished(time.time() - advise.DAYS * 86400), room_now(config))
    store.close()
    print(found["words"])
    for row in found["table"]:
        print("  %4d at once: 95%% wait up to %s%s" % (row["size"], advise.span(row["wait"]), "   <- today" if row["size"] == found["size"] else ""))
    return 0


def questions(path):
    """`runnerlight setup`: also what the installer runs at the end of a first installation."""
    def start(config):
        good = check(config) == 0
        return setup.restart() and good

    return setup.setup(path or os.environ.get("RUNNERLIGHT_CONFIG") or DEFAULT_PATH, start)


def main():
    parser = argparse.ArgumentParser(prog="runnerlight", description="CI runners you can see into.")
    parser.add_argument("--config", help="settings file (default: %s)" % DEFAULT_PATH)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    with_settings = {"serve": (serve, "run the dashboard and the alerts"),
                     "check": (check, "try every setting and say what is wrong"),
                     "set-password": (set_password, "set the dashboard password"),
                     "test-alert": (test_alert, "send a test alert"),
                     "report": (show_report, "print the last seven days"),
                     "advise": (show_advice, "how many jobs at once your runners should take")}
    for name, (_, words) in with_settings.items():
        commands.add_parser(name, help=words, description=words)
    commands.add_parser("setup", help="fill in the settings by answering questions")
    for name, words in (("try", "look at your own GitLab now, without installing"), ("demo", "look at made-up jobs, without GitLab")):
        commands.add_parser(name, help=words, description=words).add_argument("--port", type=int, default=8080)
    commands.add_parser("version", help="print the version")
    commands.add_parser("site-key", help="make a key with which another Runnerlight may read this one's summary")
    migrate.arguments(commands.add_parser("migrate", help="turn a Docker Machine setup into one for GitLab's autoscaler"))
    fleet.arguments(commands.add_parser("cloud-setup", help="write the files for a new autoscaled setup on AWS"))
    aws.arguments(commands.add_parser("aws", help="autoscaled runners in your AWS account, made with one command"))
    given = parser.parse_args()
    if given.command == "version":
        print(__version__)
        return 0
    if given.command == "site-key":
        print(secrets.token_urlsafe(32))
        return 0
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if given.command == "setup":
            return questions(given.config)
        if given.command == "try":
            logging.getLogger().setLevel(logging.WARNING)
            return setup.try_it(lambda config: serve(config, no_password=True), given.port)
        if given.command == "demo":
            settings = demo.config(given.port)
            return serve(settings, no_password=True, watcher=demo.watcher(settings))
        if given.command in ("migrate", "cloud-setup", "aws"):
            return {"migrate": migrate, "cloud-setup": fleet, "aws": aws}[given.command].run(given)
        return with_settings[given.command][0](Config(given.config))
    except ConfigError as error:
        print("Settings: %s" % error, file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\nStopped here.%s" % (" What AWS already began goes on." if given.command == "aws" else ""), file=sys.stderr)
        return 130
    except OSError as error:
        print("Error: %s" % error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
