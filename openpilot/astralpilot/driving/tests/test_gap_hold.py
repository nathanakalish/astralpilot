from types import SimpleNamespace as NS

import numpy as np
from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from opendbc.car.subaru.impreza_2020.tuning import GasBrake
from openpilot.astralpilot.driving.gap_hold import BAND, BRAKE, MAX_BRAKE, RELEASE_BRAKE, RELEASE_T, GapHold, SmoothLead, \
                                                        get_closing_speed, get_follow_law, get_law, get_release_limit
from openpilot.astralpilot.driving.gaps import get_target_gap

AGGRESSIVE = log.LongitudinalPersonality.aggressive
RELAXED = log.LongitudinalPersonality.relaxed
DT = 0.05


def lead(d_rel, v_lead, a_lead=0.0, prob=0.99, present=True):
  return NS(present=present, dRel=d_rel, vLead=v_lead, aLeadK=a_lead, modelProb=prob)


NONE = lead(0.0, 0.0, present=False)


def settle(leads, v, a_mpc=0.0, personality=AGGRESSIVE, n=100):
  hold, gap = GapHold(DT), get_target_gap(personality, v)
  for _ in range(n):
    out = hold.update(personality, leads, v, gap, a_mpc)
  return out


def approach(v, v_lead, d_rel, seconds=60.0, lag=0.45):
  """Come up on a lead at a steady speed on the law alone, through the car's delay. Returns speed, acceleration and distance over time."""
  hold, asked, a, log_ = GapHold(DT), [0.0] * round(lag / DT), 0.0, []
  for _ in range(round(seconds / DT)):
    asked.append(min(hold.update(AGGRESSIVE, (lead(d_rel, v_lead), NONE), v, get_target_gap(AGGRESSIVE, v), 0.0), 0.5))
    a += (asked[-1 - round(lag / DT)] - a) * DT / 0.2
    v += a * DT
    d_rel += (v_lead - v) * DT
    log_.append((v, a, d_rel))
  return np.array(log_).T


