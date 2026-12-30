#!/bin/sh
# Run on a machine WITH internet. Makes one file to carry into the closed network.
#   tools/make-bundle.sh                                   Runnerlight only (you already have runners)
#   tools/make-bundle.sh --runner v19.7.0                  with GitLab's official runner of that version
#   tools/make-bundle.sh --runner v19.7.0 --image alpine:3.22   and container images for your jobs (needs docker)
set -eu
cd "$(dirname "$0")/.."
version=$(cat VERSION); arch=amd64; runner=; images=; from=https://gitlab-runner-downloads.s3.amazonaws.com
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || die "$1 needs a value"
  case $1 in
    --runner) runner=$2 ;;
    --arch) arch=$2 ;;
    --image) images="$images $2" ;;
    *) die "unknown option $1" ;;
  esac
  shift 2
done
case $arch in amd64) helper=x86_64;; arm64) helper=arm64;; *) die "--arch is amd64 or arm64";; esac

name=runnerlight-$version-linux-$arch; work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
out=$work/$name; mkdir "$out"
cp -R runnerlight main.py VERSION LICENSE install.sh runnerlight.ini.example README.md kubernetes "$out/"
find "$out" -name __pycache__ -type d -prune -exec rm -rf {} +

if [ -n "$runner" ]; then
  case $runner in v[0-9]*.[0-9]*.[0-9]*) ;; *) die "--runner looks like v19.7.0";; esac
  mkdir "$out/bin"
  curl -fL --retry 3 -o "$out/bin/gitlab-runner" "$from/$runner/binaries/gitlab-runner-linux-$arch"
  curl -fsSL --retry 3 -o "$work/sums" "$from/$runner/release.sha256"
  want=$(awk -v f="binaries/gitlab-runner-linux-$arch" '{n=$2; sub(/^\*/,"",n); if (n==f) print $1}' "$work/sums")
  have=$(sha256sum "$out/bin/gitlab-runner" | cut -d' ' -f1)
  [ -n "$want" ] && [ "$want" = "$have" ] || die "the runner does not match GitLab's published checksum"
  chmod 755 "$out/bin/gitlab-runner"
  images="registry.gitlab.com/gitlab-org/gitlab-runner/gitlab-runner-helper:$helper-$runner $images"
fi
if [ -n "$(printf %s "$images" | tr -d ' ')" ]; then
  if command -v docker >/dev/null; then
    mkdir "$out/images"
    for image in $images; do
      docker pull --platform "linux/$arch" "$image"
      docker save -o "$out/images/$(printf %s "$image" | tr '/:@' '___').tar" "$image"
    done
  elif [ -n "$runner" ]; then
    printf 'Note: docker is not here, so no images are in the bundle. Jobs in containers will need the helper image.\n' >&2
  else die "--image needs docker"; fi
fi
(cd "$out" && find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum >SHA256SUMS)
mkdir -p dist
tar -C "$work" --owner=0 --group=0 -czf "dist/$name.tar.gz" "$name"
(cd dist && sha256sum "$name.tar.gz" >"$name.tar.gz.sha256")
printf 'dist/%s.tar.gz\n' "$name"
