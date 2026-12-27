"""The distances the car keeps, and what the planner's MPC is told about a lead. mpc.py puts these into comma's solver.

comma's gap is T_FOLLOW * v + 6 m with a flat T_FOLLOW, so the fixed 6 m makes it longer in seconds the slower the car goes: at 25 mph 1.8 s in aggressive and
2.0 s in the other two, where the car's own cruise control holds 1.0-1.1 s. The gaps in here are shorter at low speed, most of all in aggressive. Relaxed is
comma's own, but for the time gap behind a lead at rest.
"""
import numpy as np
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import COMFORT_BRAKE, STOP_DISTANCE

Personality = log.LongitudinalPersonality

# ***** the gap *****
# Standard is comma's by 25 m/s: any closer there, a lead that brakes at -5 m/s^2 from 30 m/s while the model wrongly predicts it speeding up would be hit
SPEED_BP = [8.0, 25.0]  # m/s, own speed
T_FOLLOW_STANDARD = [1.15, 1.45]  # s
# The middle speeds keep the low speeds' ratio, 1.24 s with the standstill distance
AGGRESSIVE_SPEED_BP = [8.0, 14.0, 21.0, 31.0]  # m/s
T_FOLLOW_AGGRESSIVE = [0.9, 0.92, 1.03, 1.2]  # s
T_FOLLOW_RELAXED = 1.45  # s
# Taken off STOP_DISTANCE while moving. None of it in stop-and-go: stops behind creeping traffic would end too close
TRIM_SPEED_BP = [4.0, 10.0]  # m/s
TRIM_AGGRESSIVE = 1.5  # m
TRIM_STANDARD = 0.75  # m


def get_t_follow(personality, v_ego):
  """s behind a lead."""
  if personality == Personality.relaxed:
    return T_FOLLOW_RELAXED
  elif personality == Personality.standard:
    return float(np.interp(v_ego, SPEED_BP, T_FOLLOW_STANDARD))
  elif personality == Personality.aggressive:
    return float(np.interp(v_ego, AGGRESSIVE_SPEED_BP, T_FOLLOW_AGGRESSIVE))
  raise NotImplementedError("Longitudinal personality not supported")


def get_distance_trim(personality, v_ego):
  """m taken off STOP_DISTANCE behind any lead."""
  if personality == Personality.aggressive:
    return float(np.interp(v_ego, TRIM_SPEED_BP, [0.0, TRIM_AGGRESSIVE]))
  elif personality == Personality.standard:
    return float(np.interp(v_ego, TRIM_SPEED_BP, [0.0, TRIM_STANDARD]) * np.interp(v_ego, SPEED_BP, [1.0, 0.0]))
  return 0.0


def get_target_gap(personality, v_ego):
  """m the car settles at behind a lead at its own speed."""
  return get_t_follow(personality, v_ego) * v_ego + STOP_DISTANCE - get_distance_trim(personality, v_ego)


# ***** stop-and-go *****
# At a crawl drivers sit about a meter closer. So up to CRAWL_TRIM is taken off again, but only while a gentle brake still takes the car down to the lead's
# speed CRAWL_REST behind it. A firm stop, or one that is close already, keeps the whole distance.
CRAWL_TRIM = 1.0  # m, aggressive
CRAWL_SPEED_BP = [4.0, 6.0]  # m/s, own speed: all, none
CRAWL_REST = 3.9  # m
CRAWL_T = 0.9  # s, of the lead's speed on top
CRAWL_ROOM_BP = [0.0, 0.8]  # m more than that: none, all
CRAWL_NEED_BP = [0.5, 0.8]  # m/s^2: all, none
CRAWL_LEAD_ACCEL_BP = [-0.6, -0.3]  # m/s^2, the lead's: none, all
CRAWL_PROB_BP = [0.8, 0.95]


def get_crawl_share(lead, v_ego):
  """0 to 1: slow, with room to spare behind this lead."""
  v_lead = max(lead.vLead, 0.0)
  room = lead.dRel - CRAWL_REST - CRAWL_T * v_lead
  need = max(v_ego - v_lead, 0.0)**2 / (2 * max(room, 0.1))
  return float(np.interp(v_ego, CRAWL_SPEED_BP, [1.0, 0.0]) * np.interp(room, CRAWL_ROOM_BP, [0.0, 1.0]) * np.interp(need, CRAWL_NEED_BP, [1.0, 0.0]) *
               np.interp(lead.aLeadK, CRAWL_LEAD_ACCEL_BP, [0.0, 1.0]) * np.interp(lead.modelProb, CRAWL_PROB_BP, [0.0, 1.0]))


