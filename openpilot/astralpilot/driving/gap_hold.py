"""One law for coming up on a car and staying behind it.

The MPC leaves most of its braking for the end: 40 m behind a car that brakes for a stop sign, closing at 6 mph, it asks for less than 0.6 m/s^2 for two
seconds. And behind a lead whose speed varies by 8 mph its gap swings between 22 and 62 m.

Here the gap decides how fast the car may close in on the lead: K_GAP per second of the distance left over the gap to keep, and further out no faster than
BRAKE takes out by then. Closing in faster than that is braked off, which starts early and fades as the gap is reached. Falling behind is made up at
CATCH_UP. The lead's own braking is added, and looked ahead: LEAD_AHEAD_T, and up to HEDGE_T longer when the car is closing in already. A lead that brakes is
still at it 3 s later in more than half of all cases, and guessing wrong costs a few meters of gap, not a hard stop.

That is for coming up on a car. While going along with it (get_follow_law), small differences count as well. When they didn't, the car copied the lead's speed
2.2 s late, and in traffic that swings between 35 and 50 mph the gap went from 0.8 to 1.7 s and back. Now it is 1.6 s late, and the gap
swings two thirds of that.

The law may ask for more braking than the MPC, up to MAX_BRAKE: it fills in the early part and leaves the hard end to the MPC. It may ask for less, or for
more speed, only by BAND and only in steady following with the gap not short.
"""
import numpy as np
from opendbc.car.subaru.impreza_2020.tuning import GasBrake
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

