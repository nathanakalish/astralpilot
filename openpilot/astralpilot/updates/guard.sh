#!/usr/bin/env bash
# Keeps the version from before an update, and goes back to it when the new one doesn't get going.
#
#   keep          the launch script, right after it has put an update in place
#   watch         the launch script, at every start. Watches a new version until it has shown that it runs
#   back <why>    puts the version before back and restarts. why: asked, start (it doesn't get going), restarts (it restarts again and again)
#
# /data/updates holds
#   before        the version from before, until the next update, and before.txt: its version / branch / commit
#   pending       only until the new version has shown that it runs: how often it was started
#   guard.sh      this file, as the version before has it: it must work when the new version doesn't
set -u

DATA=${UPDATES_DATA:-/data}
HERE=$DATA/updates
NOW=$DATA/openpilot
STAGING=$DATA/safe_staging

TICK=5          # s between two looks
RUNS=90         # s in a row that all of it must run, without one of them starting again
ERROR_TEXT=120  # s that openpilot shows an error over the whole screen. Somebody may want to read it
MANAGER=600     # s after openpilot's manager has started. Before that it may have to build, for many minutes
AT_ALL=2700     # s
STARTS=5        # Some restarts are normal: a new AGNOS takes one or two

describe() {
  local version branch commit
  version=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$1/openpilot/astralpilot/version.py" 2>/dev/null)
  branch=$(git -C "$1" rev-parse --abbrev-ref HEAD 2>/dev/null)
  commit=$(git -C "$1" rev-parse HEAD 2>/dev/null)
  echo "${version:-?} / ${branch:-?} / ${commit:-?}"
}

keep() {
  [ -d "$STAGING/old_openpilot" ] || exit 1
  mkdir -p "$HERE"
  rm -rf "$HERE/before" "$HERE/undone"
  mv "$STAGING/old_openpilot" "$HERE/before" || exit 1
  describe "$HERE/before" > "$HERE/before.txt"
  cp -p "$HERE/before/openpilot/astralpilot/updates/guard.sh" "$HERE/guard.sh.new" && mv "$HERE/guard.sh.new" "$HERE/guard.sh"
  echo 0 > "$HERE/pending"
  sync
}

running() { pgrep -f "$1" | head -n 1; }

watch() {
  exec 9> "$HERE/lock"
  flock -n 9 || exit 0  # one is enough
  if [ ! -f "$HERE/pending" ]; then
    rm -rf "$HERE/undone"
    exit 0
  fi
  local starts manager ui pandad last="" good=0 error=0 managed=0 all=0
  starts=$(($(cat "$HERE/pending") + 1))
  echo "$starts" > "$HERE/pending"
  sync
  [ "$starts" -gt "$STARTS" ] && back restarts

  while :; do
    sleep "${UPDATES_SLEEP:-$TICK}"
    all=$((all + TICK))
    manager=$(running '[.]/manager\.py')
    ui=$(running '[s]elfdrive\.ui\.ui')
    pandad=$(running '[s]elfdrive\.pandad\.pandad')
    if [ -n "$manager" ] && [ -n "$ui" ] && [ -n "$pandad" ] && [ "$manager $ui $pandad" = "$last" ]; then good=$((good + TICK)); else good=0; fi
    last="$manager $ui $pandad"
    [ -n "$manager" ] && managed=$((managed + TICK))
    if [ -n "$(running '[.]/text\.py')" ]; then error=$((error + TICK)); else error=0; fi

    if [ "$good" -ge "$RUNS" ]; then
      rm -f "$HERE/pending"
      # it was undone before, and now it runs
      grep -qs "$(git -C "$NOW" rev-parse HEAD)" "$DATA/params/d/UndoneUpdate" && rm -f "$DATA/params/d/UndoneUpdate"
      sync
      exit 0
    fi
    [ -n "$(running '[s]elfdrived\.selfdrived')" ] && continue  # the car is on, and may be driving
    if [ "$error" -ge "$ERROR_TEXT" ] || [ "$managed" -ge "$MANAGER" ] || [ "$all" -ge "$AT_ALL" ]; then back start; fi
  done
}

back() {
  local gone version commit
  if [ ! -x "$HERE/before/launch_openpilot.sh" ]; then
    echo "there is no version to go back to"
    rm -f "$HERE/pending"
    exit 1
  fi
  gone=$(describe "$NOW")
  rm -rf "$HERE/undone"
  mv "$NOW" "$HERE/undone" || exit 1
  if ! mv "$HERE/before" "$NOW"; then
    mv "$HERE/undone" "$NOW"
    exit 1
  fi
  rm -f "$HERE/pending" "$HERE/before.txt" "$STAGING/finalized/.overlay_consistent"  # nothing is to be put in place at the next start
  if [ "$1" = asked ]; then  # it was no bad one, so there is a way forward again
    mv "$HERE/undone" "$HERE/before" && echo "$gone" > "$HERE/before.txt"
  fi
  version=${gone%% / *}
  commit=${gone##* / }
  printf '{"version": "%s", "commit": "%s", "why": "%s"}' "$version" "$commit" "$1" > "$DATA/params/d/.UndoneUpdate.new"
  mv "$DATA/params/d/.UndoneUpdate.new" "$DATA/params/d/UndoneUpdate"
  sync
  if [ -n "${UPDATES_REBOOT:-}" ]; then "$UPDATES_REBOOT"; else sudo reboot; fi
  exit 0
}

case "${1:-}" in
  keep) keep;;
  watch) watch;;
  back) back "${2:-asked}";;
  *) echo "guard.sh keep | watch | back <why>"; exit 1;;
esac
