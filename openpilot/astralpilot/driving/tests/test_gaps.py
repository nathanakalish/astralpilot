from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

from openpilot.astralpilot.driving import gaps
from openpilot.astralpilot.driving.gaps import CRAWL_REST, CRAWL_TRIM, LEAD_BRAKE_EXTRA, PATIENCE_MAX, Personality, get_crawl_share, get_crawl_trim, \
                                                get_distance_trim, get_lead_brake_extra, get_patience, get_pull_away_factor, get_stopped_lead_factor, \
                                                get_t_follow, get_target_gap
from openpilot.astralpilot.driving.mpc import LongitudinalMpc
from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib import long_mpc
from openpilot.selfdrive.modeld.constants import ModelConstants

AGGRESSIVE, STANDARD, RELAXED = Personality.aggressive, Personality.standard, Personality.relaxed


def lead(d_rel=30.0, v_lead=0.0, a_lead=0.0, prob=0.99, present=True):
  return NS(present=present, dRel=d_rel, vLead=v_lead, aLeadK=a_lead, aLeadTau=1.5, modelProb=prob)


NONE = lead(0.0, prob=0.0, present=False)


class TestGap(OpenpilotTestCase):
  def test_relaxed_is_commas(self):
    for v in np.linspace(0.0, 40.0, 41):
      assert get_t_follow(RELAXED, v) == long_mpc.get_T_FOLLOW(RELAXED) and get_distance_trim(RELAXED, v) == 0.0
    assert get_pull_away_factor(RELAXED, 3.0, 5.0) == 1.0

  def test_never_longer_than_commas(self):
    for v in np.linspace(0.0, 40.0, 41):
      for p in (AGGRESSIVE, STANDARD):
        assert get_target_gap(p, v) <= long_mpc.get_T_FOLLOW(p) * v + long_mpc.STOP_DISTANCE + 1e-9
      assert get_target_gap(AGGRESSIVE, v) <= get_target_gap(STANDARD, v) <= get_target_gap(RELAXED, v)

  def test_standard_is_commas_on_the_highway(self):
    for v in (25.0, 30.0, 40.0):
      assert get_target_gap(STANDARD, v) == approx(get_target_gap(RELAXED, v))

  def test_grows_with_the_speed(self):
    for p in (AGGRESSIVE, STANDARD, RELAXED):
      assert np.all(np.diff([get_target_gap(p, v) for v in np.linspace(0.0, 40.0, 161)]) > 0.0)

  def test_all_of_it_at_a_standstill(self):
    for p in (AGGRESSIVE, STANDARD, RELAXED):
      assert get_target_gap(p, 0.0) == long_mpc.STOP_DISTANCE

  def test_capnp_enum(self):
    from openpilot.cereal import log
    ss = log.SelfdriveState.new_message(personality=AGGRESSIVE).as_reader()
    assert get_t_follow(ss.personality, 10.0) == get_t_follow(AGGRESSIVE, 10.0) and get_distance_trim(ss.personality, 20.0) > 0.0

  def test_unknown_personality(self):
    with self.assertRaises(NotImplementedError):
      get_t_follow(7, 10.0)

  def test_pull_away(self):
    assert get_pull_away_factor(AGGRESSIVE, 0.0, 5.0) == 1.0 and get_pull_away_factor(AGGRESSIVE, 2.0, 5.0) == 0.25
    assert get_pull_away_factor(AGGRESSIVE, 2.0, -2.0) == 1.0, "not from a tight stop"

  def test_a_lead_at_rest(self):
    assert list(get_stopped_lead_factor(np.array([0.0, 2.5, 5.0, 30.0]))) == [1.0, 0.5, 0.0, 0.0]


