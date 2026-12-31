from types import SimpleNamespace

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from openpilot.astralpilot.driving.lead_follow import FADE_BP, MAX_GAP, PULL_BP, lead_follow_allowance

P = log.LongitudinalPersonality


def lead(d_rel=30.0, v_lead=20.0, prob=0.9, present=True, a_lead=0.0):
  return SimpleNamespace(present=present, dRel=d_rel, vLead=v_lead, modelProb=prob, aLeadK=a_lead)


class TestLeadFollow(OpenpilotTestCase):
  def test_full_allowance_while_following(self):
    easing = PULL_BP[0]  # the model
    assert lead_follow_allowance(P.aggressive, lead(), 20.0, easing, False, 0.0, 0.0) == 0.4
    assert lead_follow_allowance(P.standard, lead(), 20.0, easing, False, 0.0, 0.0) == 0.25

  def test_more_behind_one_that_speeds_up(self):
    # recorded: from 35 to 46 mph in 7 s, the model asking for 0.3 to 0.4
    assert lead_follow_allowance(P.aggressive, lead(v_lead=21.5), 20.0, 0.35, False, 0.0, 0.0) == approx(1.0)
    assert lead_follow_allowance(P.standard, lead(v_lead=21.5), 20.0, 0.35, False, 0.0, 0.0) == approx(0.6)
    assert lead_follow_allowance(P.relaxed, lead(v_lead=21.5), 20.0, 0.35, False, 0.0, 0.0) == 0.0
    # a yellow light that the lead still makes, and closing in on it
    assert lead_follow_allowance(P.aggressive, lead(v_lead=21.5), 20.0, -0.1, False, 0.0, 0.0) == 0.4
    assert lead_follow_allowance(P.aggressive, lead(v_lead=18.0), 20.0, 0.35, False, 0.0, 0.0) == 0.0

  def test_relaxed_is_commas(self):
    assert lead_follow_allowance(P.relaxed, lead(), 20.0, 0.0, False, 0.0, 0.0) == 0.0

  def test_capnp_enum_personality(self):
    sd = log.SelfdriveState.new_message()
    sd.personality = P.aggressive
    assert lead_follow_allowance(sd.personality, lead(), 20.0, -0.1, False, 0.0, 0.0) == 0.4

  def test_fades_as_the_model_brakes(self):
    lo, hi = FADE_BP
    assert lead_follow_allowance(P.aggressive, lead(), 20.0, hi, False, 0.0, 0.0) == 0.4
    assert abs(lead_follow_allowance(P.aggressive, lead(), 20.0, (lo + hi) / 2, False, 0.0, 0.0) - 0.2) < 1e-6
    assert lead_follow_allowance(P.aggressive, lead(), 20.0, lo, False, 0.0, 0.0) == 0.0
    assert lead_follow_allowance(P.aggressive, lead(), 20.0, -2.0, False, 0.0, 0.0) == 0.0

  def test_never_against_a_stop_or_a_curve(self):
    assert lead_follow_allowance(P.aggressive, lead(), 20.0, 0.0, True, 0.0, 0.0) == 0.0
    assert lead_follow_allowance(P.aggressive, lead(), 20.0, 0.0, False, -0.3, 0.0) == 0.0

  def test_only_with_a_followed_lead(self):
    assert lead_follow_allowance(P.aggressive, lead(present=False), 20.0, 0.0, False, 0.0, 0.0) == 0.0
    assert lead_follow_allowance(P.aggressive, lead(prob=0.3), 20.0, 0.0, False, 0.0, 0.0) == 0.0
    assert lead_follow_allowance(P.aggressive, lead(d_rel=MAX_GAP * 20.0 + 1), 20.0, 0.0, False, 0.0, 0.0) == 0.0

  def test_not_toward_a_slow_lead_at_speed(self):
    assert lead_follow_allowance(P.aggressive, lead(v_lead=2.0), 20.0, 0.0, False, 0.0, 0.0) == 0.0

  def crawl(self, d_rel, v_lead, v, a=-0.4, personality=P.aggressive, prob=0.99, a_lead=0.0, stop=False, angle=0.0):
    return lead_follow_allowance(personality, lead(d_rel, v_lead, prob, a_lead=a_lead), v, a, stop, 0.0, angle)

  def test_stop_and_go_closes_up(self):
    assert self.crawl(7.0, 0.0, 1.0) == 0.6  # rolling up to a standing car the model would stop 7 m behind
    assert self.crawl(12.0, 1.5, 1.2, a=0.0) == 0.6  # recorded: the lead 12 m ahead at 3 mph, the model asking for nothing
    assert self.crawl(7.0, 0.0, 1.0, personality=P.standard) == 0.3
    assert self.crawl(7.0, 0.0, 1.0, personality=P.relaxed) == 0.0

  def test_stop_and_go_keeps_its_distance(self):
    assert self.crawl(3.9, 0.0, 0.5) == 0.0  # there
    assert self.crawl(6.0, 0.0, 2.5) == 0.0  # it takes 1.5 m/s^2 to stop there as it is
    assert self.crawl(5.6, 2.0, 2.0) == 0.0  # that much behind a moving one
    assert self.crawl(12.0, 0.0, 1.0) == 0.0  # there may be a crossing in between
    assert self.crawl(7.0, 0.0, 1.0, a=-1.2) == 0.0  # the model means it
    assert self.crawl(7.0, 1.0, 1.0, a_lead=-0.6) == 0.0
    assert self.crawl(7.0, 0.0, 1.0, prob=0.8) == 0.0
    assert self.crawl(7.0, 0.0, 1.0, stop=True) == 0.0

  def test_stop_and_go_leaves_the_models_braking_alone(self):
    # it may be for a stop sign, a red light or a person, with the lead rolling on
    for d_rel in (10.0, 13.0, 16.0):
      for v_lead in (1.5, 2.5):
        assert self.crawl(d_rel, v_lead, 2.0, a=-0.4) == 0.0
    assert self.crawl(9.0, 0.0, 1.0, a=-0.4) == 0.0
    assert self.crawl(7.5, 1.5, 1.5, a=-0.4) == 0.0  # near, but rolling

  def test_stop_and_go_not_with_the_wheel_turned(self):
    assert self.crawl(7.0, 0.0, 1.0, angle=-90.0) == 0.0
    assert self.crawl(7.0, 0.0, 1.0, angle=45.0) == approx(0.3)

  def test_stop_and_go_comes_to_rest_in_place(self):
    # on the allowance alone, the model asking for whatever stops the car 7 m back: never nearer than the point the need is reckoned to
    v, d = 2.0, 12.0
    for _ in range(1200):
      a = self.crawl(d, 0.0, v)
      need = v**2 / (2 * max(d - 3.9, 0.1))
      v = max(v + (0.3 if a > 0.3 else -max(need, 0.3)) * 0.05, 0.0)
      d -= v * 0.05
    assert v == approx(0.0, abs=0.05) and d > 3.7

  def test_none_while_closing_in(self):
    # recorded: 35 mph behind a lead at 28; the model asked for -0.43 and the car did -0.14
    assert lead_follow_allowance(P.aggressive, lead(d_rel=36.2, v_lead=12.7), 15.8, -0.43, False, 0.0, 0.0) == 0.0
    assert 0.0 < lead_follow_allowance(P.aggressive, lead(v_lead=19.0), 20.0, 0.0, False, 0.0, 0.0) < 0.4
