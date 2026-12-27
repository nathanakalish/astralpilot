"""Close up behind a stopping car in one go, not at a crawl.

When the car ahead brakes for a light and then rolls on to the line, this car is down to 3 mph with 9 m still between them. The MPC lets the gap shrink with
the speed, so the last few meters take seven seconds.

At low speed, with a lead that has nearly stopped and is not braking hard, the time to brake is when that takes ROLL_BRAKE to come to rest REST behind it,
taking the lead to stop short from here on. Until then the MPC's light braking is left out and the car keeps rolling. It only ever takes away braking under
MAX_NEED, never asks for gas, and stop_guard.py and the model's own request come after it.
"""
import numpy as np
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

REST = 4.7  # m behind the lead at rest. The converter creeps against a light brake, so it ends nearer 4
LEAD_STOP = 2.5  # m/s^2, the lead may brake this hard from now on
REACT_T = 0.4  # s
SPEED_BP = [0.9, 1.4, 4.5, 6.0]  # m/s, own speed: none, all, all, none. Slower than that it could only stretch the crawl
LEAD_SPEED_BP = [2.0, 3.5]  # m/s: all, none
LEAD_ACCEL_BP = [-1.6, -0.9]  # m/s^2, the lead's: none, all
LEAD_PROB_BP = [0.8, 0.95]
ROLL_BRAKE = [0.35, 0.55]  # m/s^2 of needed braking: none of it yet, all
MAX_NEED = [0.75, 0.95]  # m/s^2: all, none. A firmer stop is the MPC's
MIN_ROOM = 0.3  # m
MAX_LIFT = 0.7  # m/s^2
RATE_ON = 1.5  # m/s^3
RATE_OFF = 5.0  # m/s^3


def get_lift(lead, v_ego, a_mpc):
  """m/s^2 of the MPC's braking behind this lead that can wait."""
  v_lead = max(lead.vLead, 0.0)
  room = lead.dRel - REST + v_lead**2 / (2 * LEAD_STOP) - v_ego * REACT_T
  if a_mpc >= 0.0 or room <= MIN_ROOM or not np.isfinite([lead.dRel, lead.vLead, lead.aLeadK]).all():
    return 0.0
  need = v_ego**2 / (2 * room)
  wanted = -need * float(np.interp(need, ROLL_BRAKE, [0.0, 1.0]))
  share = (np.interp(v_ego, SPEED_BP, [0.0, 1.0, 1.0, 0.0]) * np.interp(v_lead, LEAD_SPEED_BP, [1.0, 0.0]) * np.interp(lead.aLeadK, LEAD_ACCEL_BP, [0.0, 1.0]) *
           np.interp(lead.modelProb, LEAD_PROB_BP, [0.0, 1.0]) * np.interp(need, MAX_NEED, [1.0, 0.0]))
  return float(np.clip(wanted - a_mpc, 0.0, MAX_LIFT) * share)


class RollUp:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.lift = 0.0

  def reset(self):
    self.lift = 0.0

  def update(self, personality, leads, v_ego, a_mpc):
    leads = [lead for lead in leads if lead.present]
    lift = 0.0
    # compared with !=: selfdriveState.personality is a capnp enum
    if len(leads) > 0 and personality != log.LongitudinalPersonality.relaxed:
      lift = min(get_lift(lead, v_ego, a_mpc) for lead in leads)
    self.lift = float(np.clip(lift, self.lift - RATE_OFF * self.dt, self.lift + RATE_ON * self.dt))
    return min(a_mpc + self.lift, 0.0) if self.lift > 0.0 and a_mpc < 0.0 else a_mpc
