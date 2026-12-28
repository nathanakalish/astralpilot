"""Brake for the stop the model plans, not for the weaker request it sends along.

With no car ahead the model's plan ends at the line of a red light or a stop sign, but the braking it asks for is short of what that takes, by about a
quarter. So the stop slides forward, into the crosswalk.

While the plan stops at a steady place the request is what brings the car to rest there evenly, at most EXTRA_MAX over the planner's. When the model gives the
stop up (the light turned green) this ends with it. It never brakes less than the planner asks, and it adds nothing where no stop is planned.
"""
from collections import deque

import numpy as np
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.modeld.constants import ModelConstants

T_IDXS = np.array(ModelConstants.T_IDXS)
STOP_V = 1.0  # m/s: a plan that gets under this stops there
STAY_V = 1.5  # m/s, the same once it brakes for the stop: the plan's lowest speed wanders around 1
MISSED = 2  # frames without a stop that change nothing
PLAN_T = 9.0  # s, how far ahead a planned stop counts
STEADY_T = 0.5  # s
STEADY_SHARE = 0.8  # of the frames of that have a stop
STEADY_SPREAD = 6.0  # m, between the 15th and 85th percentile of them
LEAD_PROB = 0.5  # a car ahead is the MPC's; its stops are planned with room
# m. Drivers stand 0.5-1 m past the planned place, the first one under STOP_V. With -0.5 here the car stood 0.6-1.2 m short of where the plan ends, too far back
# from the line. The soft end of a stop (soft_stop.py) takes a little more
PAST_SPOT = 0.25
MIN_ROOM = 0.7  # m
MIN_SPEED = 0.6  # m/s. Under 1 MIN_ROOM lets the braking fade; cutting it off there would be felt
MODEL_BRAKE_BP = [-0.3, -0.1]  # m/s^2 the model asks for: all, none. Not where it merely lets the car roll out
EXTRA_MAX = 0.8  # m/s^2 on top of the planner's request
MAX_BRAKE = 2.6  # m/s^2 that this goes up to
RATE_ON = 1.0  # m/s^3
RATE_OFF = 2.5  # m/s^3


class PlanBrake:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.frames = round(STEADY_T / dt)
    self.spots: deque[float | None] = deque(maxlen=self.frames)  # m, where each plan stops, None without
    self.reset()

  def reset(self):
    self.x = 0.0  # m driven
    self.extra = 0.0
    self.missed = 0
    self.left = None  # m to the planned stop
    self.share = 0.0  # of the extra braking, by the model's own request
    self.spots.clear()

  @staticmethod
  def get_room(model, staying=False):
    """m to where the plan stops, None if it does not."""
    v, x = np.array(model.velocity.x), model.position.x
    if len(v) != len(T_IDXS) or len(x) != len(T_IDXS):
      return None
    slow = np.flatnonzero((v < STOP_V) & (T_IDXS <= PLAN_T))
    if staying and not len(slow):
      slow = np.flatnonzero((v < STAY_V) & (T_IDXS <= PLAN_T))
    return float(x[int(slow[0])]) if len(slow) and np.isfinite(x[int(slow[0])]) else None

  def get_spot(self):
    spots = [s for s in self.spots if s is not None]
    if self.spots[-1] is None or len(spots) < STEADY_SHARE * self.frames:
      return None
    if np.percentile(spots, 85) - np.percentile(spots, 15) > STEADY_SPREAD:
      return None
    return float(np.median(spots))

  def update(self, model, leads, v_ego, a_request):
    self.x += v_ego * self.dt
    lead = any(x.present and x.modelProb > LEAD_PROB for x in leads)
    room = None if lead else self.get_room(model, self.extra > 0.0)
    self.missed = 0 if room is not None else self.missed + 1
    self.spots.append(None if room is None else self.x + room)

    extra = 0.0
    if np.isfinite(model.action.desiredAcceleration):
      self.share = float(np.interp(model.action.desiredAcceleration, MODEL_BRAKE_BP, [1.0, 0.0]))
    spot = self.get_spot()
    self.left = None if spot is None else spot - self.x
    if spot is not None and v_ego > MIN_SPEED:
      need = min(v_ego**2 / (2 * max(spot + PAST_SPOT - self.x, MIN_ROOM)), MAX_BRAKE)
      extra = float(np.clip(need + min(a_request, 0.0), 0.0, EXTRA_MAX) * self.share)
    elif spot is None and not lead and self.missed <= MISSED and v_ego > MIN_SPEED:
      # still a stop, its place just moved: no more and no less until it is steady again
      extra = max(min(self.extra, MAX_BRAKE + a_request, EXTRA_MAX * self.share), 0.0)
    self.extra = float(np.clip(extra, self.extra - RATE_OFF * self.dt, self.extra + RATE_ON * self.dt))
    return a_request - self.extra if self.extra > 0.0 else a_request