class TestCrawl(OpenpilotTestCase):
  def test_with_room_to_spare(self):
    assert get_crawl_share(lead(7.0), 1.0) == 1.0
    assert get_crawl_share(lead(8.0, 2.0), 2.0) == 1.0

  def test_never_in_a_firm_or_close_stop(self):
    for v in np.linspace(0.0, 6.0, 25):
      for d in np.linspace(1.0, 20.0, 39):
        share = get_crawl_share(lead(d), v)
        assert 0.0 <= share <= 1.0
        if share > 0.0:
          assert d > CRAWL_REST and v**2 / (2 * (d - CRAWL_REST)) < 0.8
    assert get_crawl_share(lead(7.0, 1.0, a_lead=-0.6), 1.0) == 0.0
    assert get_crawl_share(lead(7.0, prob=0.8), 1.0) == 0.0
    assert get_crawl_share(lead(30.0), 6.0) == 0.0

  def test_a_lead_rolling_back(self):
    assert get_crawl_share(lead(7.0, -0.3), 1.0) == get_crawl_share(lead(7.0), 1.0)

  def test_trim(self):
    assert get_crawl_trim(AGGRESSIVE, [lead(7.0)], 1.0) == CRAWL_TRIM
    assert get_crawl_trim(STANDARD, [lead(7.0)], 1.0) == get_crawl_trim(RELAXED, [lead(7.0)], 1.0) == get_crawl_trim(AGGRESSIVE, [], 1.0) == 0.0
    assert get_crawl_trim(AGGRESSIVE, [lead(7.0), lead(4.0)], 1.0) == approx(CRAWL_TRIM * get_crawl_share(lead(4.0), 1.0)), "the nearer one counts"


class TestPatience(OpenpilotTestCase):
  def test_slightly_slower_traffic(self):
    # 67 mph behind 60
    assert 10.0 < get_patience(AGGRESSIVE, lead(v_lead=26.8), 29.9) <= PATIENCE_MAX
    assert 0.0 < get_patience(STANDARD, lead(v_lead=26.8), 29.9) < get_patience(AGGRESSIVE, lead(v_lead=26.8), 29.9)
    assert get_patience(RELAXED, lead(v_lead=26.8), 29.9) == 0.0

  def test_same_gap_once_the_speeds_match(self):
    assert get_patience(AGGRESSIVE, lead(v_lead=29.9), 29.9) == 0.0
    assert get_patience(AGGRESSIVE, lead(v_lead=29.6), 29.9) < 2.0

  def test_none_when_it_matters(self):
    assert get_patience(AGGRESSIVE, lead(v_lead=26.8, a_lead=-0.5), 29.9) == 0.0  # braking
    assert get_patience(AGGRESSIVE, lead(v_lead=20.0), 29.9) == 0.0  # closing fast
    assert get_patience(AGGRESSIVE, lead(v_lead=26.8, prob=0.8), 29.9) == 0.0
    assert get_patience(AGGRESSIVE, lead(v_lead=26.8, present=False), 29.9) == 0.0
    assert get_patience(AGGRESSIVE, lead(v_lead=15.0), 18.0) == 0.0  # not a highway


def ask(a_lead, personality=AGGRESSIVE, d_rel=30.0, v=18.0, v_lead=17.0, two=NONE, mpc=None, frames=20):
  """The first second's acceleration of the MPC's plan behind a lead at a_lead."""
  mpc = mpc or LongitudinalMpc()
  model = NS(leadsV3=[NS(a=np.full(len(ModelConstants.LEAD_T_IDXS), a_lead))] * 2)
  for _ in range(frames):
    kw = {"v_rel": v_lead - v, "gap": d_rel, "v_ego": v} if isinstance(mpc, LongitudinalMpc) else {}
    mpc.set_weights(True, personality=personality, **kw)
    mpc.set_cur_state(v, 0.0)
    mpc.update(model, NS(leadOne=lead(d_rel, v_lead, a_lead, 1.0), leadTwo=two), personality=personality)
  return float(np.interp(1.0, long_mpc.T_IDXS[:5], mpc.a_solution[:5]))


