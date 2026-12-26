"""Astralpilot's own processes, added to openpilot's in system/manager/process_config.py."""
from opendbc.car.structs import car
from openpilot.common.hardware import PC
from openpilot.common.params import Params
from openpilot.system.manager.process import DaemonProcess


def tailscale(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("TailscaleEnabled")


procs = [
  DaemonProcess("tailscale", "openpilot.astralpilot.tailscale.daemon", "TailscalePid", tailscale, enabled=not PC),
]