# 1/s: m/s of closing speed per m to go, by own speed. With the highway's at low speed the car would crawl up to a stopped one for ten seconds
K_GAP_BP = [5.0, 15.0]  # m/s
K_GAP_V = [0.5, 0.18]
K_SPEED = 0.35  # m/s^2 per m/s, for opening up and catching up
# m/s over that closing speed, and the braking for it in m/s^2: little for the small differences of every day, firm for the ones that need it
OVER_BP = [0.0, 1.0, 3.0]
OVER_V = [0.0, 0.35, 1.6]
BRAKE = 1.3  # m/s^2, comfortable braking further out
# Going along with a lead: about the gap to keep, about its speed, and it isn't braking hard. Without the margins further down. A higher FOLLOW_K_SPEED follows
# closer yet, but uses the brakes more often: with 0.6 a tenth of a second sooner, and a fifth more of them
FOLLOW_GAP_BP = [1.6, 2.1]  # the gap over the one to keep: all, none
FOLLOW_CLOSING_BP = [2.0, 4.0]  # m/s, own speed over the lead's
FOLLOW_LEAD_ACCEL_BP = [-1.2, -0.7]  # m/s^2, the lead's: none, all
FOLLOW_LEAD_SPEED_BP = [5.0, 8.0]  # m/s: none, all
FOLLOW_K_GAP = 0.25  # 1/s, as K_GAP
FOLLOW_K_SPEED = 0.5  # m/s^2 per m/s
FOLLOW_CATCH_UP = 2.0  # m/s
FOLLOW_LEAD_SHARE = 0.4  # of the lead's acceleration
# Then off the gas first. In dense traffic the car went onto its brakes two to three times a minute for what rolling takes care of as well: with this it is half
# of that, and the gap swings 5% more. Not when it is short, when the car closes in faster, or behind a lead that brakes
COAST_GAP_BP = [0.75, 0.9]  # the gap over the one to keep: none, all
COAST_CLOSING_BP = [1.5, 2.5]  # m/s, own speed over the lead's: all, none
COAST_LEAD_ACCEL_BP = [-0.6, -0.3]  # m/s^2, the lead's: none, all
COAST_SPEED_BP = [7.0, 10.0]  # m/s: none, all
COAST_MARGIN = 0.06  # m/s^2 over what the car slows by itself, where the brakes come on
CATCH_UP = 1.3  # m/s, how fast it makes up a long gap behind a steady lead where the MPC does not
FREE_ACCEL = 2.0  # m/s^2, while closing in slower than allowed: the MPC's own pace
FREE_BP = [0.5, 2.5]  # m/s slower: none, all of it
# m/s, how fast it opens up a short one. Without a limit, letting go of the gas close behind a car, or a car merging in, was answered with MAX_BRAKE
OPEN_UP = 1.0
CLOSING_MARGIN = 0.5  # m/s over the allowed closing speed that is let be: noise, and small differences the car would only copy
LEAD_BRAKE_MARGIN = 0.2  # m/s^2 of the lead's braking, the same
LEAD_AHEAD_T = 1.0  # s, the lead's braking is taken to go on this long
HEDGE_T = 4.0  # s longer when the car is closing in already
HEDGE_BP = [0.5, 2.0]  # m/s of closing speed: none, all
LEAD_SHARE = [0.8, 0.4]  # of the lead's acceleration taken over: braking, speeding up
MAX_BRAKE = 1.1  # m/s^2. With 1.5 it pushed, let go and pushed again on every third slowdown
# Further back a lead that touches its brakes may be off them again by the time it matters: no more than this
FAR_BP = [2.5, 3.5]  # s behind the lead: MAX_BRAKE, FAR_BRAKE
FAR_BRAKE = 0.7  # m/s^2
# Behind a lead at rest the time gap goes, and the law aims REST_GAP behind it: closer than the MPC (6 m) and stop_guard.py (4.5 m), which end the stop
REST_GAP = 3.5  # m
REST_GAP_T = 0.4  # s of own speed on top, on the way there
REST_LEAD_BP = [0.0, 5.0]  # m/s, the lead's speed: REST_GAP, the gap of the drive
BAND = 0.4  # m/s^2 above the MPC at most
SPEED_BP = [3.0, 7.0]  # m/s, own speed: none, all. Stop-and-go is the MPC's, stop_guard.py's and soft_stop.py's
GAP_BP = [1.0, 1.08]  # the gap over the one to keep: nothing above the MPC, all of BAND
LEAD_ACCEL_BP = [-0.4, -0.15]  # m/s^2: nothing above the MPC, all of BAND
CLOSING_BP = [0.6, 1.4]  # m/s, own speed over the lead's: all of BAND, nothing above the MPC
ABOVE_RATE = 1.0  # per s it comes back at. It goes at once
# m/s, own speed: all of BAND, none. On the highway it made the car swing more than the lead (1.16 times its swings, 1.00 without)
BAND_SPEED_BP = [24.5, 27.0]
REQUEST_BP = [-0.9, -0.5]  # m/s^2 the MPC asks for: nothing above it, all of BAND
PULL_SPEED_BP = [-0.5, 0.0]  # m/s, the lead's speed over the car's: the law, the MPC
PULL_GAP_BP = [0.92, 1.0]  # the gap over the one to keep: the law, the MPC
PULL_ACCEL_BP = [0.1, 0.4]  # m/s^2, the lead's: the law, the MPC
PROB_BP = [0.5, 0.8]  # the lead's probability: none, all
JERK_ON = 1.2  # m/s^3 the law's braking builds at
JERK_ON_HARD = 2.5  # m/s^3 with more than HARD_BP missing
HARD_BP = [0.8, 1.6]  # m/s^2 between what the law wants and what it asks: JERK_ON, JERK_ON_HARD
JERK_OFF = 2.0  # m/s^3
# Just after the driver's own gas the gap is one the driver chose, and it is given back slowly: letting go of the gas close behind a slightly slower car
# must not bring -1.1 m/s^2 within a second. For RELEASE_T the law asks for no more than RELEASE_BRAKE and builds at JERK_ON. The MPC's own braking stays,
# and so does all of the law when the lead brakes or is much slower
RELEASE_T = [6.0, 10.0]  # s since the driver let go: the limit, none
RELEASE_BRAKE = 0.7  # m/s^2
RELEASE_SPEED_BP = [15.0, 20.0]  # m/s, own speed: no limit, all of it
RELEASE_LEAD_BP = [-0.8, -0.4]  # m/s^2, the lead's acceleration: no limit, all of it
RELEASE_CLOSING_BP = [3.0, 5.0]  # m/s, own speed over the lead's: all of the limit, none
LEAD_RC = 0.4  # s, for the lead's speed, which jumps 0.2-0.5 m/s from frame to frame
ACCEL_RC = 0.4  # s, for its acceleration
# s, for its distance, carried along by the speeds meanwhile. The camera's distance wanders by 2-9% against them over seconds, 2-3 m at 60 mph,
# and holding the gap to that is hunting
DIST_RC = 1.0
MAX_LEAD_STEP = 3.0  # m from the smoothed distance, or 15% of it: another car


def get_closing_speed(room, v_ego):
  """m/s the car may close in at, with room m to go to the gap it keeps. Negative: too close, open up."""
  k = float(np.interp(v_ego, K_GAP_BP, K_GAP_V))
  room_linear = BRAKE / k**2
  if room <= room_linear:
    return max(k * room, -OPEN_UP)
  return float(np.sqrt((k * room_linear)**2 + 2 * BRAKE * (room - room_linear)))


def get_follow_share(d_rel, v_lead, a_lead, v_ego, target_gap):
  """1 while the car goes along with the lead, 0 while it comes up on it."""
  return float(np.interp(d_rel / max(target_gap, 1.0), FOLLOW_GAP_BP, [1.0, 0.0]) * np.interp(v_ego - v_lead, FOLLOW_CLOSING_BP, [1.0, 0.0]) *
               np.interp(a_lead, FOLLOW_LEAD_ACCEL_BP, [0.0, 1.0]) * np.interp(v_lead, FOLLOW_LEAD_SPEED_BP, [0.0, 1.0]))


