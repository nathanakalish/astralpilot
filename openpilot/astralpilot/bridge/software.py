"""openpilot's updater, as somebody can use it over the bridge: the same steps as on this device's own software page, and only while the car is off."""
import html
import re
import subprocess
import time

from openpilot.astralpilot import updates
from openpilot.astralpilot.bridge.settings import ONLY_OFF, Device
from openpilot.astralpilot.version import VERSION
from openpilot.common.params import Params
from openpilot.common.time_helpers import system_time_valid

UPDATER = "openpilot.system.updated.updated"
NOT_NOW = "This device is looking for an update already"
NO_UPDATER = "The updater isn't running on this device"
STARTS = 4.0  # s for the updater to say that it is at work. It may take longer after a failure, and then the page sees it a little later


def split_description(text: str | None) -> dict | None:
  """'0.1 / dev / 382620f / Dec 26', as updated.py writes it"""
  parts = [p.strip() for p in (text or "").split(" / ")]
  return {"version": parts[0], "branch": parts[1], "commit": parts[2]} if len(parts) == 4 else None


def notes(params: Params, key: str) -> list[str]:
  """updated.py makes HTML of the changelog. This is what it says"""
  raw = params.get(key) or b""
  lines = re.split(r"<li>|<p>|<h\d>|\n", raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw))
  texts = [html.unescape(re.sub(r"<[^>]+>", "", line)).strip().removeprefix("* ") for line in lines]
  return [t for t in texts if t and set(t) != {"="}][1:40]  # the first is the version's own headline


def describe(device: Device) -> dict:
  params = device.params
  current = split_description(params.get("UpdaterCurrentDescription")) or \
    {"version": VERSION, "branch": params.get("GitBranch") or "", "commit": (params.get("GitCommit") or "")[:7]}
  # when the car is started, the updater is stopped and leaves its last state behind
  doing = (params.get("UpdaterState") or "idle").removesuffix("...") if device.off else "idle"
  if doing != "idle":
    state = "busy"
  elif (params.get("UpdateFailedCount") or 0) > 0:  # also with an update that was ready: after a failure a restart wouldn't install it
    state = "failed"
  elif params.get_bool("UpdateAvailable"):
    state = "ready"
  else:
    state = "available" if params.get_bool("UpdaterFetchAvailable") else "idle"
  update = None
  if state == "ready" and (new := split_description(params.get("UpdaterNewDescription"))):
    update = {**new, "notes": notes(params, "UpdaterNewReleaseNotes")}
  return {
    **current,
    "target_branch": params.get("UpdaterTargetBranch"),
    "branches": [b for b in (params.get("UpdaterAvailableBranches") or "").split(",") if b],
    "state": state,
    "progress": doing.capitalize() if state == "busy" else None,
    "update": update,
    "before": updates.version_before(),  # the version it can go back to
    "undone": updates.undone(params),  # an update that was taken back
    "locked": None if device.off else ONLY_OFF,
  }


def signal_updater(signal: str) -> bool:
  """As the software page does. False if it doesn't run"""
  return subprocess.run(["pkill", f"-{signal}", "-f", UPDATER], check=False).returncode == 0


def wait_until_busy(device: Device) -> None:
  """So the answer already says what the updater does"""
  end = time.monotonic() + STARTS
  while describe(device)["state"] != "busy" and time.monotonic() < end:
    time.sleep(0.1)


def follow(device: Device, step: str, values: dict) -> str | None:
  """Returns why not, for the person who asked"""
  if not device.off:
    return ONLY_OFF
  now, params = describe(device), device.params
  if now["state"] == "busy":
    return NOT_NOW
  if step == "go_back":
    return None if now["before"] is not None else "There is no version to go back to"
  if step == "install":
    return None if now["state"] == "ready" else "There is nothing to install"
  if not system_time_valid():
    return "This device needs to be online first"
  if not signal_updater("0"):  # only asks whether it is there
    return NO_UPDATER
  if step == "choose_branch":
    if values.get("target_branch") not in now["branches"]:
      return "There is no such branch"
    params.put("UpdaterTargetBranch", values["target_branch"], block=True)
  elif step == "download" and now["state"] not in ("available", "failed"):
    return "There is nothing to download"
  signal_updater("SIGHUP" if step == "download" else "SIGUSR1")
  wait_until_busy(device)
  return None


def restart(device: Device) -> None:
  """Into the update. Asked again at the last moment: the car may have been started"""
  if device.off:
    device.params.put_bool("DoReboot", True, block=True)


def go_back(device: Device) -> None:
  if device.off:
    updates.go_back()
