"""The version from before an update, and going back to it: by itself when the new one doesn't get going (guard.sh), or because somebody asks for it."""
import os
import re
import subprocess
from pathlib import Path

from openpilot.common.params import Params

FOLDER = Path(os.getenv("UPDATES_DATA", "/data")) / "updates"
SYSTEM = Path("/VERSION")  # of AGNOS


def version_before(folder: Path = FOLDER, system: Path = SYSTEM) -> dict[str, str] | None:
  """The one that is kept, if there is one that can run"""
  try:
    parts = (folder / "before.txt").read_text().strip().split(" / ")
    needs = re.search(r'AGNOS_VERSION="([^"]+)"', (folder / "before" / "launch_env.sh").read_text())
  except OSError:
    return None
  if len(parts) != 3 or not (folder / "before" / "launch_openpilot.sh").exists():
    return None
  if needs is not None and system.exists() and needs[1] != system.read_text().strip() and _kept_system(folder) != needs[1]:
    return None  # it would need another AGNOS, which isn't on this device any more
  return {"version": parts[0], "branch": parts[1], "commit": parts[2][:7]}


def _kept_system(folder: Path) -> str | None:
  try:
    return (folder / "before.os").read_text().split()[0]
  except (OSError, IndexError):
    return None


def forget_system(folder: Path = FOLDER) -> None:
  """An AGNOS is about to be written over the one that isn't running"""
  (folder / "before.os").unlink(missing_ok=True)


def undone(params: Params) -> dict[str, str] | None:
  """What was taken back, and why: asked, start or restarts"""
  match params.get("UndoneUpdate"):
    case {"version": str(version), "commit": str(commit), "why": "asked" | "start" | "restarts" as why} if commit:
      return {"version": version, "commit": commit, "why": why}
  return None


def is_undone(params: Params, commit: str) -> bool:
  """Then it isn't downloaded again by itself: only a newer one, or if somebody asks for it"""
  taken_back = undone(params)
  return taken_back is not None and taken_back["commit"] == commit


def tell(params: Params) -> None:
  """To the driver, on the home screen"""
  from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert  # it knows all alerts, which the bridge's part doesn't need
  taken_back = undone(params)
  failed = taken_back is not None and taken_back["why"] != "asked" and taken_back["commit"] != params.get("GitCommit")
  set_offroad_alert("Offroad_UpdateUndone", failed, f"Astralpilot {taken_back['version']} ({taken_back['commit'][:7]})" if taken_back and failed else None)


def go_back(folder: Path = FOLDER) -> None:
  """Puts it back and restarts. Only available while the car is off"""
  nothing = subprocess.DEVNULL
  subprocess.Popen([folder / "guard.sh", "back", "asked"], start_new_session=True, stdin=nothing, stdout=nothing, stderr=nothing)
