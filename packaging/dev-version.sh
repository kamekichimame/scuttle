#!/bin/bash
# Print the Debian version for a development build of the current commit:
#
#   <last release>+dev<commit time, UTC>.g<short commit>    e.g. 0.2.0+dev20261212053000.g6f9ad3d
#
# "+dev" sorts after the last release and before the next one, so hosts can move
# from a release to a development build and on to the next release with normal
# upgrades. Without any release tag the base is 0.0.0. Needs the tags (fetch-depth 0).

set -euo pipefail

if tag="$(git describe --tags --abbrev=0 --match 'v[0-9]*' 2>/dev/null)"; then
  base="${tag#v}"
  tilde="~"
  base="${base//-/$tilde}"   # v1.0.0-rc1 -> 1.0.0~rc1, as release.yml does
else
  base="0.0.0"
fi
stamp="$(TZ=UTC git log -1 --format=%cd --date=format-local:%Y%m%d%H%M%S)"
echo "${base}+dev${stamp}.g$(git rev-parse --short=7 HEAD)"
