import itertools
import math
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

from openpilot.cereal import messaging
from opendbc.car.structs import car
from openpilot.astralpilot.driving import planner as planner_module
from openpilot.astralpilot.driving.gaps import Personality, get_target_gap
from openpilot.astralpilot.driving.planner import BAD_FRAMES, LongitudinalPlanner, get_cruise_accel
from openpilot.common.constants import CV
from openpilot.common.parameterized import parameterized
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib import longitudinal_planner as commas
from openpilot.selfdrive.controls.lib.curve_speed import MAX_ACCEL_OFFSET
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.test.longitudinal_maneuvers import maneuver as maneuvers
from openpilot.selfdrive.test.longitudinal_maneuvers.test_longitudinal import create_adv_maneuvers, create_maneuvers

SERVICES = ('carState', 'controlsState', 'vehicleParameters', 'radarState', 'modelV2', 'selfdriveState')
NAN = float('nan')
PERSONALITIES = (Personality.aggressive, Personality.standard, Personality.relaxed)


class SubMaster(dict):
  """The messages of one frame. bad: numbers to put in place of the right ones"""
  def __init__(self, bad=None, v_ego=15.0, v_cruise=20.0, lead_d=40.0, v_lead=14.0, desired_accel=0.2, force_decel=False, personality=Personality.aggressive,
               stop=False, state=LongCtrlState.pid, enabled=True, plan=None, yaw_rate=0.0, blinkers=(False, False)):
    """lead_d None: no car ahead. plan: the speeds of the model's plan, steady without"""
    msgs = {s: messaging.new_message(s, valid=True) for s in SERVICES}
    bad = bad or {}
    m, times = msgs['modelV2'].modelV2, np.array(ModelConstants.T_IDXS)
    if lead_d is not None:
      for lead in m.init('leadsV3', 2):
        lead.prob, lead.t = 0.99, [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
        lead.x, lead.v, lead.a = [lead_d + v_lead * t for t in lead.t], [v_lead] * 6, [0.0] * 6
    else:
      m.init('leadsV3', 2)
    speeds = np.full(len(times), v_ego) if plan is None else np.array(plan(times))
    m.velocity.x = speeds.tolist()
    m.position.x = [bad['plan']] * len(times) if 'plan' in bad else np.r_[0.0, np.cumsum((speeds[1:] + speeds[:-1]) / 2 * np.diff(times))].tolist()
    m.position.t = m.velocity.t = times.tolist()
    m.orientationRate.z = [yaw_rate] * len(times)
    m.action.desiredAcceleration, m.action.shouldStop = bad.get('desired_accel', desired_accel), stop
    r = msgs['radarState'].radarState.leadOne
    if lead_d is not None:
      r.present, r.modelProb = True, 0.99
      r.dRel, r.vLead, r.aLeadK = bad.get('d', lead_d), bad.get('v_lead', v_lead), bad.get('a_lead', 0.0)
    c = msgs['carState'].carState
    c.vEgo, c.aEgo, c.vCruise = v_ego, bad.get('a_ego', 0.0), float(bad.get('v_cruise', v_cruise) * CV.MS_TO_KPH)
    c.leftBlinker, c.rightBlinker = blinkers
    msgs['controlsState'].controlsState.longControlState, msgs['controlsState'].controlsState.forceDecel = state, force_decel
    msgs['selfdriveState'].selfdriveState.enabled, msgs['selfdriveState'].selfdriveState.personality = enabled, personality
    super().__init__({s: getattr(msg.as_reader(), s) for s, msg in msgs.items()})
    self.logMonoTime = dict.fromkeys(SERVICES, 0)
    self.checks = True

  def all_checks(self):
    return self.checks


def make_planner(cls=LongitudinalPlanner):
  return cls(car.CarParams.new_message(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.3), init_v=15.0)


class FailOnce:
  def __init__(self, solver):
    self.solver, self.left = solver, 1

  def __getattr__(self, name):
    return getattr(self.solver, name)

  def solve(self):
    status = self.solver.solve()
    self.left -= 1
    return 4 if self.left == 0 else status


def all_finite(planner) -> bool:
  numbers = [kept for _, kept in planner.helpers()] + [planner.a_cruise, planner.a_mpc_start, planner.follow_allowance, planner.v_desired_filter.x,
                                                       planner.mpc.patience, planner.mpc.crawl, planner.last_request, planner.output_a_target]
  return bool(np.isfinite(numbers).all())


INPUTS = ('desired_accel', 'd', 'v_lead', 'a_lead', 'a_ego', 'plan', 'v_cruise')


class TestBadNumbers(OpenpilotTestCase):
  """One bad number (NaN) in an input neither gets out of the planner nor stays in"""

  @parameterized.expand(list(itertools.product(INPUTS, (1, 5))))
  def test_does_not_stay(self, what, frames):
    planner, clean = make_planner(), make_planner()
    for k in range(140):
      planner.update(SubMaster({what: NAN} if 40 <= k < 40 + frames else None))
      clean.update(SubMaster())
      assert math.isfinite(planner.output_a_target), "nor get out"
    assert all_finite(planner)
    assert abs(planner.output_a_target - clean.output_a_target) < 0.05
    for _ in range(60):  # and the set speed still limits it
      planner.update(SubMaster(v_cruise=10.0, desired_accel=1.5, lead_d=120.0, v_lead=30.0))
    assert planner.output_a_target < -0.3

  @parameterized.expand((*INPUTS, 'solve'))
  def test_does_not_let_go_of_the_brakes(self, what):
    """Closing on a stopped car with stop_guard.py at full: one bad frame, and the braking is back within a few"""
    planner, clean = make_planner(), make_planner()
    kw = {'v_ego': 6.0, 'lead_d': 11.0, 'v_lead': 0.01, 'desired_accel': -0.8}
    for k in range(100):
      if k == 60 and what == 'solve':
        planner.mpc.solver = FailOnce(planner.mpc.solver)
      planner.update(SubMaster({what: NAN} if k == 60 else None, **kw))
      clean.update(SubMaster(**kw))
      if k >= 60:
        assert planner.output_a_target < clean.output_a_target + 0.3, (k, planner.output_a_target, clean.output_a_target)
    assert all_finite(planner)

  @parameterized.expand((*INPUTS, 'solve'))
  def test_nothing_stays_bad(self, what):
    planner, clean = make_planner(), make_planner()
    kw = {'v_ego': 14.0, 'lead_d': 24.0, 'v_lead': 12.0, 'desired_accel': -0.8}
    for k in range(140):
      if k == 60 and what == 'solve':
        planner.mpc.solver = FailOnce(planner.mpc.solver)
      planner.update(SubMaster({'a_lead': -1.5} | ({what: NAN} if k == 60 else {}), **kw))
      clean.update(SubMaster({'a_lead': -1.5}, **kw))
    assert all_finite(planner) and abs(planner.output_a_target - clean.output_a_target) < 0.05

  def test_the_cruise_law(self):
    for a_cruise, a_target in ((NAN, 0.0), (NAN, NAN), (0.0, NAN)):
      assert get_cruise_accel(15.0, 15.0, a_cruise, a_target, DT_MDL, -0.5, 0.0) == 0.0

  def test_the_driver_is_told_when_it_lasts(self):
    planner, valid, asked = make_planner(), [], []
    for k in range(100):
      sm = SubMaster({'desired_accel': NAN} if 20 <= k < 60 else None, desired_accel=-0.6)
      planner.update(sm)
      sent = {}
      planner.publish(sm, NS(send=sent.__setitem__))
      valid.append(sent['longitudinalPlan'].valid)
      asked.append(planner.output_a_target)
    assert valid == [not 20 + BAD_FRAMES - 1 <= k < 60 + BAD_FRAMES for k in range(100)]
    assert max(asked[20:60]) < asked[19] + 0.01, "while it lasts the request only falls"
    assert min(asked[20:60]) > asked[19] - 0.1, "and nothing adds to its own braking"
    sm.checks = False
    planner.publish(sm, NS(send=sent.__setitem__))
    assert not sent['longitudinalPlan'].valid

  @parameterized.expand([2, 4, 10])
  def test_the_driver_is_told_when_they_come_and_go(self, good_every):
    planner = make_planner()
    for k in range(60):
      planner.update(SubMaster({'d': NAN} if k >= 20 and k % good_every else None))
    assert sum(planner.bad_frames) >= BAD_FRAMES

  def test_only_the_first_lead_bad(self):
    planner = make_planner()
    for k in range(80):
      sm = SubMaster(v_ego=6.0, lead_d=11.0, v_lead=0.01, desired_accel=-0.8)
      two = messaging.new_message('radarState').radarState
      for lead, d in ((two.leadOne, NAN if k >= 40 else 11.0), (two.leadTwo, 11.5)):
        lead.present, lead.modelProb, lead.dRel, lead.vLead = True, 0.99, d, 0.01
      sm['radarState'] = two.as_reader()
      planner.update(sm)
    assert planner.output_a_target < -3.0


class TestPlanner(OpenpilotTestCase):
  def test_the_cruise_law_is_commas(self):
    rng = np.random.default_rng(0)
    for _ in range(2000):
      v_cruise, v_ego, a_cruise, a_target, a_min = rng.uniform(0, 40), rng.uniform(0, 40), rng.uniform(-3, 2), rng.uniform(-3, 2), rng.choice([-0.5, -1.2])
      assert get_cruise_accel(v_cruise, v_ego, a_cruise, a_target, DT_MDL, a_min, 0.0) == \
             commas.get_cruise_accel(v_cruise, v_ego, a_cruise, a_target, DT_MDL, a_min)

  def test_starts_over_when_the_driver_has_the_speed(self):
    for kw in ({'state': LongCtrlState.off}, {'bad': {'v_cruise': 255 * CV.KPH_TO_MS}}):
      planner = make_planner()
      for _ in range(60):
        planner.update(SubMaster(v_ego=14.0, lead_d=20.0, v_lead=10.0, desired_accel=-1.0))
      assert planner.gap_hold.offset != 0.0 or planner.early_brake.extra or planner.output_a_target < -0.5
      a_ego = {'a_ego': -0.7}
      planner.update(SubMaster(**({'bad': a_ego | kw['bad']} if 'bad' in kw else {'bad': a_ego} | kw), v_ego=14.0, lead_d=100.0, v_lead=14.0))
      assert planner.output_a_target > -1.0 and planner.stop_guard.brake < 0.1 and abs(planner.v_desired_filter.x - 14.0) < 0.1

  def test_nothing_is_left_from_before_the_driver_had_the_speed(self):
    """Braking built up behind a lead must not come back with the next engagement"""
    planner, fresh = make_planner(), make_planner()
    for _ in range(60):
      planner.update(SubMaster({'a_lead': -2.0}, v_ego=12.0, lead_d=16.0, v_lead=8.0, desired_accel=-1.0))
    assert planner.early_brake.extra > 0.3
    for helper, name in (("gap_hold", "offset"), ("stop_guard", "brake"), ("plan_brake", "extra"), ("roll_up", "lift"), ("soft_stop", "finish"),
                         ("open_road", "allowance"), ("launch", "allowance"), ("curve_speed", "accel_offset")):
      setattr(getattr(planner, helper), name, 0.4)
    planner.follow_allowance = 0.4
    off = {'state': LongCtrlState.off, 'v_ego': 12.0, 'lead_d': 60.0, 'v_lead': 12.0}
    for p in (planner, fresh):
      p.update(SubMaster(**off))
    for (helper, kept), (_, new) in zip(planner.helpers(), fresh.helpers(), strict=True):
      assert abs(kept - new) < 1e-6, (type(helper), kept, new)
    for _ in range(20):
      for p in (planner, fresh):
        p.update(SubMaster(v_ego=12.0, lead_d=60.0, v_lead=12.0))
      assert abs(planner.output_a_target - fresh.output_a_target) < 0.02

  def test_slows_down_when_the_driver_does_not_answer(self):
    planner = make_planner()
    for _ in range(80):
      planner.update(SubMaster(v_ego=20.0, v_cruise=25.0, lead_d=None, force_decel=True))
    assert abs(planner.output_a_target - commas.A_FORCE_DECEL_MIN) < 0.01

  def test_no_going_for_a_driver_who_does_not_answer(self):
    planner = make_planner()
    planner.update(SubMaster(v_ego=20.0, v_cruise=25.0, lead_d=None))
    with mock.patch.object(planner.open_road, "update", wraps=planner.open_road.update) as update:
      for force in (False, True):
        planner.update(SubMaster(v_ego=20.0, v_cruise=30.0 if force else 28.0, lead_d=None, force_decel=force))
        assert update.call_args.args[-1] is not force

  def test_the_crash_warning(self):
    planner = make_planner()
    planner.mpc.update = lambda *_, **__: setattr(planner.mpc, "crash_cnt", 3)
    planner.update(SubMaster())
    assert planner.fcw
    sm = SubMaster(v_ego=0.0)
    CS = sm['carState'].as_builder()
    CS.standstill = True
    sm['carState'] = CS.as_reader()
    planner.update(sm)
    assert not planner.fcw

  def test_slows_down_for_a_curve(self):
    planner = make_planner()
    for _ in range(60):
      planner.update(SubMaster(v_ego=20.0, v_cruise=20.0, lead_d=None, desired_accel=-0.5, yaw_rate=0.2))  # 4 m/s^2 sideways
    assert abs(planner.output_a_target + 0.5 + MAX_ACCEL_OFFSET) < 0.01

  def test_the_mpc_goes_on_from_before_the_soft_end(self):
    planner = make_planner()
    for _ in range(60):
      planner.update(SubMaster(v_ego=0.7, lead_d=60.0, v_lead=0.0, desired_accel=-1.4))
    assert planner.a_mpc_start < planner.output_a_target - 0.1

  def test_a_stop_isnt_let_go_for_one_plan(self):
    planner, held = make_planner(), []
    for stop in (True, True, False, True, False, False, False):
      planner.update(SubMaster(stop=stop))
      held.append(planner.output_should_stop)
    assert held == [True, True, True, True, True, False, False]

  def test_no_soft_end_when_the_driver_does_not_answer(self):
    asked = {}
    for force in (False, True):
      planner = make_planner()
      for _ in range(60):
        planner.update(SubMaster(v_ego=0.7, lead_d=60.0, v_lead=0.0, desired_accel=-1.4, force_decel=force))
      asked[force] = planner.output_a_target
    assert asked[True] < asked[False] - 0.1

  def test_never_past_the_limits(self):
    rng = np.random.default_rng(1)
    planner = make_planner()
    for _ in range(400):
      planner.update(SubMaster(v_ego=rng.uniform(0, 35), lead_d=rng.uniform(2, 120), v_lead=rng.uniform(0, 35), desired_accel=rng.uniform(-6, 4),
                               v_cruise=rng.uniform(2, 40), personality=PERSONALITIES[rng.integers(3)]))
      assert -3.5 <= planner.output_a_target <= 2.0


def stops_in(v_ego, distance):
  """A plan that brakes evenly to a stop"""
  brake = v_ego**2 / (2 * distance)
  return lambda t: np.maximum(v_ego - brake * t, 0.0)


class TestEveryHelperCounts(OpenpilotTestCase):
  """Each scene with and without one of them, so that none gets lost in planner.py without anybody noticing"""

  @staticmethod
  def ask(without=None, frames=40, first=None, **scene):
    planner = make_planner()
    if without is not None:
      without(planner)
    if first is not None:
      planner.update(SubMaster(**scene | first))
    for _ in range(frames):
      planner.update(SubMaster(**scene))
    return planner.output_a_target

  def compare(self, helper, nothing, at_least, **scene):
    """at_least: m/s^2 it adds, negative for braking"""
    difference = self.ask(**scene) - self.ask(lambda planner: setattr(getattr(planner, helper), "update", nothing), **scene)
    assert difference * np.sign(at_least) >= abs(at_least), (helper, difference)

  def test_gap_hold(self):
    self.compare("gap_hold", lambda pers, leads, v, gap, a: a, -0.2, v_ego=15.8, lead_d=36.2, v_lead=12.7, bad={'a_lead': -0.57}, v_cruise=16.0)

  def test_roll_up(self):
    self.compare("roll_up", lambda pers, leads, v, a: a, 0.2, v_ego=1.7, lead_d=9.0, v_lead=1.4, bad={'a_lead': -0.6}, desired_accel=0.3)

  def test_early_brake(self):
    self.compare("early_brake", lambda lead, v, a: a, -0.1, v_ego=11.8, lead_d=19.8, v_lead=11.4, bad={'a_lead': -1.1}, desired_accel=-0.5)

  def test_stop_guard(self):
    self.compare("stop_guard", lambda leads, v: None, -0.3, v_ego=5.0, lead_d=9.5, v_lead=0.0, desired_accel=-0.5)

  def test_plan_brake(self):
    self.compare("plan_brake", lambda model, leads, v, a: a, -0.3, v_ego=12.0, lead_d=None, desired_accel=-1.0, plan=stops_in(12.0, 45.0))

  def test_soft_stop(self):
    self.compare("soft_stop", lambda leads, v, a, still, request, room: request, 0.2, v_ego=0.7, lead_d=60.0, v_lead=0.0, desired_accel=-1.4)

  def test_open_road(self):
    self.compare("open_road", lambda *_: 0.0, 0.3, v_ego=20.0, v_cruise=27.0, lead_d=None, desired_accel=0.0)

  def test_launch(self):
    self.compare("launch", lambda *_: 0.0, 0.4, v_ego=1.0, v_cruise=15.0, lead_d=None, desired_accel=0.4, plan=lambda t: 1.0 + t)

  def test_driver_go(self):
    self.compare("driver_go", lambda *_: False, 0.2, v_ego=8.0, v_cruise=16.0, lead_d=None, desired_accel=-0.19, plan=lambda t: 8.0 - 0.36 * t, frames=30,
                 first={'enabled': False, 'state': LongCtrlState.off})

  def test_lead_follow(self):
    scene = {'v_ego': 20.0, 'v_cruise': 27.0, 'lead_d': 1.35 * get_target_gap(Personality.aggressive, 20.0), 'v_lead': 20.0, 'desired_accel': 0.0}
    with mock.patch.object(planner_module, "lead_follow_allowance", lambda *_: 0.0):
      without = self.ask(**scene)
    assert self.ask(**scene) > without + 0.15

  def test_nothing_on_top_while_turning(self):
    """With a blinker on the car ahead may go on where this one turns off, and what looks like a free road isn't one. As on a right turn at 17 mph, as the
    lead went from 13 m to 55 m: the model wanted 0.8 m/s^2 and got 1.7"""
    follow = {'v_ego': 7.7, 'v_cruise': 22.0, 'lead_d': 13.5, 'v_lead': 7.7, 'desired_accel': 0.7, 'plan': lambda t: 7.7 + 0.5 * t}
    gone = follow | {'lead_d': None}

    def bare(planner):
      planner.open_road.update = planner.launch.update = lambda *_: 0.0
    model = self.ask(bare, **gone, first=follow)
    assert self.ask(**gone, first=follow) > model + 0.5
    for blinkers in ((True, False), (False, True)):
      assert abs(self.ask(**gone, first=follow, blinkers=blinkers) - model) < 1e-6
    assert self.ask(**gone, first=follow, blinkers=(True, True)) > model + 0.5, "hazard lights are no turn"
    fast = {'v_ego': 12.0, 'v_cruise': 22.0, 'lead_d': None, 'desired_accel': 0.1}
    assert abs(self.ask(**fast, blinkers=(True, False)) - self.ask(**fast)) < 1e-6, "a lane change"

  def test_what_is_added_goes_and_comes_evenly(self):
    planner, scene = make_planner(), {'v_ego': 7.7, 'v_cruise': 22.0, 'lead_d': None, 'desired_accel': 0.7, 'plan': lambda t: 7.7 + 0.5 * t}
    asked = []
    for blinkers, frames in (((False, False), 60), ((True, False), 40), ((False, False), 60)):
      for _ in range(frames):
        planner.update(SubMaster(**scene, blinkers=blinkers))
        asked.append(planner.output_a_target)
    assert np.max(np.abs(np.diff(asked[40:]))) < 0.12 and asked[99] < asked[59] - 0.5 and abs(asked[-1] - asked[59]) < 0.05

  def test_launch_jerk(self):
    scene = {'v_ego': 0.5, 'v_cruise': 15.0, 'lead_d': None, 'desired_accel': 2.0, 'plan': lambda t: 0.5 + 2 * t, 'frames': 8,
             'first': {'state': LongCtrlState.off}}
    with mock.patch.object(planner_module, "get_launch_jerk", lambda *_: 0.0):
      without = self.ask(**scene)
    assert self.ask(**scene) > without + 0.3


class ManeuverPlanner(LongitudinalPlanner):
  def __init__(self, CP, init_v=0.0):
    super().__init__(CP, init_v=init_v)


def evaluate(maneuver):
  """comma's maneuver with our planner"""
  with mock.patch.object(maneuvers, "LongitudinalPlanner", ManeuverPlanner):
    return maneuver.evaluate()


class TestCommasManeuvers(OpenpilotTestCase):
  """comma's own simulated maneuvers, the hard ones too. The driver behind them is the model of comma's test"""

  @parameterized.expand([m for p, f in itertools.product(PERSONALITIES, (False, True)) for m in create_maneuvers({"personality": p, "force_decel": f})],
                        ids=lambda m: f"{m.title}_{m.personality}_{m.force_decel}")
  def test_maneuver(self, maneuver):
    valid, _ = evaluate(maneuver)
    assert valid

  @parameterized.expand([m for p in PERSONALITIES for m in create_adv_maneuvers({"personality": p})], ids=lambda m: f"{m.title}_{m.personality}")
  def test_adv_maneuver(self, maneuver):
    valid, _ = evaluate(maneuver)
    assert valid

  @parameterized.expand(list(itertools.product(PERSONALITIES, (10.0, 20.0, 35.0))))
  def test_the_gap_it_settles_at(self, personality, speed):
    man = maneuvers.Maneuver('', duration=100.0, initial_speed=speed, lead_relevancy=True, initial_distance_lead=100, speed_lead_values=[speed],
                             breakpoints=[0.], personality=personality)
    valid, output = evaluate(man)
    assert valid
    gap = get_target_gap(personality, speed)
    self.assertAlmostEqual(output[-1, 2] - output[-1, 1], gap, delta=0.12 * gap + 0.5)


