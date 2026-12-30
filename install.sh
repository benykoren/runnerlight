#!/bin/sh
# Installs or updates Runnerlight from this folder. Needs no internet.
#   ./install.sh            install, or update to this version (goes back by itself if the new one does not start)
#   ./install.sh rollback   return to the version before
set -eu
umask 022

ROOT=${RUNNERLIGHT_ROOT:-}            # tests install into a folder
BASE=$ROOT/opt/runnerlight
ETC=$ROOT/etc/runnerlight
DATA=$ROOT/var/lib/runnerlight
UNITS=$ROOT/etc/systemd/system
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

say() { printf '%s\n' "$*"; }
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }

# The two places that touch the running system; tests replace them.
service() { if [ -n "${RUNNERLIGHT_SERVICE:-}" ]; then "$RUNNERLIGHT_SERVICE" "$@"; else systemctl "$@"; fi; }

version_of() { basename "$(readlink "$BASE/$1" 2>/dev/null || true)"; }

point() { # point current|previous VERSION, in one step
  ln -s "releases/$2" "$BASE/.$1.new.$$"
  mv -Tf "$BASE/.$1.new.$$" "$BASE/$1"
}

healthy() { # healthy VERSION: does the dashboard answer, and with this version?
  (cd "$BASE/current" && RUNNERLIGHT_WANT=$1 RUNNERLIGHT_CONFIG=$ETC/runnerlight.ini PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import json, os, ssl, sys, time, urllib.request
from runnerlight.config import Config, ConfigError
try:
    config = Config()
except ConfigError as error:
    sys.exit("Settings: %s" % error)
host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(config.listen_host, config.listen_host)
url = "%s://%s:%d/healthz" % ("https" if config.tls_cert else "http", "[%s]" % host if ":" in host else host, config.listen_port)
context = ssl.create_default_context(); context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
said = "no answer"
for _ in range(int(os.environ.get("RUNNERLIGHT_TRIES", "20"))):
    try:
        said = json.load(opener.open(url, timeout=3))["version"]
        if said == os.environ["RUNNERLIGHT_WANT"]:
            sys.exit(0)
    except Exception as error:
        said = str(error)
    time.sleep(1)
sys.exit("The dashboard at %s: %s" % (url, said))
PY
  )
}

runner_changed() { # runner_changed VERSION VERSION
  [ -f "$BASE/releases/$2/bin/gitlab-runner" ] && ! cmp -s "$BASE/releases/$1/bin/gitlab-runner" "$BASE/releases/$2/bin/gitlab-runner"
}

restart_runner() {
  [ -f "$UNITS/runnerlight-runner.service" ] || return 0
  say "The runner restarts once its running jobs have finished."
  service restart --no-block runnerlight-runner
}

configured() { [ -s "$ETC/gitlab-token" ] && ! grep -q '^url = https://gitlab.example.internal$' "$ETC/runnerlight.ini"; }

