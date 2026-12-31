"""Follow at the gap of the driving personality instead of wherever the car happens to settle.

The planner takes min(MPC, cruise, model). In steady following the model asks for about 0 m/s^2 at every gap from 0.9 s to 3.5 s: it matches the lead's speed
but never closes a gap. So the MPC's request to close one (+0.3 at 2 s, +0.8 at 3 s) loses the min() and the car settles at about 2.2 s, whatever the
personality. The same min() holds the car back when a lead that slowed speeds up again, because the model turns round about 2 s later than the MPC.

With a lead close ahead and the model only easing off, the model's request may be exceeded by up to an allowance, so the MPC, which follows the personality's
gap, can close in and pull away with the lead. It fades out as the model brakes harder and is never applied when the model calls for a stop or while slowing for
a curve. Stop-and-go has its own, get_crawl_allowance.

Behind a lead that speeds up it is more (get_pull_allowance): the model goes with it 2 s late, and asks for half of what the lead does. Only while the model
itself wants to go faster, and the car isn't closing in.
"""
import numpy as np
from openpilot.cereal import log
from openpilot.astralpilot.driving.gaps import get_crawl_share

FADE_BP = [-0.8, -0.2]  # m/s^2 the model asks: none at -0.8 and below, full at -0.2 and above
MIN_SPEED = 5.0  # m/s, own speed: slower is stop-and-go, see CRAWL_GAP_BP
MIN_LEAD_SPEED = 3.0  # m/s
MIN_LEAD_PROB = 0.5
MAX_GAP = 3.5  # s, a lead further out than this is not being followed
CLOSING_BP = [0.5, 1.5]  # m/s, own speed over the lead's: all, none. Closing in on the lead there is no gap to close
PULL_BP = [-0.05, 0.1]  # m/s^2 the model asks: none, all of the pull allowance. Easing off for a light the lead still makes, it gets none
# Stop-and-go. The model brakes to rest 5-7 m back while the MPC would go on, and at 2-4 mph it asks for about 0 while the lead pulls 12 m ahead. Below
# MIN_SPEED its request may be exceeded while there is room to spare (gaps.get_crawl_share). The MPC and stop_guard.py bound it as before.
CRAWL_GAP_BP = [9.0, 11.0]  # m to a lead at rest: all, none. There may be a crossing in between
CRAWL_GAP_PER_SPEED = 3.0  # m more per m/s of the lead's speed
CRAWL_FADE_BP = [-1.2, -0.8]  # m/s^2 the model asks: none, all
# The model may be braking for something other than the lead: a stop line, a red light, a person walking between the cars. Behind a lead at rest close
# ahead that is unlikely. Further back, or behind one that rolls, only a request of about 0 is exceeded, not braking.
CRAWL_FAR_BP = [7.0, 9.0]  # m to the lead: near, far
CRAWL_ROLLING_BP = [0.5, 1.5]  # m/s, the lead's speed: at rest, rolling
CRAWL_KEEP_V = [-0.8, -0.1]  # m/s^2 the model may ask for with all of it still there: near and at rest, far or rolling
CRAWL_KEEP_FADE = 0.3  # m/s^2 further down: none
CRAWL_ANGLE_BP = [30.0, 60.0]  # deg of steering wheel: all, none. As launch.py: out of a lot, a crossing car is no lead


def get_allowance(personality) -> float:
  # compared with ==, as accel_boost.py does: selfdriveState.personality is a capnp enum, not a plain int
  if personality == log.LongitudinalPersonality.aggressive:
    return 0.4  # m/s^2
  elif personality == log.LongitudinalPersonality.standard:
    return 0.25
  return 0.0  # relaxed: the model's own following, as comma has it


def get_pull_allowance(personality) -> float:
  if personality == log.LongitudinalPersonality.aggressive:
    return 0.6  # m/s^2
  elif personality == log.LongitudinalPersonality.standard:
    return 0.35
  return 0.0


def get_crawl_allowance(personality, lead, v_ego, a_model, steering_angle):
  if personality == log.LongitudinalPersonality.aggressive:
    allowance = 0.6  # m/s^2
  elif personality == log.LongitudinalPersonality.standard:
    allowance = 0.3
  else:
    return 0.0
  v_lead = max(lead.vLead, 0.0)
  share = (get_crawl_share(lead, v_ego) * np.interp(lead.dRel - CRAWL_GAP_PER_SPEED * v_lead, CRAWL_GAP_BP, [1.0, 0.0]) *
           np.interp(a_model, CRAWL_FADE_BP, [0.0, 1.0]))
  keep = max(np.interp(lead.dRel, CRAWL_FAR_BP, CRAWL_KEEP_V), np.interp(v_lead, CRAWL_ROLLING_BP, CRAWL_KEEP_V))
  share = min(share, np.interp(a_model, [keep - CRAWL_KEEP_FADE, keep], [0.0, 1.0]))
  return allowance * float(share * np.interp(abs(steering_angle), CRAWL_ANGLE_BP, [1.0, 0.0]))


def lead_follow_allowance(personality, lead, v_ego: float, a_model: float, model_should_stop: bool,
                          curve_offset: float, steering_angle: float) -> float:
  """How far above the model's request (m/s^2) the planner may go while following `lead` (radarState.leadOne)."""
  if model_should_stop or curve_offset != 0.0 or not lead.present:
    return 0.0
  if v_ego < MIN_SPEED:
    return get_crawl_allowance(personality, lead, v_ego, a_model, steering_angle)
  if lead.vLead < MIN_LEAD_SPEED or lead.modelProb < MIN_LEAD_PROB:
    return 0.0
  if lead.dRel > MAX_GAP * v_ego:
    return 0.0
  allowance = get_allowance(personality) * np.interp(a_model, FADE_BP, [0.0, 1.0]) + get_pull_allowance(personality) * np.interp(a_model, PULL_BP, [0.0, 1.0])
  return float(allowance * np.interp(v_ego - lead.vLead, CLOSING_BP, [1.0, 0.0]))
