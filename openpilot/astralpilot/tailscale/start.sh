#!/usr/bin/env bash
# Starts Tailscale if it is switched on and installed. launch_chffrplus.sh runs this before openpilot is built, so a device that can't start openpilot can still
# be reached. It is not a part of openpilot's service: restarting openpilot leaves it alone.

DIR="${TAILSCALE_DIR:-/data/tailscale}"
[ "$(cat "${PARAMS_ROOT:-/data/params}/d/TailscaleEnabled" 2> /dev/null)" = "1" ] || exit 0
[ -x "$DIR/tailscaled" ] || exit 0
pgrep -x tailscaled > /dev/null && exit 0

COMMAND=("$DIR/tailscaled" "--state=$DIR/tailscaled.state" "--statedir=$DIR" "--socket=$DIR/tailscaled.sock" "--no-logs-no-support")
if [ -d /run/systemd/system ]; then
  # ExecCondition: a second tailscaled would take the addresses of the first away. No output: the journal goes into the driving logs, and Tailscale prints the sign-in
  # link, the account and the device's addresses.
  exec sudo systemd-run --quiet --collect --unit=astralpilot-tailscale --property=Restart=always --property=RestartSec=5 \
    --property='ExecCondition=/bin/sh -c "! pgrep -x tailscaled"' --property=StandardOutput=null --property=StandardError=null \
    --property=Nice=5 --property=OOMScoreAdjust=500 "${COMMAND[@]}"
else
  sudo setsid nohup nice -n 5 "${COMMAND[@]}" > /dev/null 2>&1 < /dev/null &
fi
