"""In stop-and-go, never ask for less braking than stopping with room takes.

The MPC treats its gap as a soft cost, so at low speed it eases into a lead: it can ask for -0.5 to -1.0 m/s^2 while heading for less than 2 m behind a
creeping car.

This is plain kinematics on the lead radarState already carries: the constant deceleration that takes the closing speed out GAP behind the lead, after
REACT_T for the car's own delay. Behind a stopped lead that is a stop with room. The request may never be weaker. It only ever adds braking, for every
personality, says nothing while the car is not closing in, and leaves speeds above 27 mph to the MPC.
"""
import numpy as np
from openpilot.common.realtime import DT_MDL

GAP = 4.5  # m
GAP_T = 0.5  # s of the lead's speed added to GAP: a creeping lead may stop any time
REACT_T = 0.4  # s
LEAD_LOOKAHEAD_T = 0.5  # s of the lead's current braking counted now
MIN_LEAD_PROB = 0.5
NEED_BP = [0.6, 1.0]  # m/s^2 of needed braking: none of it asked for, all. Below, there is time, and braking early feels wrong
# With GAP nearly used up, half the way down to CLOSE_GAP may be used too: it stops a little closer rather than sharply.
CLOSE_GAP = 3.0  # m
CLOSE_SHARE = 0.5
MIN_ROOM = 0.4  # m, floor of the stopping distance: bounds the request a noisy distance can make
SPEED_BP = [9.0, 12.0]  # m/s: all, none
MAX_BRAKE = 3.5  # m/s^2
RATE_ON = 3.0  # m/s^3
RATE_OFF = 2.0  # m/s^3


def get_needed_brake(lead, v_ego):
  """The deceleration, m/s^2 >= 0, that takes out the closing speed GAP behind `lead` (radarState.leadOne)."""
  if not lead.present or lead.modelProb < MIN_LEAD_PROB:
    return 0.0
  v_lead = max(0.0, lead.vLead + min(lead.aLeadK, 0.0) * LEAD_LOOKAHEAD_T)
  closing = v_ego - v_lead
  if closing <= 0.0:
    return 0.0
  room = lead.dRel - GAP - GAP_T * v_lead - closing * REACT_T
  room = max(room, CLOSE_SHARE * (lead.dRel - CLOSE_GAP), MIN_ROOM)
  need = closing**2 / (2 * room)
  # with little speed left, the brake that takes it out within half a second is plenty; that also hands the last half
  # meter per second back to the planner's own stop
  need = min(need, closing / 0.5, MAX_BRAKE)
  return float(need * np.interp(need, NEED_BP, [0.0, 1.0]) * np.interp(v_ego, SPEED_BP, [1.0, 0.0]))


class StopGuard:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.brake = 0.0

  def reset(self):
    self.brake = 0.0

  def update(self, leads, v_ego):
    """The highest acceleration (<= 0) the planner may ask for, or None when the guard has nothing to say."""
    need = max(float(np.nan_to_num(get_needed_brake(lead, v_ego))) for lead in leads)  # max(NaN, x) is NaN
    self.brake = float(np.clip(need, self.brake - RATE_OFF * self.dt, self.brake + RATE_ON * self.dt))
    return -self.brake if self.brake > 0.0 else None
