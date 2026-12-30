#!/bin/sh
# Installs the real bundle on this machine, with its real systemd. For a throwaway machine, as root.
set -eux
cd "$(dirname "$0")/../.."
tools/make-bundle.sh
version=$(cat VERSION); work=$(mktemp -d)
tar -xzf "dist/runhold-$version-linux-amd64.tar.gz" -C "$work"
cd "$work/runhold-$version-linux-amd64"
./install.sh </dev/null
echo not-a-real-token >/etc/runhold/gitlab-token
sed -i 's|^url = .*|url = http://gitlab.invalid|; s|^groups =.*|groups = team|' /etc/runhold/runhold.ini
echo 'a long password' | runhold set-password
systemctl restart runhold
for _ in $(seq 30); do curl -fsS http://127.0.0.1:8080/healthz && break; sleep 1; done
curl -fsS http://127.0.0.1:8080/healthz | grep "$version"
systemctl is-active runhold
systemd-analyze security runhold --no-pager | tail -1
[ "$(ps -o user= -C python3 | grep -c '^runhold')" -ge 1 ]   # not root
echo "systemd works."
