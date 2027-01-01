"""From the planner's request to the acceleration the car is asked for: comma's state machine, with an integral that knows the car answers late.

Against the request of this moment the car's own delay counts as an error, and an integral keeps adding while a request is still building: a third to a half
of what firm stops brake over the request. So here it compares the car with what was asked when it could last have answered. The brakes answer sooner than
the engine. Without that false error there is room for stronger gains, most on the brakes.
"""
from collections import deque

import numpy as np
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib import longcontrol as commas
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState

ACCEL_BP = [-0.6, -0.3]  # m/s^2, the request: the brakes, the engine
DELAY_V = [0.25, 0.45]  # s
KI_SCALE_V = [4.0, 2.0]  # times CarParams' ki
MAX_INTEGRAL = 0.8  # m/s^2
# It grows to its full gain over this long after engaging. The car's controller lets the brakes on slowly for 1.5 s after the driver's gas
# (opendbc/car/subaru/impreza_2020/gas_brake.py), and what is held back there is not an error
START_FRAMES = round(1.5 / DT_CTRL)
MAX_RATE = 4.0  # m/s^3, no faster than the car's controller passes a request on: a jump is not an error either
# Close to full braking none of the brakes are taken back: a car that slows harder than asked there is welcome to
GIVE_BACK_BP = [-3.0, -2.0]  # m/s^2, the request: none, all
# With the brakes no longer asked for, what was learned on them goes twice as fast. Light braking at speed is some 14% weak, and the throttle would come late
LET_GO_ACCEL = -0.3  # m/s^2
LET_GO = 2.0
# The last of a stop: slower at first while the wheels still turn, so that it doesn't end harder than soft_stop.py leaves it
STOPPING_RATE = 1.0  # m/s^3, comma's
STOPPING_RATE_ROLLING = 0.4  # m/s^3
STOPPING_ROLLING_FRAMES = round(0.4 / DT_CTRL)  # still rolling after this, it needs the brakes
STOPPING_SLOWING_BP = [-0.35, -0.15]  # m/s^2, the car's own: slowing that much it needs no more of them, and gets none. All of the rate
STOPPING_SLOWING_FRAMES = round(1.5 / DT_CTRL)  # but not for longer than this


class LongControl(commas.LongControl):
  def __init__(self, CP):
    super().__init__(CP)
    self.targets: deque[float] = deque(maxlen=round(max(DELAY_V) / DT_CTRL) + 1)
    self.integral = 0.0
    self.asked = 0.0  # the request as the car's controller passes it on
    self.active_frames = 0
    self.stopping_frames = 0

  def reset(self):
    super().reset()
    self.targets.clear()
    self.integral = 0.0

  def update_integral(self, a_target, CS):
    """m/s^2 on top of the request, from what the car did against the request it was answering."""
    if not np.isfinite([a_target, CS.aEgo]).all():
      return self.integral
    self.asked = a_target if len(self.targets) == 0 else self.asked + float(np.clip(a_target - self.asked, -MAX_RATE * DT_CTRL, MAX_RATE * DT_CTRL))
    self.targets.append(self.asked)
    delay = round(float(np.interp(a_target, ACCEL_BP, DELAY_V)) / DT_CTRL)
    if len(self.targets) <= delay:
      return self.integral  # just engaged: nothing it could have answered yet
    ki = float(np.interp(CS.vEgo, self.CP.longitudinalTuning.kiBP, self.CP.longitudinalTuning.kiV) * np.interp(a_target, ACCEL_BP, KI_SCALE_V))
    step = ki * (self.targets[-1 - delay] - CS.aEgo) * DT_CTRL * min(self.active_frames / START_FRAMES, 1.0)
    # none of it past what may be asked for, unless it leads back
    output = a_target + self.integral
    if not ((output >= self.pid.pos_limit and step > 0.0) or (output <= self.pid.neg_limit and step < 0.0)):
      if a_target > LET_GO_ACCEL and self.integral < 0.0 and step > 0.0:
        step = max(step, min(LET_GO * step, -self.integral))
      self.integral = float(np.clip(self.integral + step, -MAX_INTEGRAL, MAX_INTEGRAL))
    self.integral = min(self.integral, MAX_INTEGRAL * float(np.interp(a_target, GIVE_BACK_BP, [0.0, 1.0])))
    return self.integral

  def update(self, active, CS, a_target, should_stop, accel_limits):
    self.pid.neg_limit, self.pid.pos_limit = accel_limits
    self.long_control_state = commas.long_control_state_trans(active, self.long_control_state, should_stop, CS.brakePressed, CS.cruiseState.standstill)
    self.stopping_frames = self.stopping_frames + 1 if self.long_control_state == LongCtrlState.stopping else 0
    self.active_frames = 0 if self.long_control_state == LongCtrlState.off else self.active_frames + 1

    if self.long_control_state == LongCtrlState.off:
      self.reset()
      output_accel = 0.0
    elif self.long_control_state == LongCtrlState.stopping:
      output_accel = self.last_output_accel
      if output_accel > self.CP.stopAccel:
        rate = STOPPING_RATE
        if not CS.standstill and self.stopping_frames < STOPPING_SLOWING_FRAMES and np.isfinite(CS.aEgo):
          rate = STOPPING_RATE_ROLLING if self.stopping_frames < STOPPING_ROLLING_FRAMES else STOPPING_RATE
          rate *= float(np.interp(CS.aEgo, STOPPING_SLOWING_BP, [0.0, 1.0]))
        output_accel = min(output_accel, 0.0) - rate * DT_CTRL
      self.reset()
    else:
      self.pid.f, self.pid.i = a_target, self.update_integral(a_target, CS)  # controlsState logs these
      output_accel = self.pid.f + self.pid.i

    self.last_output_accel = float(np.clip(output_accel, *accel_limits))
    return self.last_output_accel
