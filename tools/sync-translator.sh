#!/usr/bin/env bash
# Copies the translator package (lotmtl) from a checkout of the Webnovel-translator repo into
# app/translator/lotmtl, where the translator service imports it. That repo is the package's home:
# change it there, then run this and commit both. Usage: tools/sync-translator.sh ../Webnovel-translator
set -euo pipefail
src="${1:?usage: tools/sync-translator.sh <path to a Webnovel-translator checkout>}"
dest="$(cd "$(dirname "$0")/.." && pwd)/app/translator/lotmtl"
[ -f "$src/lotmtl/runner.py" ] || { echo "no lotmtl package in $src" >&2; exit 1; }
rm -rf "$dest"
cp -r "$src/lotmtl" "$dest"
find "$dest" -name __pycache__ -prune -exec rm -rf {} +
echo "$(git -C "$src" rev-parse HEAD)" > "$dest/UPSTREAM"
echo "copied lotmtl at $(cut -c1-7 "$dest/UPSTREAM") into app/translator/lotmtl"
