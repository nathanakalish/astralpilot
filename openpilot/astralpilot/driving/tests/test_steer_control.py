import math
from collections import deque
from types import SimpleNamespace as NS

import numpy as np

from opendbc.car import gen_empty_fingerprint
from opendbc.car.car_helpers import interfaces
from opendbc.car.vehicle_model import VehicleModel
from openpilot.astralpilot.driving import steer_control as sc
from openpilot.astralpilot.driving.steer_control import SteerControl
from openpilot.common.realtime import DT_CTRL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque

CAR = "SUBARU_IMPREZA_2020"
CP = interfaces[CAR].get_params(CAR, gen_empty_fingerprint(), [], alpha_long=True, is_release=False, docs=False).as_reader()
CI = interfaces[CAR](CP)
DELAY = 0.385  # s, as openpilot measured it on this car


class Wheel:
  """As measured: with little torque it creeps, with more than its friction it runs, 0.09 s late, and the turn pushes it back. The torque rises and falls as
  fast as the panda lets it"""
  UP, DOWN = 35 / 1439, 70 / 1439  # every 0.02 s

  CREEP = 1.5  # deg/s

  def __init__(self, v: float, friction=0.13, hold=1.0):
    self.friction, self.holds = friction, hold
    self.stuck = False
    self.go(v)
    self.angle = self.rate = 0.0
    self.VM = VehicleModel(CP)
    self.torques = deque([0.0] * 9, maxlen=9)
    self.frame = 0

  def go(self, v: float) -> None:
    self.v = v

  def turning(self, angle: float) -> float:
    return -self.VM.calc_curvature(math.radians(angle), self.v, 0.0) * self.v**2

  def held_by(self) -> float:
    """The torque that holds it where it is, by the numbers in the controller. Tests with others show that it doesn't depend on them"""
    turn = -self.turning(self.angle)
    most = 1 - sc.HOLD_LESS * min(abs(turn), sc.MAX_TURN)
    fast = float(np.interp(self.v, sc.SPEEDS, sc.HOLD)) * turn * most
    slow = float(np.interp(self.v, sc.ANGLE_SPEEDS, sc.ANGLE_HOLD)) * self.angle / (1 + abs(self.angle) / sc.ANGLE_HALF)
    slow += float(np.interp(self.v, sc.ANGLE_SPEEDS, sc.TURN_HOLD)) * turn * most
    share = float(np.interp(self.v, sc.SLOW_SPEEDS, [0.0, 1.0]))
    return self.holds * (share * fast + (1 - share) * slow)

  def step(self, torque: float) -> None:
    late, last = self.torques[0], self.torques[-1]
    if self.frame % 2 == 0:
      least = max(last - self.DOWN, -self.UP) if last > 0 else last - self.UP
      most = min(last + self.DOWN, self.UP) if last < 0 else last + self.UP
      last = min(max(torque, least), most)
    self.torques.append(last)
    self.frame += 1
    for _ in range(0 if self.stuck else 10):
      friction = self.friction + 0.046 * abs(self.turning(self.angle))
      way = math.tanh(self.rate / self.CREEP)
      stiff = friction * (1 - way**2) / self.CREEP + 0.0035
      self.rate += 0.001 * (late - self.held_by() - friction * way - 0.0035 * self.rate) / (0.00007 + 0.001 * stiff)
      self.angle += self.rate * 0.001


def drive(control, wheel: Wheel, wanted, seconds: float, limited=False, pressed=False, speed=None):
  """wanted: m/s^2 by time, speed: too. Returns what the wheel did, its angle, the torque and whether it said that this is all it can do"""
  out, params = [], NS(roll=0.0, angleOffsetDeg=0.0)
  for k in range(round(seconds / DT_CTRL)):
    wheel.go(speed(k * DT_CTRL) if speed else wheel.v)
    CS = NS(vEgo=wheel.v, steeringAngleDeg=wheel.angle, steeringRateDeg=wheel.rate, steeringPressed=pressed)
    torque, _, state = control.update(True, CS, wheel.VM, params, limited, wanted(k * DT_CTRL) / wheel.v**2, False, DELAY)
    wheel.step(torque)
    out.append((wheel.turning(wheel.angle), wheel.angle, torque, state.saturated))
  return np.array(out)


