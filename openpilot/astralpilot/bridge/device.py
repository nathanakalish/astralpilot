"""What somebody can do with the device itself over the bridge, as in its own device settings. Only while the car is off."""
from openpilot.astralpilot import updates
from openpilot.astralpilot.bridge.settings import ONLY_OFF, Device

LEARNED = ("CalibrationParams", "LiveTorqueParameters", "LiveParametersV2", "LiveDelay")  # as comma's own "reset calibration"
STEPS = ("restart", "power_off", "reset_calibration", "go_back")


def allow(device: Device, step: str) -> str | None:
  """Returns why not"""
  if not device.off:
    return ONLY_OFF
  if step == "go_back" and updates.version_before() is None:
    return "There is no version to go back to"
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
