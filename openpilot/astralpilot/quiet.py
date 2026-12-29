"""Quiet mode: no chimes when openpilot starts and stops driving. It is on the screen, and whoever drives has just done it themselves. Everything that warns, or
says that something didn't work, stays as it is: this goes by what is said, not by the sound, because some warnings use the same ones."""
from openpilot.cereal import log
from openpilot.common.params import Params

AudibleAlert = log.SelfdriveState.AudibleAlert
CHIMES = (AudibleAlert.engage, AudibleAlert.disengage)
EVERYDAY = ("enable", "userDisable")  # the kinds of openpilot's own, after the event's name
STEERING = ("astralpilotSteeringStarts", "astralpilotSteeringEnds")


def is_everyday(alert_type: str) -> bool:
  return alert_type in STEERING or alert_type.partition("/")[2] in EVERYDAY


def sound(selfdrive_state, params: Params) -> int:
  """The one to play for this state"""
  wanted = selfdrive_state.alertSound.raw
  if wanted in CHIMES and is_everyday(selfdrive_state.alertType) and params.get_bool("QuietMode"):
    return AudibleAlert.none
  return wanted
