"""Let go of the brakes a little as the car comes to rest.

A firm stop ends with the car still slowing at about 1 m/s^2 at 1.3 mph, and all of that disappears at once as the wheels stop: the nod at the end. The car's
own cruise control is down to 0.2-0.3 there. The request already falls toward the end, but the car answers it LAG later, by which time it stands.

Over the last few mph the braking is held to what brings the speed down smoothly to a light END_BRAKE, going by the speed the car will have when it answers.
That takes a few tens of centimeters more, so it is only done with room behind the lead to spare, and not when the planner wants to stop hard.

And it sees the stop through. Below 1.3 mph a light request holds the car no better than the converter's creep pushes it, so it can roll on for seconds, and
easing off makes that more likely. So behind a lead at rest, or with none and the planner asking to stop, the car keeps braking, a little more the longer it
takes, until it stands, the lead moves or the planner asks to go.
"""
import numpy as np
from openpilot.common.realtime import DT_MDL

MAX_SPEED = 2.2  # m/s
LAG = 0.45  # s from a request to the car's answer
END_BRAKE = 0.2  # m/s^2 as the wheels stop
BRAKE_PER_SPEED = 0.9  # m/s^2 per m/s
MIN_GAP_BP = [3.2, 3.7]  # m left to the lead at rest: no easing, all of it
# m left to a stop planned at a line with no lead (plan_brake.py): no easing, all of it. The soft end alone adds a foot or two at a red light
MIN_ROOM_BP = [-1.0, 0.0]
MIN_LEAD_PROB = 0.3  # low on purpose: a lead half seen still counts
HARD_BP = [-2.2, -1.7]  # m/s^2 the planner asks for: no easing, all of it
FINISH_SPEED = 0.6  # m/s
FINISH_GAP = [7.0, 8.0]  # m to a lead at rest: to begin, to go on
FINISH_LEAD_SPEED = [0.2, 0.4]  # m/s, a lead at rest (reads 0.17 at most): to begin, to go on. A crawling one is followed
FINISH_LEAD_PROB = 0.7
# A creeping lead dips under that now and then, and one such frame would stop the car 6 m behind a car that creeps on. So the lead has to read at rest for
# STILL_T first, or the room to be used up
STILL_T = 0.5  # s
STILL_GAP = 4.5  # m
# m/s, in place of FINISH_SPEED that near a lead at rest: closing up, a light request held 1.5-1.6 mph for 3-5 s, just above it, up to 3 m
NEAR_FINISH_SPEED = 0.8
FINISH_REQUEST = [-0.1, 0.2]  # m/s^2 asked for with no lead that near: to begin, to go on
FINISH_RATE = 0.3  # m/s^3
# m/s^2, the car's own: still slowing that much it gets there by itself. Braking harder all the same was the grab at the end of most stops
FINISH_SLOWING_BP = [-0.35, -0.15]  # none of FINISH_RATE, all of it
FINISH_MAX = 0.8  # m/s^2


def get_travel(v):
  """m the car rolls from v to rest while braking at END_BRAKE + BRAKE_PER_SPEED * v."""
  k = BRAKE_PER_SPEED
  return (v - END_BRAKE / k * np.log1p(k * v / END_BRAKE)) / k


def ease(leads, v_ego, a_ego, a_request, room=None):
  """a_request, or a weaker one while coming to rest."""
  if v_ego >= MAX_SPEED or a_request >= -END_BRAKE:
    return a_request
  v_then = max(v_ego + min(a_ego, 0.0) * LAG, 0.0)
  eased = -(END_BRAKE + BRAKE_PER_SPEED * v_then)
  if eased <= a_request:
    return a_request
  weight = float(np.interp(a_request, HARD_BP, [0.0, 1.0]))
  travel = (v_ego + v_then) / 2 * LAG + get_travel(v_then)
  if room is not None:
    weight = min(weight, float(np.interp(room - travel, MIN_ROOM_BP, [0.0, 1.0])))
  for lead in leads:
    if lead.present and lead.modelProb > MIN_LEAD_PROB:
      weight = min(weight, float(np.interp(lead.dRel - travel, MIN_GAP_BP, [0.0, 1.0])))
  return a_request + weight * (eased - a_request)


class SoftStop:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self):
    self.finish = 0.0
    self.still = 0.0  # s the lead has read at rest

  def should_finish(self, lead, v_ego, a_ego, a_request):
    going_on = self.finish > 0.0  # the request may then turn around: the MPC starts from what is asked here
    near = lead.present and lead.modelProb > FINISH_LEAD_PROB and lead.dRel < STILL_GAP and self.still >= STILL_T
    if v_ego >= (NEAR_FINISH_SPEED if near else FINISH_SPEED) or (a_request >= 0.0 and not going_on):
      return False
    if lead.present and lead.modelProb > FINISH_LEAD_PROB and lead.dRel < FINISH_GAP[going_on]:
      return lead.vLead < FINISH_LEAD_SPEED[going_on] and (going_on or self.still >= STILL_T or lead.dRel < STILL_GAP)
    return a_request < FINISH_REQUEST[going_on] and (a_ego < 0.0 or going_on)

  def update(self, leads, v_ego, a_ego, standstill, a_request, room=None):
    self.still = min(self.still + self.dt, STILL_T) if leads[0].present and leads[0].vLead < FINISH_LEAD_SPEED[0] else 0.0
    if not standstill and self.should_finish(leads[0], v_ego, a_ego, a_request):
      rate = FINISH_RATE * float(np.interp(a_ego, FINISH_SLOWING_BP, [0.0, 1.0]))
      self.finish = min(self.finish + rate * self.dt, FINISH_MAX) if self.finish > 0.0 else END_BRAKE
    else:
      self.finish = 0.0
    a_request = ease(leads, v_ego, a_ego, a_request, room)
    return min(a_request, -self.finish) if self.finish > 0.0 else a_request
