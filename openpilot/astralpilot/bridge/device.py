"""What somebody can do with the device itself over the bridge, as in its own device settings. Only available while the car is off."""
import time

from openpilot.astralpilot import updates
from openpilot.astralpilot.bridge.settings import ONLY_OFF, Device
from openpilot.cereal import messaging

LEARNED = ("CalibrationParams", "LiveTorqueParameters", "LiveParametersV2", "LiveDelay")  # as comma's own "reset calibration"
STEPS = ("restart", "power_off", "reset_calibration", "go_back")


def ignition() -> bool:
  """openpilot can be off while the car is on, for example when the device is too hot. No, if nobody says so: it may not be in a car"""
  sm = messaging.SubMaster(["pandaStates"])
  end = time.monotonic() + 0.5
  while not sm.seen["pandaStates"] and time.monotonic() < end:
    sm.update(100)
  return any(p.ignitionLine or p.ignitionCan for p in sm["pandaStates"])


def allow(device: Device, step: str) -> str | None:
  """Returns why not"""
  if not device.off or ignition():
    return ONLY_OFF
  if step == "go_back" and updates.version_before() is None:
    return "There's no previous version to go back to"
  return None


def do(device: Device, step: str) -> None:
  """After whoever asked has the answer. Asked again at the last moment: the car may have been started"""
  if allow(device, step) is not None:
    return
  match step:
    case "restart":
      device.params.put_bool("DoReboot", True, block=True)
    case "power_off":
      device.params.put_bool("DoShutdown", True, block=True)
    case "reset_calibration":
      for key in LEARNED:
        device.params.remove(key)
    case "go_back":
      updates.go_back()
