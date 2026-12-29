"""Astralpilot's own processes, added to openpilot's in system/manager/process_config.py."""
from collections.abc import Iterable

from opendbc.car.structs import car
from openpilot.common.hardware import PC
from openpilot.common.params import Params
from openpilot.system.manager.process import DaemonProcess, ManagerProcess


def tailscale(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("TailscaleEnabled")


def bridge(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get("BridgeLink") is not None or params.get("BridgeCode") is not None


def maps(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get("SpeedLimitSign", return_default=True) != 0 or params.get_bool("StreetName") or bool(params.get("MapRegions")) or params.get_bool("MapList")


def look_around(started: bool, params: Params, CP: car.CarParams) -> bool:
  """The road cameras while the car is parked, because somebody looks at them over the bridge (bridge/look.py)"""
  return params.get_bool("LookAround")


def add_reasons(procs: Iterable[ManagerProcess]) -> None:
  """For openpilot's own processes to run"""
  camerad = next(p for p in procs if p.name == "camerad")
  openpilots_own = camerad.should_run
  camerad.should_run = lambda *args: openpilots_own(*args) or look_around(*args)


procs = [
  DaemonProcess("tailscale", "openpilot.astralpilot.tailscale.daemon", "TailscalePid", tailscale, enabled=not PC),
  DaemonProcess("bridge", "openpilot.astralpilot.bridge", "BridgePid", bridge, enabled=not PC),
  DaemonProcess("maps", "openpilot.astralpilot.maps", "SpeedLimitPid", maps, enabled=not PC),
]