def get_follow_law(d_rel, v_lead, a_lead, v_ego, target_gap):
  """m/s^2 to go along with a lead."""
  closing = float(np.clip(FOLLOW_K_GAP * (d_rel - target_gap), -OPEN_UP, FOLLOW_CATCH_UP))
  return FOLLOW_K_SPEED * (closing - (v_ego - v_lead)) + FOLLOW_LEAD_SHARE * a_lead


def get_coast_share(d_rel, v_lead, a_lead, v_ego, target_gap):
  """1 where letting go of the gas is enough for now."""
  return float(np.interp(d_rel / max(target_gap, 1.0), COAST_GAP_BP, [0.0, 1.0]) * np.interp(v_ego - v_lead, COAST_CLOSING_BP, [1.0, 0.0]) *
               np.interp(a_lead, COAST_LEAD_ACCEL_BP, [0.0, 1.0]) * np.interp(v_ego, COAST_SPEED_BP, [0.0, 1.0]))


def get_law(d_rel, v_lead, a_lead, v_ego, target_gap):
  """m/s^2 the law asks for, -MAX_BRAKE at least."""
  share = get_follow_share(d_rel, v_lead, a_lead, v_ego, target_gap)
  accel = 0.0
  if share < 1.0:
    accel += (1.0 - share) * get_approach_law(d_rel, v_lead, a_lead, v_ego, target_gap)
  if share > 0.0:
    accel += share * get_follow_law(d_rel, v_lead, a_lead, v_ego, target_gap)
  coast = float(np.interp(v_ego, GasBrake.COAST_BP, GasBrake.COAST_V)) + COAST_MARGIN
  if accel < coast:
    accel += get_coast_share(d_rel, v_lead, a_lead, v_ego, target_gap) * (coast - accel)
  return max(accel, -MAX_BRAKE)


def get_approach_law(d_rel, v_lead, a_lead, v_ego, target_gap):
  """m/s^2 to come up on a lead, -MAX_BRAKE at least."""
  rest = float(np.interp(v_lead, REST_LEAD_BP, [1.0, 0.0]))
  room = d_rel - (target_gap + rest * (min(REST_GAP + REST_GAP_T * v_ego, target_gap) - target_gap))
  if a_lead < 0.0:
    a_lead = min(a_lead + LEAD_BRAKE_MARGIN, 0.0)
  ahead = LEAD_AHEAD_T + HEDGE_T * float(np.interp(v_ego - v_lead, HEDGE_BP, [0.0, 1.0]))
  closing = v_ego - max(v_lead + min(a_lead, 0.0) * ahead, 0.0)
  allowed = get_closing_speed(room, v_ego)
  if closing > allowed:
    accel = -float(np.interp(closing - allowed - CLOSING_MARGIN, OVER_BP, OVER_V))
  else:
    # nothing to say against the MPC's own pace up to there, less so as the lead slows
    free = float(np.interp(allowed - closing, FREE_BP, [0.0, FREE_ACCEL]) * np.interp(a_lead, [-0.3, 0.0], [0.0, 1.0]))
    accel = max(K_SPEED * (min(allowed, CATCH_UP) - closing), free)
  brake = float(np.interp(d_rel / max(v_ego, 1.0), FAR_BP, [MAX_BRAKE, FAR_BRAKE]))
  return max(accel + LEAD_SHARE[a_lead > 0.0] * a_lead, -brake)


class SmoothLead:
  """A lead's distance, speed and acceleration without the frame-to-frame noise."""
  def __init__(self, dt):
    self.dt = dt
    self.d_rel: float | None = None
    self.v_lead = 0.0
    self.a_lead = 0.0

  def update(self, lead, v_ego):
    """True with a lead to go by."""
    if not lead.present or not np.isfinite([lead.dRel, lead.vLead, lead.aLeadK]).all():
      self.d_rel = None
      return False
    if self.d_rel is not None:
      self.d_rel += (self.v_lead - v_ego) * self.dt
    if self.d_rel is None or abs(lead.dRel - self.d_rel) > max(MAX_LEAD_STEP, 0.15 * lead.dRel):
      self.d_rel, self.v_lead, self.a_lead = lead.dRel, lead.vLead, lead.aLeadK
    self.d_rel += (lead.dRel - self.d_rel) * self.dt / (DIST_RC + self.dt)
    self.v_lead += (lead.vLead - self.v_lead) * self.dt / (LEAD_RC + self.dt)
    self.a_lead += (lead.aLeadK - self.a_lead) * self.dt / (ACCEL_RC + self.dt)
    return True


