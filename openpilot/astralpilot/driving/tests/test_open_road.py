from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.astralpilot.driving.open_road import GO_T, OPEN_GAP, DriverGo, OpenRoad, get_open_road_target

P = log.LongitudinalPersonality


def model(v=20.0, v_end=None, should_stop=False, curvature=0.0, empty=False, leads=()):
  v_end = v if v_end is None else v_end
  return NS(action=NS(shouldStop=should_stop, desiredCurvature=curvature),
            velocity=NS(x=[] if empty else [v + (v_end - v) * i / 32 for i in range(33)]), leadsV3=list(leads))


def lead(present=False, d_rel=0.0, prob=0.9, v_lead=30.0):
  return NS(present=present, dRel=d_rel, modelProb=prob, vLead=v_lead)


def target(pers=P.aggressive, m=None, ld=None, v=20.0, a=0.0, curve=0.0):
  return get_open_road_target(pers, m or model(v), ld or lead(), v, a, curve)


class TestOpenRoad(OpenpilotTestCase):
  def test_steady_plan_on_an_open_road(self):
    assert target() == 0.8
    assert target(P.standard) == 0.5

  def test_relaxed_is_commas(self):
    assert target(P.relaxed) == 0.0

  def test_capnp_enum_personality(self):
    sd = log.SelfdriveState.new_message()
    sd.personality = P.aggressive
    assert target(sd.personality) == 0.8

  def test_gone_when_the_plan_slows_down(self):
    assert target(m=model(v_end=17.5)) == 0.0
    assert target(m=model(v_end=0.0)) == 0.0
    assert 0.0 < target(m=model(v_end=18.2)) < 0.8

  def test_gone_when_the_model_asks_to_slow(self):
    assert target(a=-0.15) == 0.0
    assert target(a=-1.5) == 0.0

  def test_never_against_a_stop_a_curve_or_an_empty_plan(self):
    assert target(m=model(should_stop=True)) == 0.0
    assert target(curve=-0.3) == 0.0
    assert target(m=model(curvature=2.0 / 20.0**2)) == 0.0
    assert target(m=model(empty=True)) == 0.0

  def test_a_near_lead_is_not_an_open_road(self):
    assert target(ld=lead(True, OPEN_GAP * 20.0 - 1)) == 0.0
    assert target(ld=lead(True, OPEN_GAP * 20.0 + 1)) == 0.8
    assert target(ld=lead(True, 30.0, prob=0.2)) == 0.8

  def test_slower_traffic_in_view_ends_it(self):
    # recorded: 42 mph, traffic at 28 mph 95 m ahead, the model at -0.2
    assert target(ld=lead(True, 95.0, prob=0.95, v_lead=12.5), v=18.8, m=model(18.8), a=-0.2) == 0.0
    assert target(ld=lead(True, 120.0, prob=0.55, v_lead=14.5), v=18.2, m=model(18.2)) == 0.0
    assert target(m=model(leads=[NS(prob=0.4, v=[15.0])])) == 0.0
    assert target(m=model(leads=[NS(prob=0.4, v=[20.0]), NS(prob=0.1, v=[5.0])])) == 0.8

  def test_none_at_a_crawl(self):
    assert target(v=4.0) == 0.0

  def test_comes_in_slowly_and_leaves_fast(self):
    o = OpenRoad(0.05)
    for _ in range(20):
      o.update(P.aggressive, model(), lead(), 20.0, 0.0, 0.0)
    assert o.allowance == approx(0.5)
    for _ in range(20):
      o.update(P.aggressive, model(), lead(), 20.0, 0.0, 0.0)
    assert o.allowance == approx(0.8)
    for _ in range(11):
      o.update(P.aggressive, model(should_stop=True), lead(), 20.0, 0.0, 0.0)
    assert o.allowance == 0.0
    o.update(P.aggressive, model(), lead(), 20.0, 0.0, 0.0)
    o.reset()
    assert o.allowance == 0.0


class TestDriverGo(OpenpilotTestCase):
  """RES at 17 mph with 35 set, coasting after a corner: the model takes the coasting for a slowdown, and the car would wait for seconds"""

  @staticmethod
  def off(v_cruise=16.0):
    go = DriverGo()
    go.update(False, v_cruise, 8.0)
    return go

  def test_for_a_moment_after_switching_on(self):
    go = self.off()
    on = [go.update(True, 16.0, 8.0) for _ in range(round(2 * GO_T / DT_MDL))]
    assert on[0] and sum(on) == approx(GO_T / DT_MDL, abs=1)
    assert not on[-1]

  def test_raised_but_not_lowered(self):
    go = self.off()
    for _ in range(200):
      go.update(True, 16.0, 8.0)
    assert go.update(True, 18.2, 8.0)
    assert not go.update(True, 16.0, 8.0)
    assert not go.update(True, 16.0, 8.0)

  def test_the_speed_limit_is_not_the_driver(self):
    """limit_cruise.py changed the set speed"""
    go = self.off()
    for _ in range(200):
      go.update(True, 16.0, 8.0)
    assert not go.update(True, 25.0, 8.0, by_map=True) and not go.update(True, 25.0, 8.0, by_map=True)
    assert go.update(True, 27.2, 8.0), "and then a tap"
    assert go.update(True, 18.0, 8.0, by_map=True), "a lower limit doesn't end what the driver has begun"

  def test_not_near_the_set_speed_nor_off(self):
    assert not self.off().update(True, 9.0, 8.0)
    assert not self.off().update(False, 16.0, 8.0)

  def test_not_when_started_with_cruise_on(self):
    go = DriverGo()
    assert not any(go.update(True, 16.0, 8.0) for _ in range(10))

  def test_the_models_coasting_is_not_waited_for(self):
    args = (P.aggressive, model(8.0, v_end=4.4), lead(), 8.0, -0.19, 0.0)
    assert get_open_road_target(*args) == 0.0
    assert get_open_road_target(*args, go=True) == 0.8

  def test_everything_else_still_counts(self):
    def with_go(m=None, ld=None, a=0.0, curve=0.0, pers=P.aggressive):
      return get_open_road_target(pers, m or model(8.0), ld or lead(), 8.0, a, curve, go=True)
    assert with_go() == 0.8
    assert with_go(a=-0.45) == 0.0
    assert get_open_road_target(P.aggressive, model(13.0, v_end=5.0), lead(), 13.0, 0.0, 0.0, go=True) == 0.0  # a stop it has planned already
    assert with_go(m=model(8.0, should_stop=True)) == 0.0
    assert with_go(ld=lead(True, 20.0, v_lead=8.0)) == 0.0
    assert with_go(m=model(8.0, curvature=0.04)) == 0.0
    assert with_go(curve=-0.5) == 0.0
    assert with_go(pers=P.relaxed) == 0.0

  def test_comes_on_faster(self):
    quick, slow = OpenRoad(), OpenRoad()
    for _ in range(4):
      quick.update(P.aggressive, model(10.0), lead(), 10.0, 0.0, 0.0, go=True)
      slow.update(P.aggressive, model(10.0), lead(), 10.0, 0.0, 0.0)
    assert quick.allowance == approx(3 * slow.allowance)
