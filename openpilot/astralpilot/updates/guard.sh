#!/usr/bin/env bash
# Keeps the version from before an update, and goes back to it when the new one doesn't get going.
#
#   check <new>   the launch script, before it puts an update in place: whether that could start at all
#   keep          right after it did
#   watch         the launch script, at every start. Watches a new version until it has shown that it runs
#   back <why>    puts the version before back and restarts. why: asked, start (it doesn't get going), restarts (it restarts again and again)
#
# /data/updates holds
#   before        the version from before, until the next update, and before.txt: its version / branch / commit
#   before.os     the AGNOS that ran with it, and the slot it is in, until something else is written there
#   pending       only until the new version has shown that it runs: how often it was started
#   guard.sh      this file, as the version before has it: it must work when the new version doesn't
set -u

DATA=${UPDATES_DATA:-/data}
HERE=$DATA/updates
NOW=$DATA/openpilot
STAGING=$DATA/safe_staging
SYSTEM=${UPDATES_SYSTEM:-/VERSION}

TICK=5          # s between two looks
RUNS=90         # s in a row that all of it must run, without one of them starting again
DARK=60         # s without openpilot's launch script and manager: it ended at once, and the screen stays black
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

needs() { env -u AGNOS_VERSION bash -c 'source "$1/launch_env.sh"; echo "${AGNOS_VERSION:-}"' _ "$1" 2>/dev/null; }

runs_on() { echo "$(cat "$SYSTEM" 2>/dev/null) $(abctl --boot_slot 2>/dev/null)"; }

check() {
  local file
  for file in launch_openpilot.sh launch_chffrplus.sh; do
    [ -x "$1/$file" ] && bash -n "$1/$file" 2>/dev/null && continue
    rm -f "$1/.overlay_consistent"
    exit 1
  done
  bash -n "$1/launch_env.sh" 2>/dev/null && exit 0
  rm -f "$1/.overlay_consistent"
  exit 1
}

note() {  # what `before` is
  [ -f "$HERE/before.os" ] || runs_on > "$HERE/before.os"
  [ -f "$HERE/before.txt" ] || { describe "$HERE/before" > "$HERE/before.new" && mv "$HERE/before.new" "$HERE/before.txt"; }
}

# The power may go at any line. The launch script comes here again while old_openpilot is there, and watch does the rest. `before` itself is only ever renamed
keep() {
  local old=$STAGING/old_openpilot
  [ -d "$old" ] || exit 1
  mkdir -p "$HERE"
  if [ -f "$HERE/pending" ] && [ -f "$HERE/before.txt" ] && [ -x "$HERE/before/launch_openpilot.sh" ]; then
    # the one that is left now never showed that it runs. The good one is the one before that
    echo 0 > "$HERE/pending"
    sync
    rm -rf "$old"
    return
  fi
  rm -f "$HERE/before.txt" "$HERE/before.os"
  rm -rf "$HERE/old"
  [ ! -d "$HERE/before" ] || mv "$HERE/before" "$HERE/old"
  cp -p "$old/openpilot/astralpilot/updates/guard.sh" "$HERE/guard.sh.new" && mv "$HERE/guard.sh.new" "$HERE/guard.sh"
  echo 0 > "$HERE/pending"
  mv "$old" "$HERE/before" || exit 1
  note
  sync
  rm -rf "$HERE/old" "$HERE/undone"
}

running() { pgrep -f "$1" | head -n 1; }

watch() {
  exec 9> "$HERE/lock"
  flock -n 9 || exit 0  # one is enough
  if [ ! -f "$HERE/pending" ]; then
    rm -rf "$HERE/undone" "$HERE/old"
    exit 0
  fi
  local starts manager ui pandad last="" good=0 error=0 dark=0 managed=0 all=0
  [ ! -d "$HERE/before" ] || note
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
    if [ -n "$manager" ] || [ -n "$(running '[l]aunch_chffrplus\.sh')" ]; then dark=0; else dark=$((dark + TICK)); fi
    if [ -n "$(running '[.]/text\.py')" ]; then error=$((error + TICK)); else error=0; fi

    if [ "$good" -ge "$RUNS" ]; then
      rm -f "$HERE/pending" "$DATA/params/d/UndoneUpdate"  # whatever was undone before is history now
      sync
      exit 0
    fi
    [ -n "$(running '[s]elfdrived\.selfdrived')" ] && continue  # the car is on, and may be driving
    if [ "$dark" -ge "$DARK" ] || [ "$error" -ge "$ERROR_TEXT" ] || [ "$managed" -ge "$MANAGER" ] || [ "$all" -ge "$AT_ALL" ]; then back start; fi
  done
}

back() {
  local gone now need system slot switch=""
  exec 8> "$HERE/back.lock"
  flock -n 8 || exit 0  # it is on its way already
  if [ ! -x "$HERE/before/launch_openpilot.sh" ] || [ ! -f "$HERE/before.txt" ]; then
    echo "there is no version to go back to"
    rm -f "$HERE/pending"
    exit 1
  fi
  now=$(runs_on)
  need=$(needs "$HERE/before")
  if [ -n "$need" ] && [ "$need" != "${now%% *}" ]; then
    # Without its own AGNOS it would wait for somebody to download that, on the screen, with nothing else running
    read -r system slot 2>/dev/null < "$HERE/before.os"
    if [ "${system:-}" = "$need" ] && [ -n "${slot:-}" ]; then
      switch=$([ "$slot" = _a ] && echo 0 || echo 1)
    elif [ "$1" = asked ]; then
      echo "its AGNOS isn't there any more"
      exit 1
    fi
  fi
  gone=$(describe "$NOW")
  rm -rf "$HERE/undone"
  mv "$NOW" "$HERE/undone" || exit 1
  if ! mv "$HERE/before" "$NOW"; then
    mv "$HERE/undone" "$NOW"
    exit 1
  fi
  rm -f "$HERE/pending" "$HERE/before.txt" "$HERE/before.os"
  if [ "$1" = asked ]; then  # it was no bad one, so there is a way forward again
    mv "$HERE/undone" "$HERE/before" && echo "$now" > "$HERE/before.os" && echo "$gone" > "$HERE/before.txt"
  fi
  printf '{"version": "%s", "commit": "%s", "why": "%s"}' "${gone%% / *}" "${gone##* / }" "$1" > "$DATA/params/d/.UndoneUpdate.new"
  mv "$DATA/params/d/.UndoneUpdate.new" "$DATA/params/d/UndoneUpdate"
  sync
  if [ -n "$switch" ]; then
    for _ in 1 2 3 4 5; do
      sudo abctl --set_active "$switch" 2>&1 | grep -q "lun as boot lun" && break
      sleep "${UPDATES_SLEEP:-1}"
    done
  fi
  rm -f "$STAGING/finalized/.overlay_consistent"  # nothing is to be put in place at the next start, also if the updater was about to finish something
  sync
  if [ -n "${UPDATES_REBOOT:-}" ]; then "$UPDATES_REBOOT"; else sudo reboot; fi
  sleep "${UPDATES_SLEEP:-60}"  # nobody else goes back before it restarts
  exit 0
}

case "${1:-}" in
  check) check "$2";;
  keep) keep;;
  watch) watch;;
  back) back "${2:-asked}";;
  *) echo "guard.sh check <new> | keep | watch | back <why>"; exit 1;;
esac