def get_share(personality):
  if personality == log.LongitudinalPersonality.relaxed:
    return 0.0  # comma's own behavior
  return 1.0


def get_release_limit(t, v_ego, v_lead, a_lead):
  """0 to 1, how much of the limit on the law's braking counts t s after the driver let go of the gas."""
  return float(np.interp(t, RELEASE_T, [1.0, 0.0]) * np.interp(v_ego, RELEASE_SPEED_BP, [0.0, 1.0]) * np.interp(a_lead, RELEASE_LEAD_BP, [0.0, 1.0]) *
               np.interp(v_ego - v_lead, RELEASE_CLOSING_BP, [1.0, 0.0]))


class GapHold:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self):
    self.t = 0.0  # s since the driver had the speed
    self.leads = (SmoothLead(self.dt), SmoothLead(self.dt))
    self.offset = 0.0  # m/s^2 this stands off the MPC's request
    self.above = 0.0  # 0 to 1, how much of BAND may be used now

  def is_new_car(self, leads, v_ego):
    """A car nearer than the one followed so far, or the first one, some time after the driver let go."""
    was = [smooth.d_rel + (smooth.v_lead - v_ego) * self.dt for smooth in self.leads if smooth.d_rel is not None]
    now = [lead.dRel for lead in leads if lead.present and lead.modelProb > PROB_BP[0]]
    return self.t > 0.2 and len(now) > 0 and (len(was) == 0 or min(now) < min(was) - max(MAX_LEAD_STEP, 0.15 * min(now)))

  def update(self, personality, leads, v_ego, target_gap, a_mpc):
    """The MPC's request, or the law's. leads: radarState's leadOne and leadTwo."""
    weight = get_share(personality) * float(np.interp(v_ego, SPEED_BP, [0.0, 1.0]))
    band = float(np.interp(v_ego, BAND_SPEED_BP, [1.0, 0.0]))
    if self.is_new_car(leads, v_ego):
      self.t = RELEASE_T[1]  # it merged in: not a gap the driver chose
    self.t = min(self.t + self.dt, RELEASE_T[1])
    wanted, above, limit = a_mpc + BAND, 0.0, 1.0
    for i, (smooth, lead) in enumerate(zip(self.leads, leads, strict=True)):
      if not smooth.update(lead, v_ego) or smooth.d_rel is None:
        continue
      share = weight * float(np.interp(lead.modelProb, PROB_BP, [0.0, 1.0]))
      law = get_law(smooth.d_rel, smooth.v_lead, smooth.a_lead, v_ego, target_gap)
      # the faster of the two readings of the lead's braking and slowness ends the limit
      lim = get_release_limit(self.t, v_ego, min(smooth.v_lead, lead.vLead), min(smooth.a_lead, lead.aLeadK))
      law = max(law, -(MAX_BRAKE + lim * (RELEASE_BRAKE - MAX_BRAKE)))
      limit = min(limit, lim)
      # a lead that pulls away with the gap already long: the MPC's own pace. The smoothed lead lags it
      pull = float(np.interp(lead.vLead - v_ego, PULL_SPEED_BP, [0.0, 1.0]) * np.interp(lead.dRel / max(target_gap, 1.0), PULL_GAP_BP, [0.0, 1.0]) *
                   np.interp(lead.aLeadK, PULL_ACCEL_BP, [0.0, 1.0]))
      law += pull * max(a_mpc - law, 0.0)
      wanted = min(wanted, a_mpc + share * (law - a_mpc))
      steady = band * share * float(np.interp(smooth.d_rel / max(target_gap, 1.0), GAP_BP, [0.0, 1.0]) * np.interp(a_mpc, REQUEST_BP, [0.0, 1.0]) *
                             np.interp(min(smooth.a_lead, lead.aLeadK), LEAD_ACCEL_BP, [0.0, 1.0]) *
                             np.interp(v_ego - min(smooth.v_lead, lead.vLead), CLOSING_BP, [1.0, 0.0]))
      above = steady if i == 0 else min(above, steady)
    above = self.above = min(above, self.above + ABOVE_RATE * self.dt)  # its gates go by the raw lead, which jumps from frame to frame
    wanted = min(wanted, a_mpc + BAND * above)
    # the braking the law adds builds and goes gradually; it never takes the request below the lower of the two
    missing = a_mpc + self.offset - wanted
    down = float(np.interp(missing, HARD_BP, [JERK_ON, JERK_ON_HARD - limit * (JERK_ON_HARD - JERK_ON)]))
    request = a_mpc + float(np.clip(wanted - a_mpc, self.offset - down * self.dt, self.offset + JERK_OFF * self.dt))
    request = max(min(request, a_mpc + BAND * above), min(a_mpc, wanted))
    self.offset = request - a_mpc
    return request
