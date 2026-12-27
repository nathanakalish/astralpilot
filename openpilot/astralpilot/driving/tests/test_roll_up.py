from types import SimpleNamespace as NS

import numpy as np
from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from openpilot.common.parameterized import parameterized
from openpilot.common.realtime import DT_MDL
from openpilot.astralpilot.driving.roll_up import MAX_LIFT, RATE_ON, REST, RollUp, get_lift

AGGRESSIVE, RELAXED = log.LongitudinalPersonality.aggressive, log.LongitudinalPersonality.relaxed
NONE = NS(present=False)


def lead(d=9.0, v=0.5, a=0.0, prob=1.0):
  return NS(present=True, dRel=d, vLead=v, aLeadK=a, modelProb=prob)


def settle(*leads, v_ego=1.8, a_mpc=-0.6, personality=AGGRESSIVE):
  r = RollUp()
  for _ in range(40):
    out = r.update(personality, leads, v_ego, a_mpc)
  return out


class TestRollUp(OpenpilotTestCase):
  def test_a_lead_that_rolls_up_to_the_line(self):
    # recorded: 9 m behind it: the MPC asked for 0.7 at 3.7 mph
    assert settle(lead(9.0, 1.4, -0.6), NONE, v_ego=1.7, a_mpc=-0.72) == approx(-0.02, abs=0.03)

  def test_when_it_is_time_it_brakes(self):
    v = 2.0
    far, near = settle(lead(12.0, 0.0), NONE, v_ego=v), settle(lead(REST + 0.8 + 2.9, 0.0), NONE, v_ego=v, a_mpc=-0.9)
    assert far == 0.0
    assert -0.9 < near <= -0.55

  def test_never_more_braking_never_gas(self):
    for v in np.linspace(0.0, 8.0, 17):
      for d in np.linspace(1.0, 25.0, 25):
        for a in (-3.0, -1.0, -0.3, -0.05, 0.0, 0.7):
          out = settle(lead(d, 0.8), NONE, v_ego=v, a_mpc=a)
          assert a <= out <= max(a, 0.0)
          assert out - a <= MAX_LIFT + 1e-9

  def test_a_stop_that_needs_brakes_keeps_them(self):
    assert settle(lead(6.5, 0.0), NONE, v_ego=2.5, a_mpc=-1.5) == -1.5, "firm"
    assert settle(lead(9.0, 1.4, -2.0), NONE) == -0.6, "the lead is braking hard"
    assert settle(lead(9.0, 5.0), NONE) == -0.6, "following, not stopping"
    assert settle(lead(9.0, 0.5, prob=0.6), NONE) == -0.6, "hardly seen"
    assert settle(lead(14.0, 0.5), NONE, v_ego=7.0) == -0.6, "too fast"
    assert settle(lead(9.0, 0.5), lead(4.9, 0.5)) == -0.6, "the nearer of two counts"
    assert settle(NONE, NONE) == -0.6
    assert settle(lead(), NONE, personality=RELAXED) == -0.6
    assert settle(lead(float("nan")), NONE) == -0.6

  def test_it_stands_still_as_before(self):
    assert settle(lead(5.5, 0.0), NONE, v_ego=0.0, a_mpc=-0.1) == -0.1

  def test_the_end_of_a_stop_is_left_alone(self):
    for v in (0.1, 0.4, 0.7, 0.9):
      assert settle(lead(9.0, 0.0), v_ego=v, a_mpc=-0.5) == -0.5
    assert settle(lead(9.0, 1.4, -0.6), v_ego=1.7, a_mpc=-0.72) > -0.05

  def test_smooth_on_quick_off(self):
    r = RollUp()
    out = [r.update(AGGRESSIVE, (lead(), NONE), 1.8, -0.6) for _ in range(20)]
    assert max(np.diff(out)) <= RATE_ON * DT_MDL + 1e-9
    k = 0
    while r.update(AGGRESSIVE, (lead(6.0, 0.2, -2.5), NONE), 1.8, -0.6) > -0.6:
      k += 1
    assert k * DT_MDL <= 0.15

  @parameterized.expand([(v, b) for v in (0.0, 0.5, 1.0, 1.5) for b in (1.5, 3.0, 6.0)])
  def test_the_lead_stops_dead(self, v_lead, brake):
    """Even with the MPC silent until then, what is left stops the car behind it at an ordinary braking."""
    for d in np.arange(5.0, 14.0, 0.5):
      for v in np.arange(0.5, 4.5, 0.5):
        if get_lift(lead(d, v_lead), v, -0.7) <= 0.0:
          continue
        room = d + v_lead**2 / (2 * brake) - 0.6 * v
        assert v**2 / (2 * max(room - 2.5, 0.1)) < 1.5