def uneven(angle) -> float:
  """deg/s: how much the speed of the wheel goes up and down within less than a second"""
  rate = np.diff(angle) / DT_CTRL
  k = np.ones(81) / 81
  return float(np.std((rate - np.convolve(np.pad(rate, 40, "edge"), k, "valid"))[100:]))


def follows(v: float) -> float:
  """s after the request, at this speed"""
  return float(np.interp(v, sc.SLOW_SPEEDS, [sc.SLOW_FOLLOW_T, sc.FOLLOW_T]))


def off(out, wanted, after: float) -> float:
  """m/s^2 from what was asked for so many seconds ago"""
  return float(np.sqrt(np.mean([(turn - wanted(k * DT_CTRL - after))**2 for k, turn in enumerate(out[:, 0])])))


def bend(t: float) -> float:
  """Into a turn of 1.2 m/s^2 over 5 s, through it, and out again"""
  return 1.2 * float(np.interp(t, [1, 6, 9, 14], [0, 1, 1, 0]))


class TestSteerControl(OpenpilotTestCase):
  def control(self, make=SteerControl):
    return make(CP, CI, DT_CTRL)

  def test_a_slow_bend_without_jerks(self):
    for v in (4.0, 6.0, 9.0, 14.0, 17.0, 20.0, 30.0):
      ours, commas = (drive(self.control(make), Wheel(v), bend, 16) for make in (SteerControl, LatControlTorque))
      assert off(ours, bend, follows(v)) < min(0.06, off(commas, bend, DELAY)), "it makes the turn that is asked for"
      jerks = [uneven(r[:, 1]) for r in (ours, commas)]
      assert jerks[0] < max(0.25, 0.25 * jerks[1]), (v, jerks)

  def test_other_wheels(self):
    for v in (6.0, 10.0, 14.0, 17.0, 20.0):
      for friction, hold in ((0.09, 1.0), (0.18, 1.0), (0.13, 0.8), (0.13, 1.2)):
        out = drive(self.control(), Wheel(v, friction, hold), bend, 18)
        assert off(out, bend, follows(v)) < 0.15 and np.abs(out[:, 0]).max() < 1.4, (v, friction, hold)
        assert uneven(out[:, 1]) < 3.0 and np.ptp(out[-100:, 1]) < 0.5, "and it comes to rest"

  def test_the_trembling_of_what_is_asked_for(self):
    """By two degrees of the wheel, twenty times a second, as the model does in town"""
    for v in (5.0, 8.0, 11.0):
      wheel, rng = Wheel(v), np.random.default_rng(1)
      shakes = rng.normal(0.0, abs(wheel.turning(2.0)), 400)
      out = drive(self.control(), wheel, lambda t, shakes=shakes: bend(t) + shakes[int(t * 20)], 16)
      assert np.abs(np.diff(out[:, 2])).max() < 0.15 and uneven(out[:, 1]) < 5.0 and off(out, bend, follows(v)) < 0.06, v

  def test_taking_over_while_the_wheel_runs_back(self):
    """The driver has turned the wheel and lets it run back, the blinker goes out, and it steers on: from what is asked for now, not from what the wheel did"""
    for v in (6.0, 9.0, 11.0):
      control, wheel = self.control(), Wheel(v)
      for k in range(100):
        wheel.angle = 70.0 - 60.0 * k * DT_CTRL
        CS = NS(vEgo=v, steeringAngleDeg=wheel.angle, steeringRateDeg=-60.0, steeringPressed=False)
        control.update(False, CS, wheel.VM, NS(roll=0.0, angleOffsetDeg=0.0), False, wheel.turning(wheel.angle) / v**2, False, DELAY)
      out = drive(control, wheel, lambda t: 0.0, 4)
      # to the side of the driver's turn there is nothing left to do
      assert out[:, 2].max() < 0.05 and out[:, 1].max() < 12.0 and out[:, 1].min() > -5.0, (v, out[:, 2].max(), out[:, 1].min())

  def test_long_bends(self):
    """Also with more friction than it counts on the wheel doesn't go back and forth"""
    for v in (7.0, 11.0, 13.0, 16.0):
      wheel = Wheel(v, friction=0.17)
      turn = min(1.2, abs(wheel.turning(25.0)))
      out = drive(self.control(), wheel, lambda t, turn=turn: turn * min(t / 2, 1.0), 40)
      assert np.ptp(out[-1500:, 1]) < 0.7, (v, np.ptp(out[-1500:, 1]))

  def test_a_wheel_that_takes_more_or_less_than_expected(self):
    """In a long bend it still gets to the turn that is asked for"""
    for v in (9.0, 16.0, 27.0):
      for holds in (0.75, 1.25):
        wheel = Wheel(v, hold=holds)
        turn = min(1.0, abs(wheel.turning(25.0)))
        out = drive(self.control(), wheel, lambda t, turn=turn: turn * min(t / 2, 1.0), 20)
        assert abs(out[-300:, 0].mean() - turn) < 0.03, (v, holds)

  def test_the_driver_lets_go(self):
    for v in (5.0, 9.0, 14.0):
      control, wheel = self.control(), Wheel(v)
      drive(control, wheel, lambda t: 0.0, 1)
      wheel.angle = 60.0
      drive(control, wheel, lambda t: 0.0, 0.5, pressed=True)
      angle = drive(control, wheel, lambda t: 0.0, 5)[:, 1]
      assert angle.min() > -5.0 and np.abs(angle[250:]).max() < 5.0 and np.abs(angle[-1]) < 2.0, (v, angle.min(), angle[-1])

  def test_line(self):
    height, slope = sc.line(np.arange(5) * 0.02 + 1.0, 0.01)
    assert abs(height - 1.08) < 1e-9 and abs(slope - 2.0) < 1e-9
    np.testing.assert_allclose(sc.line(np.full(60, 3.0), 0.01), (3.0, 0.0), atol=1e-9)

  def test_a_step(self):
    for v in (6.0, 8.0, 14.0, 30.0):
      out = drive(self.control(), Wheel(v), lambda t: 1.0 if t > 1 else 0.0, 8)[:, 0]
      assert abs(out[-1] - 1.0) < 0.12 and out.max() < 1.35 and abs(np.ptp(out[-200:])) < 0.1, (v, out[-1], out.max())

  def test_left_and_right_are_the_same(self):
    left, right = (drive(self.control(), Wheel(14.0), lambda t, s=side: s * bend(t), 12) for side in (1, -1))
    np.testing.assert_allclose(left, -right, atol=1e-6)

  def test_friction_is_overcome_before_the_wheel_is_behind(self):
    for v, seconds in ((8.0, 0.5), (11.0, 0.5), (24.0, 0.3)):
      wheel = Wheel(v)
      out = drive(self.control(), wheel, lambda t: 0.3 * t, seconds)
      assert -out[-1, 2] > 0.09 and abs(out[-1, 0]) < 0.08, (v, out[-1])

  def test_bank(self):
    VM, roll = VehicleModel(CP), 0.05
    for v, holds in ((20.0, np.interp(20.0, sc.SPEEDS, sc.HOLD)), (9.0, 0.255)):
      control = self.control()
      still = -VM.calc_curvature(0.0, v, roll)
      CS = NS(vEgo=v, steeringAngleDeg=0.0, steeringRateDeg=0.0, steeringPressed=False)
      for _ in range(200):
        torque, _, _ = control.update(True, CS, VM, NS(roll=roll, angleOffsetDeg=0.0), True, still, False, DELAY)
      turn = still * v**2 - roll * 9.81
      by_angle = 0.0141 * math.degrees(VM.get_steer_from_curvature(still, v, 0.0)) if v < 15 else 0.0
      assert abs(-torque - holds * turn * (1 - sc.HOLD_LESS * abs(turn)) - by_angle) < 0.02, "the wheel only has to hold what the bank doesn't"

  def parts(self, v: float, turn: float, change: float, angle_behind=0.0):
    """What the control for this speed gives while the turn, in m/s^2, goes on changing"""
    control, VM = self.control(), VehicleModel(CP)
    n = len(control.requests)
    control.requests.extend((turn + change * (k - n + 1) * DT_CTRL) / v**2 for k in range(n))
    there = control.request(follows(v) - sc.LOOK_AHEAD_T)
    control.frames = n
    return (control.slow_torque if v < 13 else control.fast_torque)(v, there - VM.calc_curvature(math.radians(angle_behind), v, 0.0), 0.0, VM)

  def test_friction_grows_with_the_turn(self):
    for v, friction in ((10.0, sc.SLOW_FRICTION), (25.0, 0.105)):
      for turn in (0.1, 1.5):
        _, correction, error = self.parts(v, turn, 0.5)
        assert abs(error) < 1e-6, "it is where it should be in a moment"
        rate = 0.5 / v**2 * math.degrees(VehicleModel(CP).get_steer_from_curvature(1e-3, v, 0.0)) / 1e-3 if v < 13 else 0.0
        assert abs(correction - friction - sc.FRICTION_MORE * turn - sc.RATE_HOLD * rate) < 0.02, (v, turn, correction)

  def test_a_wheel_that_stands_beside_its_place(self):
    for behind in (-6.0, -2.0, 2.0, 6.0):
      _, correction, error = self.parts(9.0, 0.0, 0.0, behind)
      assert abs(error + VehicleModel(CP).calc_curvature(math.radians(-behind), 9.0, 0.0) * 81.0) < 1e-6
      assert abs(correction - behind * (sc.SLOW_FRICTION / sc.BEHIND_ANGLE + sc.ANGLE_GAIN)) < 1e-3

  def test_a_wheel_that_is_not_mounted_straight(self):
    control, VM = self.control(), VehicleModel(CP)
    CS = NS(vEgo=20.0, steeringAngleDeg=3.0, steeringRateDeg=0.0, steeringPressed=False)
    for _ in range(200):
      torque, _, state = control.update(True, CS, VM, NS(roll=0.0, angleOffsetDeg=3.0), False, 0.0, False, DELAY)
    assert abs(torque) < 1e-9 and state.actualLateralAccel == 0.0

  def test_inactive(self):
    control, wheel = self.control(), Wheel(14.0)
    drive(control, wheel, bend, 7)
    integral = control.integral
    CS = NS(vEgo=14.0, steeringAngleDeg=wheel.angle, steeringRateDeg=0.0, steeringPressed=False)
    torque, _, state = control.update(False, CS, wheel.VM, NS(roll=0.0, angleOffsetDeg=0.0), False, 0.002, False, DELAY)
    assert torque == 0.0 and not state.active and control.integral == integral * (1 - DT_CTRL / sc.INTEGRAL_FADE_T) and control.requests[-1] == 0.002

  def test_taking_over_in_a_turn_is_gentle(self):
    """While it doesn't steer, controlsd hands it the turn the car makes as the one it wants"""
    control, wheel = self.control(), Wheel(14.0)
    wheel.angle = -20.0
    turn = wheel.turning(-20.0)
    CS = NS(vEgo=14.0, steeringAngleDeg=-20.0, steeringRateDeg=0.0, steeringPressed=False)
    for _ in range(120):
      control.update(False, CS, wheel.VM, NS(roll=0.0, angleOffsetDeg=0.0), False, turn / 14.0**2, False, DELAY)
    out = drive(control, wheel, lambda t: turn, 5)[:, 0]
    # the wheel runs back until the torque has built up, as fast as the panda lets it
    assert out.max() < 1.2 * turn and np.abs(out[200:] - turn).max() < 0.12 * turn

  def test_the_integral(self):
    def after(seconds=4.0, v=14.0, **kw) -> float:
      control = self.control()
      wheel = Wheel(v)
      wheel.stuck = True
      drive(control, wheel, lambda t: 0.3, seconds, **kw)
      return control.integral
    assert 0.3 < after() < 0.8 and after(60.0) == sc.MAX_INTEGRAL
    assert after(limited=True) == after(pressed=True) == after(v=4.0) == 0.0

  def test_nothing_learned_at_speed_turns_the_wheel_in_a_parking_lot(self):
    control, wheel = self.control(), Wheel(14.0, hold=1.2)
    drive(control, wheel, lambda t: 1.5, 6)
    assert control.integral > 0.2
    drive(control, wheel, lambda t: 0.0, 5, speed=lambda t: max(14.0 - 4 * t, 3.0))
    assert abs(control.integral) < 0.05 and abs(wheel.angle) < 12.0

  def test_another_speed_is_no_turn_of_the_wheel(self):
    for speeds in ((12.0, 20.0), (20.0, 12.0)):
      control, wheel = self.control(), Wheel(speeds[0])
      def speed(t: float, speeds=speeds) -> float:
        return float(np.interp(t, [3, 7], speeds))
      curvature = 1.4 / 20.0**2
      out = drive(control, wheel, lambda t, speed=speed, curvature=curvature: curvature * speed(t)**2, 10, speed=speed)
      went = np.array([a / speed(k * DT_CTRL)**2 for k, a in enumerate(out[:, 0])])[200:]
      assert np.abs(went / curvature - 1).max() < 0.13, speeds

  def test_full_torque(self):
    control, wheel = self.control(), Wheel(14.0)
    wheel.stuck = True
    drive(control, wheel, lambda t: 4.0, 5)
    assert control.integral < 0.2, "at full torque more doesn't help, and would have to come off again after the turn"

  def test_limits_and_bad_numbers(self):
    control, wheel = self.control(), Wheel(14.0)
    out = drive(control, wheel, lambda t: 50.0, 1)
    assert np.abs(out[:, 2]).max() == 1.0
    VM, good = wheel.VM, {"vEgo": 14.0, "steeringAngleDeg": 0.0, "steeringRateDeg": 0.0, "steeringPressed": False}
    control = self.control()
    for bad in ({"steeringAngleDeg": math.nan}, {"vEgo": math.inf}, {"vEgo": math.nan}):
      torque, _, state = control.update(True, NS(**(good | bad)), VM, NS(roll=0.0, angleOffsetDeg=0.0), False, 0.0, False, DELAY)
      assert torque == 0.0 and not state.active
    for roll, wanted in ((math.nan, 0.0), (0.0, math.nan)):
      torque, _, _ = control.update(True, NS(**good), VM, NS(roll=roll, angleOffsetDeg=0.0), False, wanted, False, DELAY)
      assert torque == 0.0
    out = drive(control, wheel, lambda t: 0.0, 3)
    assert np.isfinite(out).all() and abs(out[-1, 0]) < 0.2, "and they leave nothing behind"

  def test_standing(self):
    control, VM = self.control(), VehicleModel(CP)
    CS = NS(vEgo=0.0, steeringAngleDeg=20.0, steeringRateDeg=0.0, steeringPressed=False)
    for _ in range(100):
      torque, _, _ = control.update(True, CS, VM, NS(roll=0.02, angleOffsetDeg=0.0), False, 0.01, False, DELAY)
    assert math.isfinite(torque) and abs(torque) <= 1.0

  def test_any_kind_of_number(self):
    f = np.float64
    CS = NS(vEgo=f(14), steeringAngleDeg=f(3), steeringRateDeg=f(0), steeringPressed=False)
    for active in (False, True):
      torque, angle, state = self.control().update(active, CS, VehicleModel(CP), NS(roll=f(0.01), angleOffsetDeg=f(1)), False, f(0.001), False, f(DELAY))
      assert type(torque) is float and angle == 0.0 and state.active is active

  def test_the_measured_delay_changes_nothing(self):
    """It is measured on what this steering does. If the steering went by it, the two would drive each other up"""
    def went(delay: float, v: float) -> list[float]:
      control, wheel, params, torques = self.control(), Wheel(v), NS(roll=0.0, angleOffsetDeg=0.0), []
      for k in range(500):
        CS = NS(vEgo=v, steeringAngleDeg=wheel.angle, steeringRateDeg=wheel.rate, steeringPressed=False)
        torques.append(control.update(True, CS, wheel.VM, params, False, bend(k * DT_CTRL) / v**2, False, delay)[0])
        wheel.step(torques[-1])
      return torques
    for v in (8.0, 13.0, 25.0):
      assert went(0.0, v) == went(DELAY, v) == went(3.0, v) == went(math.nan, v)

  def test_the_turn_comes_soon_after_the_request(self):
    """Later, and the car weaves: what the model asks for is an answer to where the car is"""
    def ramps(t: float) -> float:
      return 0.6 * math.sin(2 * math.pi * 0.2 * t)
    for v in (16.0, 20.0, 27.0, 32.0):
      out = drive(self.control(), Wheel(v), ramps, 30)
      late = min(np.arange(0.0, 0.8, 0.01), key=lambda after, out=out: off(out[500:], lambda t: ramps(t + 5.0), after))
      assert 0.15 < late < 0.27, (v, late)

  def test_one_turn_after_the_other(self):
    """As on a winding road: the wheel runs through, and doesn't go in steps"""
    for v in (15.0, 16.0, 18.0, 20.0, 25.0):
      out = drive(self.control(), Wheel(v, friction=0.143, hold=1.25), lambda t: 0.9 * math.sin(2 * math.pi * 0.2 * t), 20)
      assert uneven(out[500:, 1]) < 2.2, v

  def test_pushed_aside_at_speed(self):
    """The wheel comes to rest again, also one with little friction that is held by less and answers late"""
    for v in (20.0, 27.0, 31.0, 35.0):
      for friction, holds, late in ((0.13, 1.0, 0.09), (0.09, 1.0, 0.14), (0.09, 0.75, 0.14), (0.09, 0.75, 0.19)):
        control, wheel = self.control(), Wheel(v, friction, holds)
        wheel.torques = deque([0.0] * round(late / DT_CTRL), maxlen=round(late / DT_CTRL))
        drive(control, wheel, lambda t: 0.0, 1)
        wheel.angle += 60.0 / v
        angle = drive(control, wheel, lambda t: 0.0, 10)[:, 1]
        assert np.ptp(angle[-300:]) < 0.5, (v, friction, holds, late, np.ptp(angle[-300:]))

  def test_between_town_and_highway(self):
    """The two ways to steer take over from each other over some speeds, and so do the times after which they are to be there"""
    asked, turns = [], []
    for v in (11.0, 12.75, 13.5, 14.25, 16.0):
      control, wheel = self.control(), Wheel(v)
      for k in range(300):
        CS = NS(vEgo=v, steeringAngleDeg=wheel.angle, steeringRateDeg=wheel.rate, steeringPressed=False)
        torque, _, state = control.update(True, CS, wheel.VM, NS(roll=0.0, angleOffsetDeg=0.0), False, 0.3 * k * DT_CTRL / v**2, False, DELAY)
        wheel.step(torque)
      asked.append((0.3 * 2.99 - state.desiredLateralAccel) / 0.3)
      turns.append(wheel.turning(wheel.angle))
    np.testing.assert_allclose(asked, [0.385, 0.33875, 0.2925, 0.24625, 0.2], atol=1e-3)
    assert np.ptp(turns) < 0.1, turns

  def test_request(self):
    control = self.control()
    for k in range(200):
      control.requests.append(k / 100)
    assert control.request(0.0) == 1.99 and abs(control.request(0.105) - 1.885) < 1e-9
    assert control.request(-1.0) == 1.99 and abs(control.request(9.0) - 0.99) < 1e-9

  def test_it_says_when_the_car_stays_short_of_the_turn(self):
    def said(hold: float, turn: float, v=20.0, **kw) -> float:
      """s of it"""
      wheel = Wheel(v)
      wheel.stuck, wheel.holds = hold > 9, min(hold, 9.0)
      return drive(self.control(), wheel, lambda t: turn * min(t / 2, 1.0), 4, **kw)[:, 3].sum() * DT_CTRL
    assert said(99, 1.5) > 2.5 and said(99, -1.5) > 2.5, "stuck, though there is torque left"
    assert said(1.0, 1.5) == said(1.2, 1.5) == said(1.0, -2.0) == 0.0
    assert said(99, 1.5, pressed=True) == said(99, 1.5, v=8.0) == 0.0
    for v in (13.5, 16.0, 20.0, 30.0):  # quickly into a turn, with a wheel that takes more torque: it is late, but gets there
      out = drive(self.control(), Wheel(v, friction=0.143, hold=1.25), lambda t: min(max(3.0 * (t - 1), 0.0), 2.0), 6)
      assert out[:, 3].sum() == 0 and out[-1, 0] > 1.8, v
    control, wheel = self.control(), Wheel(20.0)
    drive(control, wheel, lambda t: 1.5, 4)
    wheel.stuck = True
    assert drive(control, wheel, lambda t: 0.3, 1.5)[:, 3].sum() == 0, "too far into the turn is something else"

  def test_tight_turns_at_walking_speed(self):
    for v in (1.5, 3.0, 4.5):
      control, wheel = self.control(), Wheel(v)
      want = wheel.turning(-30.0)
      out = drive(control, wheel, lambda t, want=want: want, 8)
      assert -37.0 < out[-1, 1] < -24.0 and out[:, 1].min() > -48.0, (v, out[-1, 1], out[:, 1].min())

  def test_no_jump_from_one_speed_to_the_next(self):
    def torque(v: float) -> float:
      control, VM = self.control(), VehicleModel(CP)
      curvature = -VM.calc_curvature(math.radians(-30.0), v, 0.0)
      CS = NS(vEgo=v, steeringAngleDeg=-30.0, steeringRateDeg=0.0, steeringPressed=False)
      for _ in range(150):
        out = control.update(True, CS, VM, NS(roll=0.0, angleOffsetDeg=0.0), True, curvature, False, DELAY)[0]
      return -out
    speeds = np.arange(1.0, 35.0, 0.05)
    torques = np.array([torque(float(v)) for v in speeds])
    assert np.abs(np.diff(torques)).max() < 0.02 and torques.min() > 0.1

  def test_it_says_when_it_can_not_do_more(self):
    control, wheel = self.control(), Wheel(14.0)
    wheel.stuck = True
    params, state = NS(roll=0.0, angleOffsetDeg=0.0), None
    for _ in range(round(CP.steerLimitTimer / DT_CTRL) + 20):  # in town the line takes a moment to get there
      CS = NS(vEgo=14.0, steeringAngleDeg=0.0, steeringRateDeg=0.0, steeringPressed=False)
      _, _, state = control.update(True, CS, wheel.VM, params, False, 4.0 / 14.0**2, False, DELAY)
    assert state is not None and state.saturated


def smooth(x):
  k = np.hanning(11)[1:-1]
  return np.convolve(np.pad(x, 4, "edge"), k / k.sum(), "valid")
