"""Tells the driver when a turn is too tight for the power steering.

It faults with the wheel past 90 deg, so opendbc lets go of it before that (opendbc/car/subaru/impreza_2020/steer_guard.py), and near there it holds
torque back. comma's own warning needs a saturated controller, which torque that is held back never gives, and it stays quiet for 2 s after any frame of
steeringPressed, which this car's torque sensor flickers over. So here a press has to last to count as the driver steering, and there are two more reasons:

  notice    openpilot has let go and the driver isn't steering: comma's text, no sound
  warning   nobody has had the wheel for HANDS_OFF_T with it let go, or the car is held short of the turn it wants: comma's alert, with its sound

Changing lanes, a hand on the wheel moves the car off the line that openpilot wants, and its controller saturates against that. That is no tight turn, so then
only the angle counts, until CHANGE_T after it.
"""
from opendbc.car.subaru.impreza_2020.steer_guard import ANGLE_OFF, ANGLE_ON
from openpilot.common.realtime import DT_CTRL

# deg: from where openpilot may be short of the turn it wants with the wheel no longer moving. The guard goes by where the wheel will be in 0.3 s, so in a turn
# it holds it at 65-67
LIMITED_ANGLE = 62.0
MIN_SPEED = 2.2  # m/s. Slower is parking, no need to be told
PRESS_T = 0.3  # s of steeringPressed that count as the driver steering
MUTE_T = 2.0  # s after that: letting the wheel run back from a turn is quiet too
SHORT_T = 0.1  # s. Turning in, the car is briefly short from its lag alone
HANDS_OFF_T = 2.0  # s
HANDS_OFF_MIN_SPEED = 1.0  # m/s
SHORT_RATIO = 1.2  # as comma has it: the turn it wants over the one it makes
SHORT_MIN_ACCEL = 1.0  # m/s^2
CHANGE_T = 1.0  # s


def is_short_of_the_turn(desired_curvature: float, curvature: float, v_ego: float) -> bool:
  v2 = max(v_ego, 0.3)**2
  desired, actual = abs(desired_curvature * v2), abs(curvature * v2 + 1e-3)
  return desired > SHORT_MIN_ACCEL and desired > SHORT_RATIO * actual


class TurnLimit:
  def __init__(self, dt=DT_CTRL):
    self.dt = dt
    self.let_go = False  # by the angle, as the guard does it
    self.pressed_t = 0.0
    self.since_press = MUTE_T
    self.hands_off_t = 0.0
    self.short_t = 0.0
    self.since_change = CHANGE_T
    self.notice = False
    self.warning = False

  def update(self, CS, steering: bool, short: bool, saturated: bool, changing_lanes: bool = False) -> None:
    """short: of the turn it wants. saturated: the controller says it can't do more."""
    angle = abs(CS.steeringAngleDeg)
    self.let_go = angle >= (ANGLE_ON if self.let_go else ANGLE_OFF)
    self.pressed_t = self.pressed_t + self.dt if CS.steeringPressed else 0.0
    self.since_press = 0.0 if self.pressed_t > PRESS_T else self.since_press + self.dt
    self.hands_off_t = 0.0 if CS.steeringPressed else self.hands_off_t + self.dt
    self.since_change = 0.0 if changing_lanes else self.since_change + self.dt
    saturated = saturated and self.since_change >= CHANGE_T
    self.short_t = self.short_t + self.dt if steering and short and (saturated or self.let_go or angle >= LIMITED_ANGLE) else 0.0

    muted = self.since_press < MUTE_T
    # a flicker of the sensor doesn't blank a notice that is up
    self.notice = steering and self.let_go and not muted and (self.notice or not CS.steeringPressed) and CS.vEgo > MIN_SPEED
    unattended = steering and self.let_go and self.hands_off_t > HANDS_OFF_T and CS.vEgo > HANDS_OFF_MIN_SPEED
    self.warning = unattended or (self.short_t > SHORT_T and not muted and not CS.steeringPressed)
