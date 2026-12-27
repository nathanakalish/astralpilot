from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.astralpilot.driving.early_brake import MAX_EXTRA, EarlyBrake, get_extra_brake


def lead(d_rel, v_lead, a_lead, prob=0.99, present=True):
  return NS(present=present, dRel=d_rel, vLead=v_lead, aLeadK=a_lead, modelProb=prob)


class TestEarlyBrake(OpenpilotTestCase):
  def test_a_late_stop(self):
    # recorded: 32 mph, 35 m behind a lead at 27 mph braking at -1.85; the planner asked for -1.16
    assert 0.2 < get_extra_brake(lead(34.9, 12.1, -1.85), 14.3, -1.16) <= MAX_EXTRA

  def test_only_for_a_lead_braking_to_a_stop(self):
    assert get_extra_brake(lead(30.0, 25.0, -1.0), 26.0, -0.5) == 0.0  # 25 s from a stop
    assert get_extra_brake(lead(20.0, 8.0, -0.3), 12.0, -0.5) == 0.0  # hardly braking
    assert get_extra_brake(lead(20.0, 8.0, 1.0), 12.0, 0.5) == 0.0
    assert get_extra_brake(lead(68.0, 11.5, -1.1), 17.0, -0.55) == 0.0  # 4 s back: there is time
    assert get_extra_brake(lead(20.0, 8.0, -2.0, prob=0.5), 12.0, -0.5) == 0.0
    assert get_extra_brake(lead(20.0, 8.0, -2.0, present=False), 12.0, -0.5) == 0.0
    assert get_extra_brake(lead(6.0, 1.0, -1.0), 3.0, -0.5) == 0.0  # stop_guard.py's

  def test_another_late_stop(self):
    # recorded: 27 mph, 20 m behind a lead at 26 mph braking at -1.1, 11 s from a stop; -0.5 asked, -2.3 seconds later
    assert get_extra_brake(lead(19.8, 11.4, -1.1), 11.8, -0.5) > 0.2

  def test_nothing_when_the_planner_already_does_it(self):
    assert get_extra_brake(lead(60.0, 10.0, -1.5), 12.0, -1.5) == 0.0

  def test_never_weaker_and_bounded(self):
    early = EarlyBrake(0.05)
    for a in (-0.2, -1.0, 0.8, -3.5):
      early.reset()
      for _ in range(100):
        out = early.update(lead(20.0, 9.0, -2.0), 14.0, a)
        assert a - MAX_EXTRA - 1e-9 <= out <= a

  def test_ramps(self):
    early = EarlyBrake(0.05)
    assert early.update(lead(20.0, 9.0, -2.0), 14.0, -0.5) == approx(-0.55)
    for _ in range(20):
      early.update(lead(20.0, 9.0, -2.0), 14.0, -0.5)
    assert early.extra == approx(MAX_EXTRA)
    assert early.update(lead(20.0, 9.0, 0.5), 14.0, -0.5) == approx(-0.5 - MAX_EXTRA + 0.05)
