"""Astralpilot's own processes, added to openpilot's in system/manager/process_config.py."""
import contextlib
import os
from collections.abc import Iterable

from opendbc.car.structs import car
from openpilot.astralpilot import connection
from openpilot.common.hardware import PC
from openpilot.common.params import Params
from openpilot.system.manager.process import DaemonProcess, ManagerProcess

CAMERAD_CORE = 6  # as in system/camerad/main.cc


def tailscale(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("TailscaleEnabled")


def bridge(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get("BridgeLink") is not None or params.get("BridgeCode") is not None


def maps(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get("SpeedLimitSign", return_default=True) != 0 or params.get_bool("StreetName") or bool(params.get("MapRegions")) or params.get_bool("MapList")


def look_around(started: bool, params: Params, CP: car.CarParams) -> bool:
  """The road cameras while the car is parked, because somebody looks at them over the bridge (bridge/look.py)"""
  return params.get_bool("LookAround") and params.get("BridgeLink") is not None


def only_connected(p: ManagerProcess) -> None:
  openpilots_own = p.should_run

  def should_run(started: bool, params: Params, CP: car.CarParams) -> bool:
    if connection.is_on(params):
      return openpilots_own(started, params, CP)
    if isinstance(p, DaemonProcess):
      connection.end(p, params)
    return False
  p.should_run = should_run


def add_reasons(procs: Iterable[ManagerProcess]) -> None:
  """For openpilot's own processes to run, or not to"""
  procs = list(procs)
  for p in procs:
    if p.name in connection.PROCESSES:
      only_connected(p)

  camerad = next(p for p in procs if p.name == "camerad")
  openpilots_own = camerad.should_run
  driving = False

  def should_run(started: bool, params: Params, CP: car.CarParams) -> bool:
    nonlocal driving
    if started and not driving and not PC and camerad.proc is not None and camerad.proc.is_alive() and camerad.proc.pid:
      # It ran before the car was started. Its core is asleep then, so it couldn't choose it, and it doesn't try again
      with contextlib.suppress(OSError):
        os.sched_setaffinity(camerad.proc.pid, {CAMERAD_CORE})
    driving = started
    return openpilots_own(started, params, CP) or look_around(started, params, CP)
  camerad.should_run = should_run


procs = [
  DaemonProcess("tailscale", "openpilot.astralpilot.tailscale.daemon", "TailscalePid", tailscale, enabled=not PC),
  DaemonProcess("bridge", "openpilot.astralpilot.bridge", "BridgePid", bridge, enabled=not PC),
  DaemonProcess("maps", "openpilot.astralpilot.maps", "SpeedLimitPid", maps, enabled=not PC),
]