class TestLeadBrake(OpenpilotTestCase):
  def test_only_in_between(self):
    a = np.array([-4.0, -1.7, -1.0, -0.5, -0.2, 0.0, 1.0])
    np.testing.assert_allclose(get_lead_brake_extra(AGGRESSIVE, a), [0.0, 0.0, -LEAD_BRAKE_EXTRA, -LEAD_BRAKE_EXTRA, 0.0, 0.0, 0.0])
    assert (get_lead_brake_extra(RELAXED, np.linspace(-3.0, 1.0, 50)) == 0.0).all()

  def test_harder_predicted_stays_harder(self):
    a = np.linspace(-4.0, 1.0, 1001)
    assert (np.diff(a + get_lead_brake_extra(AGGRESSIVE, a)) > 0.0).all()

  def test_brakes_sooner_behind_a_braking_lead(self):
    new = {a: ask(a) for a in (-1.0, -0.6, 0.0, 0.5)}
    with mock.patch.object(gaps, "LEAD_BRAKE_EXTRA", 0.0):
      old = {a: ask(a) for a in new}
    assert new[-1.0] < old[-1.0] - 0.03 and new[-0.6] < old[-0.6] - 0.03
    assert abs(new[0.0] - old[0.0]) < 1e-3 and abs(new[0.5] - old[0.5]) < 1e-3


class TestMpc(OpenpilotTestCase):
  def test_relaxed_is_commas(self):
    # but for a lead at rest, where the time gap shrinks for everybody
    for a_lead, d_rel, v, v_lead in ((0.0, 40.0, 18.0, 17.0), (-0.3, 60.0, 28.0, 26.0), (0.5, 20.0, 10.0, 11.0)):
      ours = ask(a_lead, RELAXED, d_rel, v, v_lead)
      theirs = ask(a_lead, RELAXED, d_rel, v, v_lead, mpc=long_mpc.LongitudinalMpc())
      assert ours == approx(theirs, abs=0.02), (ours, theirs)

  def test_a_failed_solve_is_known(self):
    mpc = LongitudinalMpc()
    ask(0.0, mpc=mpc)
    mpc.patience = 5.0
    with mock.patch.object(mpc, "solver", wraps=mpc.solver) as solver:
      solver.solve.side_effect = lambda: 4
      mpc.run()
    assert mpc.failed and mpc.patience == 0.0 and not mpc.v_solution.any()
    ask(0.0, mpc=mpc)
    assert not mpc.failed

  def test_every_gap_rule_counts(self):
    """Each scene with and without one of them, so that none gets lost in mpc.py without anybody noticing. The scenes: lead, m; own speed; the lead's"""
    for name, nothing, at_least, scene in (
        ("get_distance_trim", lambda *_: 0.0, 0.02, {"d_rel": 28.0, "v": 20.0, "v_lead": 20.0}),
        ("get_crawl_trim", lambda *_: 0.0, 0.05, {"d_rel": 8.0, "v": 2.0, "v_lead": 1.5}),
        ("get_patience", lambda *_: 0.0, 0.05, {"d_rel": 65.0, "v": 29.9, "v_lead": 26.8}),
        ("get_pull_away_factor", lambda *_: 1.0, 0.05, {"d_rel": 14.0, "v": 3.0, "v_lead": 5.0}),
        ("get_stopped_lead_factor", lambda v: 0.0 * v, 0.05, {"personality": STANDARD, "d_rel": 40.0, "v": 13.4, "v_lead": 0.0})):
      with_it = ask(0.0, frames=30, **scene)
      with mock.patch.object(gaps, name, nothing):
        without = ask(0.0, frames=30, **scene)
      assert with_it > without + at_least, (name, with_it, without)

  def test_the_second_lead(self):
    assert ask(0.0, d_rel=60.0, v=25.0, v_lead=25.0, two=lead(20.0, 20.0)) < ask(0.0, d_rel=60.0, v=25.0, v_lead=25.0) - 0.5
