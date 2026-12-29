"""From the turn openpilot wants to the torque on the wheel, without jerks.

This car's wheel has friction worth FRICTION of the power steering's full torque: it stands still until that is overcome, then runs. A controller that waits for
an error first builds up torque behind a wheel that doesn't move, and then has too much of it: the wheel jumps some degrees, stops, and jumps again. So here
  - the torque a turn takes goes by the speed, as measured, and comes as early as the model asks for the turn,
  - the friction is overcome as soon as the turn is changing, in the direction it changes, and not only once the wheel is behind,
  - the wheel is compared by where it will be in a moment at the speed it has now: it gets less torque before it is there, not after.

In town the last one does harm. A turn takes tens of degrees there, the wheel runs, and once it runs there is little that slows it: torque that follows its
speed, a tenth of a second late, makes it run and stop, run and stop. And what the model asks for trembles by some degrees. So when slow
  - a line through the last requests takes the place of the latest one: it says without the trembling where the wheel should be, and how fast it should turn,
  - the torque for that is given at once: what holds the wheel there, its friction in the direction it should turn, and a little for its speed,
  - and what is still missing comes softly, by the angle alone.

Measured on three hours of recorded steering, and tuned in a simulation of the wheel along recorded roads. The numbers in CarParams for
comma's torque controller are not used.
"""
import math
from collections import deque

import numpy as np

from openpilot.cereal import log
from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY
from openpilot.selfdrive.controls.lib.latcontrol import LatControl

# What holds a turn, as a share of the full torque: per m/s^2 without the road's bank, by speed in m/s, and that much less for each m/s^2 more
SPEEDS = [14.0, 16.0, 19.0, 23.0]
HOLD = [0.46, 0.44, 0.385, 0.375]
HOLD_LESS = 0.16
# The friction that is made up for: going straight, by speed in m/s, and per m/s^2 more. A little less than there is (0.145, 0.125 on the highway, and 0.043):
# with more, the wheel would swing
FRICTION_SPEEDS = [20.0, 27.0]  # m/s
FRICTION = [0.12, 0.10]
FRICTION_MORE = 0.04
MAX_TURN = 2.6  # m/s^2, as far as the two were measured
# m/s^2 to ask for per m/s^2 of error. The slower, the more the wheel has to turn for it
GAIN_SPEEDS = [15.0, 30.0]
GAIN = [0.45, 0.26]
INTEGRAL_GAIN = [0.3, 0.6]  # 1/s, in town and above. In a long bend more would push the wheel through its friction, again and again
MAX_INTEGRAL = 0.8  # m/s^2
MAX_INTEGRAL_ERROR = 0.3  # m/s^2. A wheel that is far off, as after the driver has turned it, says nothing about what holds it
MIN_INTEGRAL_SPEED = 5.0  # m/s. Slower, and while openpilot doesn't steer, it fades: what was learned at speed turns the wheel far there
INTEGRAL_FADE_T = 1.0  # s

# The control for town, all of it and none
SLOW_SPEEDS = [12.0, 15.0]  # m/s
# What holds the wheel there, by speed in m/s: per degree of the wheel, less for each one more, and per m/s^2 as above. The tires resist being turned at all
ANGLE_SPEEDS = [3.0, 6.0, 9.0, 12.0, 15.0]
ANGLE_HOLD = [0.0118, 0.0158, 0.0141, 0.0136, 0.0097]
ANGLE_HALF = 45.0  # deg, where a degree more takes a quarter of what the first one does
TURN_HOLD = [0.283, 0.271, 0.255, 0.243, 0.287]
LINE_T = 0.4  # s, the requests the line goes through. With more the answer to a new wish comes later, and the car could begin to swing
SLOW_FRICTION = 0.12
TURNING_RATE = 4.0  # deg/s: from about here on the wheel is meant to turn, and gets the torque for its friction
BEHIND_ANGLE = 6.0  # deg: so far behind it gets that as well
RATE_HOLD = 0.0022  # per deg/s
ANGLE_GAIN = 0.012  # per deg

