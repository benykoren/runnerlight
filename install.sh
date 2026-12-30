#!/bin/sh
# Installs or updates Runhold from this folder. Needs no internet.
#   ./install.sh            install, or update to this version (goes back by itself if the new one does not start)
#   ./install.sh rollback   return to the version before
set -eu
umask 022

ROOT=${RUNHOLD_ROOT:-}            # tests install into a folder
BASE=$ROOT/opt/runhold
ETC=$ROOT/etc/runhold
DATA=$ROOT/var/lib/runhold
UNITS=$ROOT/etc/systemd/system
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

say() { printf '%s\n' "$*"; }
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }

# The two places that touch the running system; tests replace them.
service() { if [ -n "${RUNHOLD_SERVICE:-}" ]; then "$RUNHOLD_SERVICE" "$@"; else systemctl "$@"; fi; }

version_of() { basename "$(readlink "$BASE/$1" 2>/dev/null || true)"; }

point() { # point current|previous VERSION, in one step
  ln -s "releases/$2" "$BASE/.$1.new.$$"
  mv -Tf "$BASE/.$1.new.$$" "$BASE/$1"
}

healthy() { # healthy VERSION: does the dashboard answer, and with this version?
  (cd "$BASE/current" && RUNHOLD_WANT=$1 RUNHOLD_CONFIG=$ETC/runhold.ini PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import json, os, ssl, sys, time, urllib.request
from runhold.config import Config, ConfigError
try:
    config = Config()
except ConfigError as error:
    sys.exit("Settings: %s" % error)
host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(config.listen_host, config.listen_host)
url = "%s://%s:%d/healthz" % ("https" if config.tls_cert else "http", "[%s]" % host if ":" in host else host, config.listen_port)
context = ssl.create_default_context(); context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
said = "no answer"
for _ in range(int(os.environ.get("RUNHOLD_TRIES", "20"))):
    try:
        said = json.load(opener.open(url, timeout=3))["version"]
        if said == os.environ["RUNHOLD_WANT"]:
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
  [ -f "$UNITS/runhold-runner.service" ] || return 0
  say "The runner restarts once its running jobs have finished."
  service restart --no-block runhold-runner
}

configured() { [ -s "$ETC/gitlab-token" ] && ! grep -q '^url = https://gitlab.example.internal$' "$ETC/runhold.ini"; }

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
  service restart runhold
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

  if [ -z "$ROOT" ] && ! id runhold >/dev/null 2>&1; then
    useradd --system --home-dir /var/lib/runhold --no-create-home --shell /usr/sbin/nologin runhold
  fi
  mkdir -p "$BASE/releases" "$ETC" "$DATA" "$UNITS" "$ROOT/usr/local/bin"

  if [ "$new" != "$old" ]; then
    rm -rf "$BASE/releases/.new"
    mkdir "$BASE/releases/.new"
    cp -R "$HERE/runhold" "$HERE/main.py" "$HERE/VERSION" "$HERE/LICENSE" "$HERE/install.sh" "$HERE/runhold.ini.example" "$BASE/releases/.new/"
    [ ! -d "$HERE/bin" ] || cp -R "$HERE/bin" "$BASE/releases/.new/"
    rm -rf "$BASE/releases/$new"
    mv "$BASE/releases/.new" "$BASE/releases/$new"
  fi

  if [ "$new" = "$old" ] && [ -f "$HERE/bin/gitlab-runner" ] && ! cmp -s "$HERE/bin/gitlab-runner" "$BASE/releases/$new/bin/gitlab-runner"; then
    # The same Runhold with another runner: swap that one file.
    mkdir -p "$BASE/releases/$new/bin"
    cp "$HERE/bin/gitlab-runner" "$BASE/releases/$new/bin/.new"
    mv -f "$BASE/releases/$new/bin/.new" "$BASE/releases/$new/bin/gitlab-runner"
    swapped=yes
  fi

  [ -f "$ETC/runhold.ini" ] || sed "s#= /etc/runhold/#= $ETC/#; s#= /var/lib/runhold#= $DATA#" "$HERE/runhold.ini.example" >"$ETC/runhold.ini"
  for f in gitlab-token password; do [ -f "$ETC/$f" ] || : >"$ETC/$f"; chmod 640 "$ETC/$f"; done
  chmod 640 "$ETC/runhold.ini"; chmod 750 "$DATA"
  if [ -z "$ROOT" ]; then
    chgrp runhold "$ETC/runhold.ini" "$ETC/gitlab-token" "$ETC/password"
    chown runhold:runhold "$DATA"
  fi

  cat >"$ROOT/usr/local/bin/runhold" <<SH
#!/bin/sh
RUNHOLD_CONFIG=\${RUNHOLD_CONFIG:-$ETC/runhold.ini} exec python3 $BASE/current/main.py "\$@"
SH
  chmod 755 "$ROOT/usr/local/bin/runhold"

  cat >"$UNITS/runhold.service" <<UNIT
[Unit]
Description=Runhold dashboard and alerts
After=network-online.target
Wants=network-online.target

[Service]
User=runhold
Environment=RUNHOLD_CONFIG=$ETC/runhold.ini PYTHONDONTWRITEBYTECODE=1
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
    if [ ! -f "$UNITS/runhold-runner.service" ] && [ -z "$ROOT" ] && command -v gitlab-runner >/dev/null; then
      say "This machine already has a gitlab-runner; it is left as it is."
    else
      runner=yes
      mkdir -p "$ROOT/etc/gitlab-runner"
      cat >"$UNITS/runhold-runner.service" <<UNIT
[Unit]
Description=GitLab Runner, installed by Runhold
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
  service enable runhold
  [ "$runner" = no ] || service enable runhold-runner

  if ! configured && [ -z "$ROOT" ] && [ -t 0 ] && [ -t 1 ]; then
    say "Runhold $new is in place."
    say ""
    "$ROOT/usr/local/bin/runhold" setup || say "You can go on any time with: sudo runhold setup"
    [ "$runner" = no ] || say "To add a runner here: sudo gitlab-runner register, then sudo systemctl start runhold-runner"
    return 0
  fi
  if ! configured; then
    say ""
    say "Runhold $new is in place. Now run: sudo runhold setup"
    say "Or by hand, four steps are left:"
    say "  1. Put a read_api access token in $ETC/gitlab-token"
    say "  2. Set url and groups or projects in $ETC/runhold.ini"
    say "  3. runhold set-password"
    say "  4. runhold check && systemctl start runhold"
    [ "$runner" = no ] || say "To add a runner: gitlab-runner register, then systemctl start runhold-runner"
    return 0
  fi

  service restart runhold
  if healthy "$new"; then
    if [ "$runner" = yes ] && { [ -z "$old" ] || [ "$swapped" = yes ] || { [ "$new" != "$old" ] && runner_changed "$old" "$new"; }; }; then restart_runner; fi
    say "Runhold $new is running."
  elif [ -n "$old" ] && [ "$new" != "$old" ]; then
    say "Version $new did not start. Going back to $old."
    point current "$old"
    if [ -n "$older" ] && [ "$older" != "$new" ]; then point previous "$older"; else rm -f "$BASE/previous"; fi
    service restart runhold
    healthy "$old" || die "version $old does not answer either; see: journalctl -u runhold"
    die "the update was undone; $old is running. Your runner was not touched."
  else
    die "it does not answer; see: journalctl -u runhold"
  fi
}

case ${1:-install} in
  install) install ;;
  rollback) rollback ;;
  *) die "use: install.sh [rollback]" ;;
esac