class TestGapHold(OpenpilotTestCase):
  def test_closing_speed(self):
    for v in (5.0, 10.0, 25.0):
      assert get_closing_speed(0.0, v) == 0.0 and get_closing_speed(-5.0, v) < 0.0
      room = np.linspace(0.0, 200.0, 400)
      speed = np.array([get_closing_speed(r, v) for r in room])
      assert np.all(np.diff(speed) > 0.0)
      assert np.all(speed[1:] * np.diff(speed) / np.diff(room) < BRAKE * 1.05)  # what holding to it takes in braking

  def test_the_stop_sign(self):
    # recorded: 35 mph, 36 m behind a lead at 28 mph with its brake lights on; -0.14 was asked for
    assert get_law(36.2, 12.7, -0.57, 15.8, get_target_gap(AGGRESSIVE, 15.8)) < -0.7

  def test_quiet_when_all_is_well(self):
    for v in (10.0, 20.0, 28.0):
      gap = get_target_gap(AGGRESSIVE, v)
      assert abs(settle((lead(gap, v), NONE), v)) < 0.02
      assert -0.25 < settle((lead(gap, v - 0.3, -0.1), NONE), v) < -0.1  # small differences take a little less gas, and no brakes
      assert settle((lead(3.0 * gap, v - 3.0), NONE), v) >= 0.0  # far off: it waits there

  def test_goes_along_with_the_lead(self):
    """In traffic that swings by 11 mph every half a minute, as recorded, through the camera's and the car's delay"""
    hold, v, a, x, asked = GapHold(DT), 19.0, 0.0, 0.0, [0.0] * 6
    t = np.arange(0.0, 150.0, DT)
    v_lead = 19.0 + 2.5 * np.sin(2 * np.pi * t / 28.0)
    x_lead = get_target_gap(AGGRESSIVE, 19.0) + np.cumsum(v_lead) * DT
    log_ = []
    for i in range(len(t)):
      j = max(i - 10, 1)
      seen = lead(x_lead[i] - x, float(v_lead[j]), float(v_lead[j] - v_lead[j - 1]) / DT)
      asked.append(hold.update(AGGRESSIVE, (seen, NONE), v, get_target_gap(AGGRESSIVE, v), 1.0))
      a += (asked[-7] - a) * DT / 0.35
      v += a * DT
      x += v * DT
      log_.append((v, x_lead[i] - x, get_target_gap(AGGRESSIVE, v)))
    v, gap, target = np.array(log_)[len(t) // 2:].T
    assert np.abs(gap - target).max() < 3.5, "m"
    assert np.ptp(v) < 1.05 * np.ptp(v_lead), "it doesn't swing more than the lead"

  def test_off_the_gas_first(self):
    for v in (15.0, 20.0, 30.0):
      gap, coast = get_target_gap(AGGRESSIVE, v), float(np.interp(v, GasBrake.COAST_BP, GasBrake.COAST_V))
      wanted = get_follow_law(0.9 * gap, v - 1.4, -0.3, v, gap)
      assert wanted < coast - 0.1, "it would be the brakes"
      assert coast < get_law(0.9 * gap, v - 1.4, -0.3, v, gap) < coast + 0.1
      assert get_law(0.75 * gap, v - 1.4, -0.3, v, gap) == max(get_follow_law(0.75 * gap, v - 1.4, -0.3, v, gap), -MAX_BRAKE), "close"
      assert get_law(0.9 * gap, v - 2.5, -0.3, v, gap) < coast - 0.2, "coming up on it"
      assert get_law(0.9 * gap, v - 1.4, -0.7, v, gap) < coast - 0.2, "it brakes"

  def test_free_to_catch_up(self):
    # 100 m behind a lead 4 mph slower or as fast: the MPC's own pace, not held to CATCH_UP
    for v_lead in (18.0, 20.0):
      assert settle((lead(100.0, v_lead), NONE), 20.0, 0.8) >= 0.8

  def test_opens_a_short_gap_gently(self):
    # recorded: off the gas 15 m behind a car at the same speed, the MPC asked for -0.4; and a car merging in, a little faster
    assert settle((lead(15.0, 26.0), NONE), 26.0, -0.4) > -0.6
    assert settle((lead(14.0, 30.0), NONE), 29.0, -0.1) > -0.3

  def test_starts_keep_the_mpcs_pace(self):
    # behind a lead pulling away with the gap already long
    for v in (4.0, 6.0, 9.0):
      gap = get_target_gap(AGGRESSIVE, v)
      hold = GapHold(DT)
      for i in range(40):
        out = hold.update(AGGRESSIVE, (lead(1.15 * gap, v + 0.4 + 0.3 * i * DT, 0.6), NONE), v, gap, 1.3)
      assert out >= 1.3

  def test_easy_on_a_far_lead(self):
    assert settle((lead(80.0, 20.0, -2.0), NONE), 20.0, n=40) > -0.75

  def test_an_approach_is_a_bell(self):
    for v, v_lead in ((26.0, 20.0), (20.0, 12.0), (15.0, 9.0)):
      _, accel, gap = approach(v, v_lead, 120.0)
      brake = np.maximum(-accel, 0.0)
      on = np.flatnonzero(brake > 0.1)
      share = np.cumsum(brake[on[0]:on[-1] + 1]) / brake[on[0]:on[-1] + 1].sum()
      assert np.argmax(share > 0.5) / len(share) < 0.5, (v, v_lead)  # half of it done before half the time
      assert brake.max() < MAX_BRAKE + 0.05
      assert gap.min() > 0.8 * get_target_gap(AGGRESSIVE, v_lead), (v, v_lead, gap.min())  # CLOSING_MARGIN lets it sit a little closer

  def test_holds_the_gap_from_both_sides(self):
    for start in (0.8, 1.6):
      gap = get_target_gap(AGGRESSIVE, 25.0)
      speed, _, dist = approach(25.0, 25.0, start * gap)
      assert dist[-1] == approx(gap, rel=0.12)
      assert abs(speed[-1] - 25.0) < 0.1

  def test_never_weaker_than_the_mpc_when_it_matters(self):
    for a_mpc in (-0.5, -2.0, -3.5):
      for ld in (lead(20.0, 20.0, -1.0), lead(20.0, 20.0), lead(60.0, 15.0, -0.5), NONE):
        hold = GapHold(DT)
        for _ in range(5):
          assert hold.update(AGGRESSIVE, (ld, NONE), 25.0, get_target_gap(AGGRESSIVE, 25.0), a_mpc) <= a_mpc + 1e-9

  def test_never_weaker_coming_up_on_a_stopped_car(self):
    # 67 mph and 120 m to go: the law stops at MAX_BRAKE, the MPC knows it takes more
    for v, d in ((30.0, 120.0), (20.0, 60.0), (12.0, 30.0)):
      assert settle((lead(d, 0.0), NONE), v, -2.2) <= -2.2

  def test_bounds(self):
    rng = np.random.default_rng(0)
    hold = GapHold(DT)
    for _ in range(3000):
      a_mpc = rng.uniform(-3.5, 2.0)
      leads = [lead(rng.uniform(3.0, 120.0), rng.uniform(0.0, 35.0), rng.uniform(-4.0, 2.0), rng.uniform(), rng.uniform() < 0.8) for _ in range(2)]
      out = hold.update(AGGRESSIVE, leads, rng.uniform(0.0, 35.0), rng.uniform(5.0, 45.0), a_mpc)
      assert min(a_mpc, -MAX_BRAKE) - 1e-9 <= out <= a_mpc + BAND + 1e-9

  def test_leaves_starts_and_open_roads_alone(self):
    hold = GapHold(DT)
    for a_mpc in (0.0, 1.5, 2.0, -0.4, 2.0):
      assert hold.update(AGGRESSIVE, (NONE, NONE), 20.0, 30.0, a_mpc) == a_mpc
      assert hold.update(AGGRESSIVE, (lead(5.0, 3.0, 1.0), NONE), 1.0, 5.0, a_mpc) == a_mpc

  def test_relaxed_is_commas(self):
    assert settle((lead(30.0, 15.0, -1.0), NONE), 25.0, -0.3, RELAXED) == approx(-0.3)

  def test_not_short_behind_a_lead_at_rest(self):
    # 11 mph, 12 m to go to a stopped car: the MPC's own stop ends about 4 m behind it, and this does not end it sooner
    assert settle((lead(16.0, 0.0), NONE), 5.0, -0.8) == approx(-0.8, abs=0.25)

  def test_the_nearer_trouble_counts(self):
    far, cut_in = lead(60.0, 25.0), lead(18.0, 20.0)
    assert settle((far, cut_in), 25.0) < settle((far, NONE), 25.0) - 0.5

  def test_noise_in_the_lead(self):
    hold, rng, out = GapHold(DT), np.random.default_rng(1), []
    gap = get_target_gap(AGGRESSIVE, 27.0)
    for _ in range(600):
      out.append(hold.update(AGGRESSIVE, (lead(gap + rng.normal(0.0, 0.5), 27.0 + rng.normal(0.0, 0.25), rng.normal(0.0, 0.1)), NONE), 27.0, gap, 0.0))
    assert np.percentile(np.abs(np.diff(out)), 95) < 0.03 and min(out) > -0.15

  def test_room_above_the_mpc_comes_back_slowly(self):
    hold, gap, out = GapHold(DT), get_target_gap(AGGRESSIVE, 30.0), []
    for i in range(200):
      out.append(hold.update(AGGRESSIVE, (lead(1.4 * gap, 29.1 + 0.4 * (-1) ** i), NONE), 30.0, gap, -0.1))
    assert np.abs(np.diff(out[20:])).max() < 0.1

  def test_smooth_lead(self):
    smooth = SmoothLead(DT)
    assert not smooth.update(NONE, 27.0) and not smooth.update(lead(30.0, float("nan")), 27.0)
    d = 40.0
    for _ in range(80):
      d -= 3.0 * DT
      assert smooth.update(lead(d, 24.0), 27.0)
    assert smooth.d_rel == approx(d, abs=0.1)
    smooth.update(lead(15.0, 20.0, -1.0), 27.0)  # another car
    assert (smooth.d_rel, smooth.v_lead, smooth.a_lead) == approx((15.0, 20.0, -1.0))

  def test_gives_a_short_gap_back_gently_after_the_gas(self):
    # recorded: gas let go at 71 mph, 36 m behind a car at 65
    v, gap = 31.7, get_target_gap(AGGRESSIVE, 31.7)
    hold = GapHold(DT)
    asked = [hold.update(AGGRESSIVE, (lead(36.0, 29.4), NONE), v, gap, 0.0) for _ in range(round(12.0 / DT))]
    assert min(asked[:round(RELEASE_T[0] / DT)]) == approx(-RELEASE_BRAKE)
    assert min(np.diff(asked[:round(RELEASE_T[0] / DT)])) > -1.3 * DT
    assert min(asked) == approx(-MAX_BRAKE)  # still that near and closing in after it
    # the MPC's own braking stays
    assert GapHold(DT).update(AGGRESSIVE, (lead(36.0, 29.4), NONE), v, gap, -2.0) <= -2.0

  def test_all_of_it_after_the_gas_when_it_matters(self):
    assert get_release_limit(0.0, 30.0, 28.0, 0.0) == 1.0
    assert get_release_limit(RELEASE_T[1], 30.0, 28.0, 0.0) == 0.0
    assert get_release_limit(0.0, 30.0, 28.0, -0.8) == 0.0  # it brakes
    assert get_release_limit(0.0, 30.0, 25.0, 0.0) == 0.0  # it is much slower
    assert get_release_limit(0.0, 15.0, 14.0, 0.0) == 0.0  # city speeds

  def test_no_room_above_the_mpc_on_the_highway(self):
    # a long gap behind a steady lead
    for v, room in ((20.0, BAND), (27.0, 0.0), (31.0, 0.0)):
      gap = get_target_gap(AGGRESSIVE, v)
      assert settle((lead(1.3 * gap, v), NONE), v, a_mpc=-0.1) == approx(-0.1 + room, abs=0.02)

  def test_a_car_that_merges_in_ends_the_limit(self):
    v, gap, hold = 31.7, get_target_gap(AGGRESSIVE, 31.7), GapHold(DT)
    for i in range(60):
      out = hold.update(AGGRESSIVE, (lead(36.0, 29.4), lead(18.0, 29.4) if i >= 20 else NONE), v, gap, 0.0)
    assert get_release_limit(hold.t, v, 29.4, 0.0) == 0.0 and out == approx(-MAX_BRAKE)

  def test_the_same_car_keeps_it(self):
    rng, v, gap, hold = np.random.default_rng(0), 31.7, get_target_gap(AGGRESSIVE, 31.7), GapHold(DT)
    for _ in range(100):
      out = hold.update(AGGRESSIVE, (lead(36.0 + 0.5 * rng.normal(), 29.4 + 0.2 * rng.normal()), NONE), v, gap, 0.0)
      assert out > -0.75
    assert get_release_limit(hold.t, v, 29.4, 0.0) == 1.0