need() {
  [ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || die "run this as root"
  command -v python3 >/dev/null || die "python3 is missing"
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "python3 must be 3.9 or newer"
  python3 -c 'import sqlite3, ssl, hashlib; hashlib.scrypt' 2>/dev/null || die "this python3 lacks sqlite3 or scrypt"
}

rollback() {
  need
  now=$(version_of current); before=$(version_of previous)
  [ -n "$before" ] && [ -d "$BASE/releases/$before" ] || die "there is no earlier version"
  point current "$before"; point previous "$now"
  service restart runnerlight
  runner_changed "$now" "$before" && restart_runner
  healthy "$before" || die "version $before does not answer either"
  say "Back on $before (was $now)."
}

install() {
  need
  [ -f "$HERE/SHA256SUMS" ] || die "SHA256SUMS is missing: this is not a complete bundle (see tools/make-bundle.sh)"
  (cd "$HERE" && sha256sum --quiet -c SHA256SUMS) || die "files are damaged or were changed; nothing was installed"
  new=$(cat "$HERE/VERSION"); swapped=no
  case $new in ''|*[!0-9A-Za-z.-]*) die "bad version: $new";; esac
  old=$(version_of current); older=$(version_of previous)

  if [ -z "$ROOT" ] && ! id runnerlight >/dev/null 2>&1; then
    useradd --system --home-dir /var/lib/runnerlight --no-create-home --shell /usr/sbin/nologin runnerlight
  fi
  mkdir -p "$BASE/releases" "$ETC" "$DATA" "$UNITS" "$ROOT/usr/local/bin"

  if [ "$new" != "$old" ]; then
    rm -rf "$BASE/releases/.new"
    mkdir "$BASE/releases/.new"
    cp -R "$HERE/runnerlight" "$HERE/main.py" "$HERE/VERSION" "$HERE/LICENSE" "$HERE/install.sh" "$HERE/runnerlight.ini.example" "$BASE/releases/.new/"
    [ ! -d "$HERE/bin" ] || cp -R "$HERE/bin" "$BASE/releases/.new/"
    rm -rf "$BASE/releases/$new"
    mv "$BASE/releases/.new" "$BASE/releases/$new"
  fi

  if [ "$new" = "$old" ] && [ -f "$HERE/bin/gitlab-runner" ] && ! cmp -s "$HERE/bin/gitlab-runner" "$BASE/releases/$new/bin/gitlab-runner"; then
    # The same Runnerlight with another runner: swap that one file.
    mkdir -p "$BASE/releases/$new/bin"
    cp "$HERE/bin/gitlab-runner" "$BASE/releases/$new/bin/.new"
    mv -f "$BASE/releases/$new/bin/.new" "$BASE/releases/$new/bin/gitlab-runner"
    swapped=yes
  fi

  [ -f "$ETC/runnerlight.ini" ] || sed "s#= /etc/runnerlight/#= $ETC/#; s#= /var/lib/runnerlight#= $DATA#" "$HERE/runnerlight.ini.example" >"$ETC/runnerlight.ini"
  for f in gitlab-token password; do [ -f "$ETC/$f" ] || : >"$ETC/$f"; chmod 640 "$ETC/$f"; done
  chmod 640 "$ETC/runnerlight.ini"; chmod 750 "$DATA"
  if [ -z "$ROOT" ]; then
    chgrp runnerlight "$ETC/runnerlight.ini" "$ETC/gitlab-token" "$ETC/password"
    chown runnerlight:runnerlight "$DATA"
  fi

  cat >"$ROOT/usr/local/bin/runnerlight" <<SH
#!/bin/sh
RUNNERLIGHT_CONFIG=\${RUNNERLIGHT_CONFIG:-$ETC/runnerlight.ini} exec python3 $BASE/current/main.py "\$@"
SH
  chmod 755 "$ROOT/usr/local/bin/runnerlight"

  cat >"$UNITS/runnerlight.service" <<UNIT
[Unit]
Description=Runnerlight dashboard and alerts
After=network-online.target
Wants=network-online.target

[Service]
User=runnerlight
Environment=RUNNERLIGHT_CONFIG=$ETC/runnerlight.ini PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/env python3 $BASE/current/main.py serve
Restart=always
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNIT

  runner=no
  if [ -f "$HERE/bin/gitlab-runner" ]; then
    if [ ! -f "$UNITS/runnerlight-runner.service" ] && [ -z "$ROOT" ] && command -v gitlab-runner >/dev/null; then
      say "This machine already has a gitlab-runner; it is left as it is."
    else
      runner=yes
      mkdir -p "$ROOT/etc/gitlab-runner"
      cat >"$UNITS/runnerlight-runner.service" <<UNIT
[Unit]
Description=GitLab Runner, installed by Runnerlight
After=network-online.target docker.service
Wants=network-online.target

[Service]
ExecStart=$BASE/current/bin/gitlab-runner run --config $ROOT/etc/gitlab-runner/config.toml --listen-address 127.0.0.1:9252
# SIGQUIT lets running jobs finish.
KillSignal=SIGQUIT
KillMode=mixed
TimeoutStopSec=7200
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
      [ -e "$ROOT/usr/local/bin/gitlab-runner" ] || ln -s "$BASE/current/bin/gitlab-runner" "$ROOT/usr/local/bin/gitlab-runner"
    fi
  fi
  if [ -d "$HERE/images" ]; then
    command -v docker >/dev/null || die "the bundle brings container images, but docker is not installed"
    for image in "$HERE"/images/*.tar; do say "Loading $(basename "$image")"; docker load -i "$image"; done
  fi

  [ "$new" = "$old" ] || { [ -z "$old" ] || point previous "$old"; point current "$new"; }
  service daemon-reload
  service enable runnerlight
  [ "$runner" = no ] || service enable runnerlight-runner

  if ! configured && [ -z "$ROOT" ] && [ -t 0 ] && [ -t 1 ]; then
    say "Runnerlight $new is in place."
    say ""
    "$ROOT/usr/local/bin/runnerlight" setup || say "You can go on any time with: sudo runnerlight setup"
    [ "$runner" = no ] || say "To add a runner here: sudo gitlab-runner register, then sudo systemctl start runnerlight-runner"
    return 0
  fi
  if ! configured; then
    say ""
    say "Runnerlight $new is in place. Now run: sudo runnerlight setup"
    say "Or by hand, four steps are left:"
    say "  1. Put a read_api access token in $ETC/gitlab-token"
    say "  2. Set url and groups or projects in $ETC/runnerlight.ini"
    say "  3. runnerlight set-password"
    say "  4. runnerlight check && systemctl start runnerlight"
    [ "$runner" = no ] || say "To add a runner: gitlab-runner register, then systemctl start runnerlight-runner"
    return 0
  fi

  service restart runnerlight
  if healthy "$new"; then
    if [ "$runner" = yes ] && { [ -z "$old" ] || [ "$swapped" = yes ] || { [ "$new" != "$old" ] && runner_changed "$old" "$new"; }; }; then restart_runner; fi
    say "Runnerlight $new is running."
  elif [ -n "$old" ] && [ "$new" != "$old" ]; then
    say "Version $new did not start. Going back to $old."
    point current "$old"
    if [ -n "$older" ] && [ "$older" != "$new" ]; then point previous "$older"; else rm -f "$BASE/previous"; fi
    service restart runnerlight
    healthy "$old" || die "version $old does not answer either; see: journalctl -u runnerlight"
    die "the update was undone; $old is running. Your runner was not touched."
  else
    die "it does not answer; see: journalctl -u runnerlight"
  fi
}

case ${1:-install} in
  install) install ;;
  rollback) rollback ;;
  *) die "use: install.sh [rollback]" ;;
esac
