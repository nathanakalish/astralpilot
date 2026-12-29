"""The steering on the screen: whether the wheel is lit, a tap on it, and its settings. For the cars openpilot/astralpilot/driving is made for.

Cruise and steering can be on without each other there. The wheel on the left is lit while openpilot steers, and the distance above it while it has gas and
brakes. While only one of the two is on, the lane lines are white, as comma has them while the driver presses the gas, and while openpilot only steers so is
the path (onroad.py): its colors say what openpilot does with the gas and brakes.
"""
import raylib_nb as rl

from openpilot.astralpilot.driving import is_ours
from openpilot.cereal import messaging
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.mici.onroad import SIDE_PANEL_WIDTH
from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import MousePos, gui_app

FADE = 0.1  # s, as the rest of the onroad screen
# where a tap counts: larger than the wheel, in the corner it sits in
TAP_WIDTH, TAP_HEIGHT = SIDE_PANEL_WIDTH + 24, 100
TAP_MOVES = 12  # px a finger may move in a tap: from there on the page follows it


class SteeringFade:
  """How much of the wheel is lit, and how much of it is off. For another car, and before the first word from selfdrived, what comma's status says"""
  def __init__(self):
    self._lit = FirstOrderFilter(0.0, FADE, 1 / gui_app.target_fps, initialized=False)
    self._off = FirstOrderFilter(1.0, FADE, 1 / gui_app.target_fps, initialized=False)

  def update(self, engaged: float, disengaged: float) -> tuple[float, float]:
    if not ui_state.steering_apart:
      self._lit.initialized = self._off.initialized = False
      return engaged, disengaged
    own = ui_state.sm['astralpilotState']
    return self._lit.update(float(own.steering)), self._off.update(float(not own.steeringWanted))


class SpeedFade:
  """The same for the gas and brakes"""
  def __init__(self):
    self._off = FirstOrderFilter(1.0, FADE, 1 / gui_app.target_fps, initialized=False)

  def update(self, disengaged: float) -> float:
    if not ui_state.steering_apart:
      self._off.initialized = False
      return disengaged
    return self._off.update(float(not ui_state.sm['selfdriveState'].enabled))


class SteeringTap:
  """A tap on the wheel switches the steering, with cruise on as well as off"""
  _pm: messaging.PubMaster | None = None  # one for the whole process

  def __init__(self):
    # not with the first tap: whoever listens would miss what is sent right after the socket was opened
    if SteeringTap._pm is None:
      SteeringTap._pm = messaging.PubMaster(['astralpilotCommand'])

    self._pressed: MousePos | None = None

  def press(self, pos: MousePos, rect: rl.Rectangle) -> None:
    """Remembers where the finger came down, if that is on the wheel"""
    inside = pos.x <= rect.x + TAP_WIDTH and pos.y >= rect.y + rect.height - TAP_HEIGHT
    self._pressed = pos if inside else None

  def release(self, pos: MousePos) -> bool:
    """True if this was a tap on the wheel, and nobody else's"""
    pressed, self._pressed = self._pressed, None
    if pressed is None or max(abs(pos.x - pressed.x), abs(pos.y - pressed.y)) > TAP_MOVES:
      return False
    if not ui_state.steering_apart or not ui_state.sm['astralpilotState'].steeringSeparate:
      return False
    msg = messaging.new_message('astralpilotCommand', valid=True)
    msg.astralpilotCommand.toggleSteering = True
    if self._pm is not None:
      self._pm.send('astralpilotCommand', msg)
    return True


def fits_this_car() -> bool:
  return ui_state.CP is not None and is_ours(ui_state.CP)


def driving_settings() -> dict[str, BigParamControl]:
  """by param, for the driving page"""
  apart = BigParamControl("steering without cruise", "SteeringWithoutCruise",
                          description="Keep steering after you brake. Turn it on or off with the main cruise switch.\n" +
                                      "Tap the wheel on the comma to turn only the steering on or off, even with cruise on.")
  blinker = BigParamControl("pause steering with the blinker", "BlinkerPausesSteering",
                            description="Stop steering while a turn signal is on below 25 mph (40 km/h).")
  centering = BigParamControl("lane centering", "LaneCentering",
                              description="Stay centered in the lane and away from the lines.\nWhen off, the driving model picks its own position in the lane.")
  speedometer = BigParamControl("match the speedometer", "MatchSpeedometer",
                                description="Match the set speed to your car's speedometer, which may read slightly lower than Astralpilot does.\n" +
                                            "The speed shown on the comma matches it too.")
  speedometer.set_visible(lambda: fits_this_car() and ui_state.has_longitudinal_control)
  # the panda and card learn it at the start. A restart of them in the middle of a drive would leave the car with a cruise fault until the next one
  apart.set_enabled(ui_state.is_offroad)
  for control in (centering, apart, blinker):
    control.set_visible(fits_this_car)
  quiet = BigParamControl("quiet mode", "QuietMode", description="No chimes when Astralpilot engages or disengages.\nWarnings stay at full volume.")
  return {"LaneCentering": centering, "SteeringWithoutCruise": apart, "BlinkerPausesSteering": blinker, "MatchSpeedometer": speedometer, "QuietMode": quiet}
