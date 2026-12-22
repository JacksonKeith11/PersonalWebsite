#!/usr/bin/env bash
# The fast checks, before a push (every push to main goes live).
#     tools/check-all.sh translator        the general checks and the named areas': seconds for most
#     tools/check-all.sh kingfall sketch-relay
#     tools/check-all.sh                   everything, about seven and a half minutes: for code the areas share
# An area is the part of a check's name before the colon, in lower case with dashes for spaces.
# The other games' browser smoke tests need a running server and aren't included: see each area's doc.
# Kingfall's, Sketch Relay's, Scramble's, Holdfast's, Overlords' and Punchline's start their own server, and are skipped where Playwright isn't installed.
set -u
cd "$(dirname "$0")/.."
fail=0
wanted=" $* "
ran=" "
run() {
  local name="$1"; shift
  local out area
  if [ "$wanted" != "  " ] && [ "$name" != "${name%%:*}" ]; then
    area=$(echo "${name%%:*}" | tr 'A-Z ' 'a-z-')
    case "$wanted" in *" $area "*) ran="$ran$area " ;; *) return ;; esac
  fi
  if out=$("$@" 2>&1); then
    echo "ok    $name"
  elif [ $? -eq 77 ]; then   # the check can't run on this machine (no headless browser)
    echo "skip  $name: $(echo "$out" | tail -1)"
  else
    echo "FAIL  $name"
    echo "$out" | tail -20 | sed 's/^/      /'
    fail=1
  fi
}
run "the app imports"                python3 -c "import app.main"
run "cache versions agree"           python3 tools/bump-version.py --check
run "browser JS parses"             tools/check-js.sh
run "Saltbound: every action, mods"  python3 tools/saltbound-check.py
run "Saltbound: 12 bot runs, saves"  python3 tools/saltbound-sim.py 12 normal --saves --fast
run "Board Brawl: bot games"         python3 tools/brawl-check.py
run "Frag Arena: server checks"      python3 tools/arena-check.py
run "Song Guesser: arrangements"     node tools/song-guesser-check.js
run "Kingfall: geometry parity"      node tools/kingfall-parity.mjs
run "Kingfall: bot fights"           python3 tools/kingfall-sim.py --fast
run "Kingfall: a run in a browser"   node tools/kingfall-smoke.js --serve
run "Sketch Relay: pretend games"    python3 tools/relay-check.py
run "Sketch Relay: in three browsers" node tools/relay-smoke.js --serve
run "Scramble: segments finishable"  node tools/scramble-check.mjs 1
run "Scramble: no lazy way through"  node tools/scramble-easy.mjs 3
run "Scramble: nor at the start"     node tools/scramble-easy.mjs 3 --first
run "Scramble: bot races"            python3 tools/scramble-check.py
run "Scramble: in two browsers"      node tools/scramble-smoke.js --serve
run "Holdfast: the room's rules"     python3 tools/holdfast-check.py
run "Holdfast: a game on each map"   python3 tools/holdfast-sim.py --fast
run "Holdfast: in two browsers"      node tools/holdfast-smoke.js --serve
run "Overlords: rules, fights, bots" python3 tools/overlords-check.py
run "Punchline: pretend games"     python3 tools/punchline-check.py
run "Punchline: TV and three phones" node tools/punchline-smoke.js --serve
run "Game relay: rooms and routing"  python3 tools/gamerelay-check.py
run "Books: import bookmarklet"        node tools/books-bookmarklet-check.js --serve
run "Translator: pipeline, library"  python3 tools/translator-check.py
run "Overlords: in two browsers"     node tools/overlords-smoke.js --serve
run "Overlords: on a phone"         node tools/overlords-phone.js --serve
for area in "$@"; do
  case "$ran" in *" $area "*) ;; *) echo "FAIL  no checks for an area called '$area'"; fail=1 ;; esac
done
exit $fail
