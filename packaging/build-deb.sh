#!/bin/bash
# Build the scuttle Debian package with dpkg-deb.
#
# Usage: packaging/build-deb.sh VERSION [OUTDIR]
#   VERSION  Debian version, e.g. 1.2.0 (a release tag without its leading "v")
#   OUTDIR   where to write scuttle_<VERSION>_all.deb (default: dist)
#
# Runs on Debian or Ubuntu (needs dpkg-deb).

set -euo pipefail

version="${1:?usage: build-deb.sh VERSION [OUTDIR]}"
out="${2:-dist}"
[[ "$version" =~ ^[0-9][A-Za-z0-9.+~-]*$ ]] || { echo "invalid Debian version: $version" >&2; exit 2; }
command -v dpkg-deb >/dev/null || { echo "dpkg-deb not found (build on Debian or Ubuntu)" >&2; exit 1; }

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
root="$stage/scuttle_${version}_all"

install -d -m 0755 \
  "$root/DEBIAN" \
  "$root/usr/bin" \
  "$root/usr/lib/scuttle/scuttle" \
  "$root/usr/lib/systemd/system" \
  "$root/usr/share/doc/scuttle/examples" \
  "$root/etc/scuttle/hooks"

install -m 0644 "$repo"/src/scuttle/*.py "$root/usr/lib/scuttle/scuttle/"
sed "s/^__version__ = .*/__version__ = \"$version\"/" "$repo/src/scuttle/__init__.py" \
  > "$root/usr/lib/scuttle/scuttle/__init__.py"
install -m 0755 "$repo/packaging/scuttle" "$root/usr/bin/scuttle"
install -m 0644 "$repo/packaging/scuttle-agent.service" "$root/usr/lib/systemd/system/"
install -m 0644 "$repo/README.md" "$repo/DESIGN.md" "$repo/packaging/debian/copyright" "$root/usr/share/doc/scuttle/"
install -m 0644 "$repo/examples/config.toml" "$root/usr/share/doc/scuttle/examples/"

install -m 0755 "$repo"/packaging/debian/{postinst,prerm,postrm} "$root/DEBIAN/"
installed_size="$(du -sk --exclude=DEBIAN "$root" | cut -f1)"
sed -e "s/@VERSION@/$version/" -e "s/@INSTALLED_SIZE@/$installed_size/" \
  "$repo/packaging/debian/control" > "$root/DEBIAN/control"

mkdir -p "$out"
dpkg-deb --root-owner-group --build "$root" "$out/scuttle_${version}_all.deb" >/dev/null
echo "$out/scuttle_${version}_all.deb"
