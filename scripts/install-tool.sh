#!/usr/bin/env bash
# Installs udl from this checkout as a uv tool, on exactly the packages in uv.lock, each one
# checked against the hash uv.lock has for it.
#
#   scripts/install-tool.sh [extras] [more options for `uv tool install`]
#
#   scripts/install-tool.sh                                          (the browser extra)
#   scripts/install-tool.sh browser,postgres
#   scripts/install-tool.sh browser --with ../udl-example
#
# `uv tool install` takes its versions from a constraints file but doesn't check the hashes in it.
# So the packages are first downloaded and checked into a throwaway environment, and the install
# then takes them from uv's cache, offline. A plugin that needs packages udl doesn't lock can be
# added with `--no-offline`: those come unchecked. A step that fails stops the install, and the
# udl that was installed stays as it was.
set -euo pipefail

cd "$(dirname "$0")/.."

extras=browser
if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
	extras=$1
	shift
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

uv export --locked --all-extras --no-dev --no-emit-project -o "$tmp/constraints.txt" >/dev/null
uv venv --quiet --python 3.14 "$tmp/checked"
uv pip install --quiet --python "$tmp/checked" --require-hashes -r "$tmp/constraints.txt"
uv tool install --offline --reinstall --python 3.14 --editable ".[$extras]" \
	--constraints "$tmp/constraints.txt" "$@"
