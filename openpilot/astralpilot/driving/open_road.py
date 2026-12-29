"""On an open road, get up to the set speed.

The planner takes the lowest of the MPC, the cruise law and the model's request, so the set speed is only a cap, and the model asks for about 0 m/s^2 at
whatever speed it is going. On open road, 3 mph or more under the set speed, its request sits between -0.11 and +0.13 (p10-p90): it is not slowing for
anything, it just never closes the difference.

While the model holds a steady speed with nothing near ahead, its request may be exceeded by an allowance. The cruise law still ends it at the set speed and
the MPC still bounds it for any lead. The model keeps its say: the allowance goes as soon as its plan slows down within the next 10 s, it asks to slow, it
wants to stop, the road bends, or slower traffic is in view at any distance.
"""
import numpy as np
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

PLAN_BP = [-2.5, -1.0]  # m/s, lowest speed in the model's 10 s plan less the current speed: none, all
MODEL_BP = [-0.15, -0.05]  # m/s^2, the model's own request: none, all
LAT_ACCEL_BP = [1.0, 2.0]  # m/s^2 of lateral acceleration now: all, none
SPEED_BP = [4.0, 8.0]  # m/s: none, all
MIN_LEAD_PROB = 0.5
OPEN_GAP = 3.5  # s, a lead closer than this is lead_follow.py's
SLOWER_LEAD_PROB = 0.3  # a lead this likely, and SLOWER_LEAD m/s slower, ends it wherever it is
SLOWER_LEAD = 1.0  # m/s
RATE_UP = 0.5  # m/s^3
RATE_DOWN = 1.5  # m/s^3

# The driver has just asked for more speed, by switching cruise on or raising it. The model takes a car that coasts for a slowdown that goes on, so its plan
# would hold the car back for seconds. For GO_T a plan like that is not waited for. One that loses over 10 mph still is: most of those are followed by real
# braking, against one in sixteen of the rest. So is the model's own request under GO_MODEL_BP.
GO_T = 3.0  # s
GO_PLAN_BP = [-6.0, -4.5]  # m/s: none, all
GO_MODEL_BP = [-0.4, -0.25]  # m/s^2: none, all
GO_RATE_UP = 1.5  # m/s^3
GO_SPEED = 2.0  # m/s under the set speed at least
GO_RAISED = 0.3  # m/s the set speed went up


def get_allowance(personality=log.LongitudinalPersonality.standard):
  if personality == log.LongitudinalPersonality.aggressive:
    return 0.8  # m/s^2
  elif personality == log.LongitudinalPersonality.standard:
    return 0.5
  return 0.0  # relaxed: comma's own behavior


def get_open_road_target(personality, model, lead, v_ego, a_model, curve_offset, go=False):
  """The allowance the road ahead justifies now, m/s^2."""
  if model.action.shouldStop or curve_offset != 0.0 or len(model.velocity.x) == 0:
    return 0.0
  if lead.present and lead.modelProb > MIN_LEAD_PROB and lead.dRel < OPEN_GAP * v_ego:
    return 0.0
  if lead.present and lead.modelProb > SLOWER_LEAD_PROB and lead.vLead < v_ego - SLOWER_LEAD:
    return 0.0
  # radarState only carries a lead past 0.5: the model's own list has it sooner
  if any(x.prob > SLOWER_LEAD_PROB and x.v[0] < v_ego - SLOWER_LEAD for x in model.leadsV3 if len(x.v)):
    return 0.0
  plan_drop = float(np.min(model.velocity.x)) - v_ego
  lat_accel = abs(model.action.desiredCurvature) * v_ego**2
  return (get_allowance(personality) * float(np.interp(plan_drop, GO_PLAN_BP if go else PLAN_BP, [0.0, 1.0])) *
          float(np.interp(a_model, GO_MODEL_BP if go else MODEL_BP, [0.0, 1.0])) * float(np.interp(lat_accel, LAT_ACCEL_BP, [1.0, 0.0])) *
          float(np.interp(v_ego, SPEED_BP, [0.0, 1.0])))


class DriverGo:
  """True for GO_T after the driver switched cruise on or raised the set speed, with the car well under it. Not after limit_cruise.py raised it: nobody asked
  for more than the model wants then"""
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.t = GO_T
    self.enabled = True  # started with cruise on: nothing has been asked for
    self.v_cruise = float('inf')

  def update(self, enabled, v_cruise, v_ego, by_map=False):
    change = 0.0 if by_map else v_cruise - self.v_cruise
    if enabled and (not self.enabled or change > GO_RAISED):
      self.t = 0.0
    elif not enabled or change < -GO_RAISED:
      self.t = GO_T
    else:
      self.t = min(self.t + self.dt, GO_T)
    self.enabled, self.v_cruise = enabled, v_cruise
    return self.t < GO_T and v_cruise - v_ego > GO_SPEED


class OpenRoad:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.allowance = 0.0

  def reset(self):
    self.allowance = 0.0

  def update(self, personality, model, lead, v_ego, a_model, curve_offset, go=False):
    target = get_open_road_target(personality, model, lead, v_ego, a_model, curve_offset, go)
    self.allowance = float(np.clip(target, self.allowance - RATE_DOWN * self.dt, self.allowance + (GO_RATE_UP if go else RATE_UP) * self.dt))
    return self.allowance
