"""Brisk starts once the model has decided to go.

Off the line the model's request builds slowly: 0.2-0.4 m/s^2 as the wheels turn and 0.4-1.2 0.7 s later, while the MPC and the cruise law already ask for
more. Once the model asks to go and its plan speeds up, its request may be exceeded by an allowance until about 20 mph. The MPC still bounds it behind a lead
and the cruise law on a clear road. It never starts the car: there is none until the model itself asks for acceleration, and none while it wants to stop or
the car is turning hard. Nor with the wheel turned: at walking speed the sideways acceleration says nothing about a tight turn out of a lot.
"""
import numpy as np
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

SPEED_BP = [6.0, 10.0]  # m/s: all, none (open_road.py and lead_follow.py take over)
MODEL_BP = [0.1, 0.3]  # m/s^2, the model's own request: none, all
PLAN_T = 4.0  # s
PLAN_BP = [0.5, 2.0]  # m/s, the model's planned speed at PLAN_T over the current speed: none, all
LAT_ACCEL_BP = [1.0, 2.0]  # m/s^2: all, none
ANGLE_BP = [30.0, 60.0]  # deg of steering wheel: all, none
RATE_UP = 3.0  # m/s^3
RATE_DOWN = 3.0  # m/s^3


def get_allowance(personality=log.LongitudinalPersonality.standard):
  if personality == log.LongitudinalPersonality.aggressive:
    return 1.0  # m/s^2
  elif personality == log.LongitudinalPersonality.standard:
    return 0.5
  return 0.0  # relaxed: comma's own behavior


def get_launch_jerk(personality, v_ego):
  """m/s^3 the cruise law's request may rise at, or 0 for comma's own limit."""
  if personality == log.LongitudinalPersonality.aggressive:
    return float(np.interp(v_ego, SPEED_BP, [3.0, 0.0]))
  return 0.0


def get_launch_target(personality, model, v_ego, curve_offset, steering_angle):
  """The allowance the model's own start justifies now, m/s^2."""
  if model.action.shouldStop or curve_offset != 0.0 or len(model.velocity.x) == 0:
    return 0.0
  planned = float(np.interp(PLAN_T, model.velocity.t, model.velocity.x)) - v_ego
  lat_accel = abs(model.action.desiredCurvature) * v_ego**2
  return (get_allowance(personality) * float(np.interp(model.action.desiredAcceleration, MODEL_BP, [0.0, 1.0])) *
          float(np.interp(planned, PLAN_BP, [0.0, 1.0])) * float(np.interp(lat_accel, LAT_ACCEL_BP, [1.0, 0.0])) *
          float(np.interp(v_ego, SPEED_BP, [1.0, 0.0])) * float(np.interp(abs(steering_angle), ANGLE_BP, [1.0, 0.0])))


class Launch:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.allowance = 0.0

  def reset(self):
    self.allowance = 0.0

  def update(self, personality, model, v_ego, curve_offset, steering_angle):
    target = get_launch_target(personality, model, v_ego, curve_offset, steering_angle)
    self.allowance = float(np.clip(target, self.allowance - RATE_DOWN * self.dt, self.allowance + RATE_UP * self.dt))
    return self.allowance