LOOK_AHEAD_T = 0.2  # s from now, where the wheel is compared
# How long after the model asks for a turn the wheel is to be there. It is not the delay openpilot measures and tells the model: that is measured on this
# very steering, which would follow its own delay then, later from drive to drive
FOLLOW_T = 0.2  # s
SLOW_FOLLOW_T = 0.385  # s, in town
RATE_RC = 0.03  # s
CHANGE_T = 0.7  # s over which the change of the turn is measured, up to the latest request
CHANGE_GAIN = 1.0  # s: a change of 0.1 m/s^3 overcomes the friction like an error of 0.1 m/s^2
FULL_FRICTION = 0.25  # m/s^2 of the two together for all of it. Less is a share, or it would flip with every ripple

# The car stays this far short of the turn for this long: that is all it can do, also with torque left. Then selfdrived may tell the driver.
# Compared with what was asked for a while ago: in a quick turn the wheel is behind at first, and then gets there
SHORT_ACCEL = 0.4  # m/s^2
SHORT_AFTER = 0.4  # s
SHORT_T = 0.4  # s
MIN_SHORT_SPEED = 10.0  # m/s, as comma has it for the full torque

BUFFER_T = 1.0  # s


def line(points: np.ndarray, dt: float) -> tuple[float, float]:
  """Through points dt apart: its height at the last one, and its slope"""
  t = (np.arange(len(points)) - (len(points) - 1) / 2) * dt
  slope = float(points @ t / (t @ t))
  return float(points.mean()) + slope * float(t[-1]), slope


