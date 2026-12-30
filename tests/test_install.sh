#!/bin/sh
# Installs, updates, breaks and rolls back real bundles in a folder, with the real dashboard process.
set -eu
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd); T=$(mktemp -d); export T
stop() { [ ! -f "$T/pid" ] || kill "$(cat "$T/pid")" 2>/dev/null || true; rm -rf "$T"; }
trap stop EXIT
ok() { printf 'ok   %s\n' "$1"; }
bad() { printf 'FAIL %s\n' "$1"; exit 1; }
want() { name=$1; shift; if "$@"; then ok "$name"; else bad "$name"; fi; }

cat >"$T/service" <<'SH'
#!/bin/sh
echo "$*" >>"$T/calls"
case "$*" in
  "restart runnerlight")
    [ ! -f "$T/pid" ] || { kill "$(cat "$T/pid")" 2>/dev/null; sleep 1; }
    PYTHONDONTWRITEBYTECODE=1 "$T/root/usr/local/bin/runnerlight" serve >>"$T/log" 2>&1 & echo $! >"$T/pid" ;;
esac
SH
chmod +x "$T/service"
export RUNNERLIGHT_ROOT=$T/root RUNNERLIGHT_SERVICE=$T/service RUNNERLIGHT_TRIES=8
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')

bundle() { # bundle VERSION [break]: a bundle with a stand-in runner
  # RUNNERLIGHT_OLD: a folder with the real older version, to test the way from it.
  if [ "$1" = 0.1.0 ] && [ -n "${RUNNERLIGHT_OLD:-}" ]; then cp -R "$RUNNERLIGHT_OLD" "$T/src-$1"; else cp -R "$HERE" "$T/src-$1"; fi; echo "$1" >"$T/src-$1/VERSION"; rm -rf "$T/src-$1/dist"
  [ "${2:-}" != break ] || echo 'raise SystemExit("broken on purpose")' >"$T/src-$1/runnerlight/web.py"
  (cd "$T/src-$1" && tools/make-bundle.sh >/dev/null)
  tar -C "$T" -xzf "$T/src-$1/dist/runnerlight-$1-linux-amd64.tar.gz"
  dir=$T/runnerlight-$1-linux-amd64
  mkdir "$dir/bin"; printf '#!/bin/sh\necho runner of %s\n' "$1" >"$dir/bin/gitlab-runner"; chmod +x "$dir/bin/gitlab-runner"
  (cd "$dir" && find . -type f ! -name SHA256SUMS -exec sha256sum {} + >SHA256SUMS)
}
says() { python3 -c 'import json,sys,urllib.request as u; print(json.load(u.build_opener(u.ProxyHandler({})).open("http://127.0.0.1:%s/healthz" % sys.argv[1]))["version"])' "$port"; }
current() { basename "$(readlink "$T/root/opt/runnerlight/current")"; }

bundle 0.1.0; bundle 0.2.0; bundle 0.9.0 break
want "no leftovers in the bundle" [ -z "$(find "$T/runnerlight-0.1.0-linux-amd64" -name __pycache__)" ]

echo x >>"$T/runnerlight-0.2.0-linux-amd64/runnerlight/store.py"
! "$T/runnerlight-0.2.0-linux-amd64/install.sh" >/dev/null 2>&1 && [ ! -e "$T/root" ] && ok "a changed file stops the install" || bad "changed file"
rm -rf "$T/src-0.2.0" "$T/runnerlight-0.2.0-linux-amd64"; bundle 0.2.0

"$T/runnerlight-0.1.0-linux-amd64/install.sh" >"$T/out"
want "first install says what is left" grep -qi "four steps are left" "$T/out"
sed -i "s#^url = .*#url = http://127.0.0.1:9#; s#^groups =.*#groups = platform#; s#^listen = .*#listen = 127.0.0.1:$port#" "$T/root/etc/runnerlight/runnerlight.ini"
echo token >"$T/root/etc/runnerlight/gitlab-token"
echo "a long password" | "$T/root/usr/local/bin/runnerlight" set-password >/dev/null; want "password set" [ -s "$T/root/etc/runnerlight/password" ]

"$T/runnerlight-0.1.0-linux-amd64/install.sh" >/dev/null; want "0.1.0 answers" [ "$(says)" = 0.1.0 ]
: >"$T/calls"
"$T/runnerlight-0.2.0-linux-amd64/install.sh" >/dev/null; want "updated to 0.2.0" [ "$(says)" = 0.2.0 ]
grep -q "restart --no-block runnerlight-runner" "$T/calls" || bad "a new runner restarts after its jobs"; ok "a new runner restarts after its jobs"
grep -q "a long password" -r "$T/root/etc" && bad "password in the clear" || ok "password is not kept in the clear"
grep -q "groups = platform" "$T/root/etc/runnerlight/runnerlight.ini" || bad "settings kept"; ok "settings kept"

: >"$T/calls"
if "$T/runnerlight-0.9.0-linux-amd64/install.sh" >"$T/out" 2>&1; then bad "a broken update must fail"; fi
want "a broken update goes back by itself" [ "$(says) $(current)" = "0.2.0 0.2.0" ]
grep -q runnerlight-runner "$T/calls" && grep -q "restart.*runnerlight-runner" "$T/calls" && bad "the runner was restarted" || ok "the runner was not touched"

"$T/root/opt/runnerlight/current/install.sh" rollback >/dev/null; want "rollback to 0.1.0" [ "$(says)" = 0.1.0 ]
"$T/root/opt/runnerlight/current/install.sh" rollback >/dev/null; want "and forward again" [ "$(says)" = 0.2.0 ]
echo "all passed"
