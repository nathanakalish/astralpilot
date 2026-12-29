"""The connection to comma: comma connect, uploads, and what the screen asks comma about this device's account. CommaConnection switches all of it.

Off, neither athenad nor the uploader runs, and the screen doesn't ask. Whoever switches it on again gives comma what is recorded from then on. What was
recorded before stays on the device: whoever had it off didn't mean to send it.
"""
import contextlib
import os
import signal

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

KEY = "CommaConnection"
PROCESSES = ("manage_athenad", "uploader")
# as in comma's uploader and athenad: what has this is sent already
SENT, FILE_SENT, LOG_SENT = "user.upload", b"1", (2**31 - 1).to_bytes(4, "little")
STAYS = "user.astralpilot.stays"  # what comma can't ask for either
WAITING = ("AthenadUploadQueue", "AthenadRecentlyViewedRoutes")  # what comma has asked for before


def is_on(params: Params) -> bool:
  return bool(params.get(KEY, return_default=True))


def keep_what_is_here(params: Params) -> None:
  for root, mark in ((Paths.log_root(), FILE_SENT), (Paths.swaglog_root(), LOG_SENT)):
    for folder, _, files in os.walk(root):
      for name in files:
        with contextlib.suppress(OSError):  # the deleter may be faster
          os.setxattr(os.path.join(folder, name), SENT, mark)
          os.setxattr(os.path.join(folder, name), STAYS, b"1")
  for key in WAITING:
    params.remove(key)


def stays(path: str) -> bool:
  try:
    return os.getxattr(path, STAYS) == b"1"
  except OSError:
    return False


def switch(params: Params, on: bool) -> None:
  from openpilot.selfdrive.selfdrived.alertmanager import set_offroad_alert  # it loads a lot, and manager loads this file
  if on and not is_on(params):
    keep_what_is_here(params)
  params.put_bool(KEY, on, block=True)
  prime = params.get("PrimeType")
  set_offroad_alert("Offroad_Pairing", on and (prime is None or prime < 0))  # as PrimeState has it at the start
  if not on:
    set_offroad_alert("Offroad_UploadsIgnored", False)


def end(daemon, params: Params) -> None:
  """athenad goes on by itself when manager doesn't want it any more"""
  pid = params.get(daemon.param_name)
  if pid is None:
    return
  with contextlib.suppress(OSError):
    with open(f"/proc/{pid}/cmdline") as f:
      if daemon.module in f.read():
        cloudlog.info(f"ending {daemon.name}: the connection to comma is off")
        os.killpg(int(pid), signal.SIGTERM)  # with what it has started
  params.remove(daemon.param_name)