def get_crawl_trim(personality, leads, v_ego):
  """m taken off the distance to the leads, all of them present."""
  if personality != Personality.aggressive or len(leads) == 0:
    return 0.0
  return CRAWL_TRIM * min(get_crawl_share(lead, v_ego) for lead in leads)


# ***** a lead at rest *****
# Against an obstacle at rest the MPC keeps v^2/(2*COMFORT_BRAKE) + T_FOLLOW*v + STOP_DISTANCE. Tracking that, the deceleration is v / (v/COMFORT_BRAKE +
# T_FOLLOW), which fades from -2.2 m/s^2 at 20 m/s to -1.0 at 2 m/s: hard early, then a long crawl. The time gap is for reacting to a lead that might brake; a
# lead at rest cannot, so it shrinks as the lead's predicted speed falls. A lead moving at 5 m/s or more is unchanged.
STOPPED_LEAD_BP = [0.0, 5.0]  # m/s, the lead's predicted speed at each of the MPC's steps
STOPPED_T_FOLLOW = 0.9  # s, time gap kept against a lead at rest. With 0.5-0.7 it stops too close in stop-and-go


def get_stopped_lead_factor(v_lead):
  """1 for a lead at rest, 0 from 5 m/s up."""
  return np.interp(v_lead, STOPPED_LEAD_BP, [1.0, 0.0])


# ***** a lead that pulls away *****
PULL_AWAY_BP = [0.3, 1.5]  # m/s, lead's speed over the car's
PULL_AWAY_ROOM_BP = [-1.5, 0.5]  # m


def get_pull_away_factor(personality, v_rel, room=0.0):
  """Share kept of the costs on changing acceleration as the lead pulls away, so the car goes with it sooner. room: m the lead is further than the gap the
  car keeps. None of it closer than that: from a tight stop the car would run up on a lead that brakes again."""
  if personality == Personality.aggressive:
    keep = 0.25
  elif personality == Personality.standard:
    keep = 0.5
  else:
    keep = 1.0
  return 1.0 - (1.0 - keep) * float(np.interp(v_rel, PULL_AWAY_BP, [0.0, 1.0]) * np.interp(room, PULL_AWAY_ROOM_BP, [0.0, 1.0]))


# ***** slightly slower traffic on the highway *****
# The MPC compares stopping distances, so 67 mph behind 60 counts as 34 m short: it eases off 72 m back, with a gap of 40 m to settle at. Part of that
# difference is given back while the lead holds its speed and the closing is mild. It shrinks with the closing speed, so the gap the car settles at is the
# same, and it is gone within half a second of the lead braking.
PATIENCE_SPEED_BP = [20.0, 25.0]  # m/s, own speed: none, all
PATIENCE_CLOSING_BP = [4.0, 7.0]  # m/s: all, none
PATIENCE_LEAD_ACCEL_BP = [-0.5, -0.2]  # m/s^2: none, all
PATIENCE_MIN_PROB = 0.9
PATIENCE_MAX = 18.0  # m


def get_patience(personality, lead, v_ego):
  """m the lead may count as further away."""
  if personality == Personality.aggressive:
    share = 0.5
  elif personality == Personality.standard:
    share = 0.25
  else:
    return 0.0
  if not lead.present or lead.modelProb < PATIENCE_MIN_PROB or lead.vLead >= v_ego:
    return 0.0
  closing_distance = (v_ego**2 - lead.vLead**2) / (2 * COMFORT_BRAKE)
  gate = (np.interp(v_ego, PATIENCE_SPEED_BP, [0.0, 1.0]) * np.interp(v_ego - lead.vLead, PATIENCE_CLOSING_BP, [1.0, 0.0]) *
          np.interp(lead.aLeadK, PATIENCE_LEAD_ACCEL_BP, [0.0, 1.0]))
  return float(min(share * closing_distance, PATIENCE_MAX) * gate)


# ***** a lead that brakes *****
# It may go on to stop. In recorded drives a lead predicted to brake at 0.2-1.2 m/s^2 lost up to a third more speed over the next 2-4 s than the model said.
LEAD_BRAKE_BP = [-1.7, -1.2, -0.5, -0.2]  # m/s^2, the predicted acceleration: none, all, all, none
LEAD_BRAKE_EXTRA = 0.2  # m/s^2


def get_lead_brake_extra(personality, a_lead_traj):
  """m/s^2 to add to a lead's predicted acceleration, 0 or less."""
  if personality == Personality.relaxed:
    return np.zeros_like(a_lead_traj)
  return -LEAD_BRAKE_EXTRA * np.interp(a_lead_traj, LEAD_BRAKE_BP, [0.0, 1.0, 1.0, 0.0])