class SteerControl(LatControl):
  def __init__(self, CP, CI, dt):
    super().__init__(CP, CI, dt)
    self.requests: deque[float] = deque([0.0] * (round(BUFFER_T / dt) + 1), maxlen=round(BUFFER_T / dt) + 1)  # 1/m
    self.integral = 0.0  # m/s^2
    self.curvature: float | None = None  # 1/m, what the wheel does
    self.rate = 0.0  # 1/m/s
    self.short_t = 0.0
    self.frames = 0  # since it steers

  def request(self, age: float) -> float:
    """What was wanted this many seconds ago"""
    frames = min(max(age / self.dt, 0.0), len(self.requests) - 1)
    newer = -1 - int(frames)
    older = max(newer - 1, -len(self.requests))
    return self.requests[newer] + (self.requests[older] - self.requests[newer]) * (frames % 1)

  def fast_torque(self, v: float, curvature: float, roll: float, VM) -> tuple[float, float, float]:
    """Without the integral: what holds the wheel, what brings it there, and the error, in m/s^2"""
    v2, wanted = v**2, self.requests[-1]
    error = (self.request(FOLLOW_T - LOOK_AHEAD_T) - curvature - self.rate * LOOK_AHEAD_T) * v2
    change = (wanted - self.request(CHANGE_T)) * v2 / CHANGE_T
    net = wanted * v2 - roll * ACCELERATION_DUE_TO_GRAVITY
    turn = min(abs(net), MAX_TURN)
    friction = float(np.interp(v, FRICTION_SPEEDS, FRICTION)) + FRICTION_MORE * turn
    friction *= float(np.clip((error + CHANGE_GAIN * change) / FULL_FRICTION, -1.0, 1.0))
    hold = float(np.interp(v, SPEEDS, HOLD))
    return hold * net * (1.0 - HOLD_LESS * turn), hold * float(np.interp(v, GAIN_SPEEDS, GAIN)) * error + friction, error

  def slow_torque(self, v: float, curvature: float, roll: float, VM) -> tuple[float, float, float]:
    """The same for town, by the angle of the wheel"""
    points = np.array(self.requests)[-round(LINE_T / self.dt):]
    if self.frames < len(points):  # the ones from before are the way the driver turned the wheel
      points[:-self.frames] = points[-self.frames]
    last, slope = line(points, self.dt)
    wanted = last - slope * (SLOW_FOLLOW_T - LOOK_AHEAD_T)
    # Angles are to the side of the torque here, the car counts them the other way
    degrees = math.degrees(VM.get_steer_from_curvature(1e-3, v, 0.0)) / 1e-3
    angle, rate, behind = wanted * degrees, slope * degrees, (wanted - curvature) * degrees

    net = wanted * v**2 - roll * ACCELERATION_DUE_TO_GRAVITY
    turn = min(abs(net), MAX_TURN)
    hold = float(np.interp(v, ANGLE_SPEEDS, ANGLE_HOLD)) * angle / (1.0 + abs(angle) / ANGLE_HALF)
    hold += float(np.interp(v, ANGLE_SPEEDS, TURN_HOLD)) * net * (1.0 - HOLD_LESS * turn)
    friction = (SLOW_FRICTION + FRICTION_MORE * turn) * float(np.clip(math.tanh(rate / TURNING_RATE) + behind / BEHIND_ANGLE, -1.0, 1.0))
    return hold, friction + RATE_HOLD * rate + ANGLE_GAIN * behind, behind / degrees * v**2

  def fade(self) -> None:
    self.integral *= max(1.0 - self.dt / INTEGRAL_FADE_T, 0.0)

  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, curvature_limited, lat_delay):
    curvature = float(-VM.calc_curvature(math.radians(CS.steeringAngleDeg - params.angleOffsetDeg), CS.vEgo, params.roll))
    wanted = float(desired_curvature)
    if not (math.isfinite(curvature) and math.isfinite(wanted) and math.isfinite(CS.vEgo)):
      active, curvature, wanted = False, self.curvature or 0.0, self.requests[-1]
    self.requests.append(wanted)
    if self.curvature is not None:
      self.rate += ((curvature - self.curvature) / self.dt - self.rate) * self.dt / (RATE_RC + self.dt)
    self.curvature = curvature

    self.frames = self.frames + 1 if active else 0
    state = log.ControlsState.LateralTorqueState.new_message()
    if not active:
      self.fade()
      self.short_t = 0.0
      return 0.0, 0.0, state

    # Curvatures are kept, and all of them taken at the speed of this moment: braking in a turn is no change of the wheel.
    v, roll = CS.vEgo, float(params.roll)
    v2 = v**2
    fast = float(np.interp(v, SLOW_SPEEDS, [0.0, 1.0]))
    turning, setpoint = curvature * v2, self.request(SLOW_FOLLOW_T + (FOLLOW_T - SLOW_FOLLOW_T) * fast) * v2
    hold, correction, off = 0.0, 0.0, 0.0
    for share, control in ((fast, self.fast_torque), (1.0 - fast, self.slow_torque)):
      if share > 0.0:
        parts = control(v, curvature, roll, VM)
        hold, correction, off = hold + share * parts[0], correction + share * parts[1], off + share * parts[2]
    i = float(np.interp(v, SPEEDS, HOLD)) * self.integral
    torque = hold + correction + i

    behind = setpoint - turning
    if v < MIN_INTEGRAL_SPEED:
      self.fade()
    elif not (steer_limited_by_safety or CS.steeringPressed or (abs(torque) > self.steer_max and torque * behind > 0)):
      error = min(max(behind, -MAX_INTEGRAL_ERROR), MAX_INTEGRAL_ERROR)
      self.integral = float(np.clip(self.integral + float(np.interp(v, SLOW_SPEEDS, INTEGRAL_GAIN)) * error * self.dt, -MAX_INTEGRAL, MAX_INTEGRAL))
    asked = self.request(SHORT_AFTER) * v2
    short = (asked - turning) * asked > 0 and abs(asked - turning) > SHORT_ACCEL and v > MIN_SHORT_SPEED and not CS.steeringPressed
    self.short_t = self.short_t + self.dt if short else 0.0

    torque = float(np.clip(torque, -self.steer_max, self.steer_max))
    state.active = True
    for field, value in (("error", off), ("errorRate", -self.rate * v2), ("p", correction), ("i", i), ("f", hold), ("output", -torque),
                         ("actualLateralAccel", turning), ("desiredLateralAccel", setpoint)):
      setattr(state, field, float(value))  # the message takes no other kind
    at_most = self._check_saturation(self.steer_max - abs(torque) < 1e-3, CS, steer_limited_by_safety, curvature_limited)
    state.saturated = bool(at_most or self.short_t > SHORT_T)
    return -torque, 0.0, state  # left is positive for the car
