"""Quiet mode: no chimes for what the driver has just done: switching on, braking, a tap on the wheel. It is on the screen as well. Everything that warns, or
says that something didn't work, stays as it is: this goes by what is said, not by the sound, because some warnings use the same ones.

The car can also end cruise by itself, and that has to be heard. It says no more than that cruise is off, and says so a moment before the driver's brake shows.
So that chime waits: with a foot on the brake it was the driver, without one it comes. A cancel button that openpilot hears of is the driver, too, and there is
nothing to wait for. One it doesn't hear of looks the same as the car doing it, so that is heard.
When its main switch goes off, that is always heard: the steering ends with it, which the brake doesn't do.
"""
import time
from collections.abc import Callable

from openpilot.cereal import log
from openpilot.common.params import Params

AudibleAlert = log.SelfdriveState.AudibleAlert
CHIMES = (AudibleAlert.engage, AudibleAlert.disengage)
ALARMS = (AudibleAlert.warningSoft, AudibleAlert.warningImmediateSystem, AudibleAlert.warningImmediateUser)
# openpilot's own events, by kind, and ours
SWITCHED_ON, SWITCHED_OFF = "enable", "userDisable"
BY_THE_DRIVER = ("buttonCancel", "pedalPressed", "parkBrake", "steerDisengage")
STEERING = ("astralpilotSteeringStarts", "astralpilotSteeringEnds")
PERHAPS = ("pcmDisable", "wrongCruiseMode")
WAIT = 0.4  # s for the brake: 0.05 to 0.2 in drives
LONG_ENOUGH = 0.2  # s, as openpilot's own chimes


def by_the_driver(alert_type: str) -> bool:
  event, _, kind = alert_type.partition("/")
  return alert_type in STEERING or kind == SWITCHED_ON or (kind == SWITCHED_OFF and event in BY_THE_DRIVER)


def perhaps_by_the_car(alert_type: str) -> bool:
  event, _, kind = alert_type.partition("/")
  return kind == SWITCHED_OFF and event in PERHAPS


class Quiet:
  def __init__(self, params: Params, clock: Callable[[], float] = time.monotonic):
    self.params, self.clock = params, clock
    self.before = ""  # the alert
    self.ended: float | None = None  # when the car ended it

  def sound(self, sm) -> int:
    """The one to play now"""
    state = sm['selfdriveState']
    wanted, alert, before = state.alertSound.raw, state.alertType, self.before
    self.before = alert
    if wanted not in CHIMES:
      if wanted != AudibleAlert.none:
        if self.ended is not None:  # after a prompt it is still worth hearing, after an alarm nobody needs it
          self.ended = None if wanted in ALARMS or sm['carState'].brakePressed else self.clock()
        return wanted
    elif not self.params.get_bool("QuietMode"):
      self.ended = None
      return wanted
    elif by_the_driver(alert):
      self.ended = None
    elif perhaps_by_the_car(alert):
      if alert != before:
        self.ended = self.clock()
    else:
      return wanted

    if self.ended is not None:
      since, CS = self.clock() - self.ended, sm['carState']
      if since > WAIT + LONG_ENOUGH:
        self.ended = None
      elif since >= WAIT or not CS.cruiseState.available:
        return AudibleAlert.disengage
      elif CS.brakePressed:
        self.ended = None
    return AudibleAlert.none
