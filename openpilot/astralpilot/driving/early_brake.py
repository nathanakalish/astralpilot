"""A little more braking, sooner, behind a lead that is braking to a stop.

The MPC lets a lead's braking fade out of its prediction within a second or two, so it starts gently and finishes hard: behind a lead that brakes at -1 to
-1.9 m/s^2 from 34 mph it asks for -0.6 to -1.4 in those seconds and peaks at -2.3 near the end, at 14 mph.

With the lead braking firmly and a stop only seconds away, take it to brake on as it does now: that gives the place where it stops, and the constant
deceleration that stops the car GAP behind it. The request moves toward that by MAX_EXTRA at most, so the braking starts sooner and the end has less left to
do. It never brakes less than the planner asks.
"""
import numpy as np
from openpilot.common.realtime import DT_MDL

GAP = 6.0  # m
REACT_T = 0.4  # s
MIN_LEAD_PROB = 0.7
LEAD_BRAKE_BP = [0.4, 0.8]  # m/s^2 of lead braking: none, all
STOP_TIME_BP = [10.0, 16.0]  # s until the lead would be at rest: all, none. Most slowdowns at speed never get there
HEADWAY_BP = [3.0, 4.0]  # s behind the lead: all, none. From further back the lead often speeds up again
SPEED_BP = [4.0, 7.0]  # m/s, own speed: none, all. Below, stop_guard.py has it
MIN_ROOM = 3.0  # m
MAX_EXTRA = 0.8  # m/s^2
RATE_ON = 1.0  # m/s^3
RATE_OFF = 1.0  # m/s^3


def get_extra_brake(lead, v_ego, a_request):
  """m/s^2 of braking to add to a_request."""
  if not lead.present or lead.modelProb < MIN_LEAD_PROB or lead.aLeadK > -LEAD_BRAKE_BP[0] or lead.vLead <= 0.0:
    return 0.0
  brake = -lead.aLeadK
  weight = (np.interp(brake, LEAD_BRAKE_BP, [0.0, 1.0]) * np.interp(lead.vLead / brake, STOP_TIME_BP, [1.0, 0.0]) *
            np.interp(v_ego, SPEED_BP, [0.0, 1.0]) * np.interp(lead.dRel / max(v_ego, 1.0), HEADWAY_BP, [1.0, 0.0]))
  room = lead.dRel + lead.vLead**2 / (2 * brake) - GAP - v_ego * REACT_T
  need = v_ego**2 / (2 * max(room, MIN_ROOM))
  return float(np.clip(need + min(a_request, 0.0), 0.0, MAX_EXTRA) * weight)


class EarlyBrake:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.extra = 0.0

  def reset(self):
    self.extra = 0.0

  def update(self, lead, v_ego, a_request):
    want = get_extra_brake(lead, v_ego, a_request)
    self.extra = float(np.clip(np.nan_to_num(want), self.extra - RATE_OFF * self.dt, self.extra + RATE_ON * self.dt))
    return min(a_request, a_request - self.extra) if self.extra > 0.0 else a_request
