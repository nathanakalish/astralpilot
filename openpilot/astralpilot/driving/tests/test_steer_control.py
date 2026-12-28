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
DELAY = 0.385


class Wheel:
  """With friction: it stands still until there is enough torque, answers 0.09 s late, and the turn pushes it back. The torque rises and falls as fast as the
  panda lets it"""
  UP, DOWN = 35 / 1439, 70 / 1439  # every 0.02 s

  def __init__(self, v: float, friction=0.145, hold=1.0):
    self.friction, self.holds = friction, hold
    self.go(v)
    self.angle = self.rate = 0.0
    self.VM = VehicleModel(CP)
    self.torques = deque([0.0] * 9, maxlen=9)
    self.frame = 0

  def go(self, v: float) -> None:
    self.v, self.hold = v, self.holds * float(np.interp(v, sc.SPEEDS, sc.HOLD))
    self.crawl = float(np.interp(v, [5.0, 8.0], [0.008, 0.0]))

  def turning(self, angle: float) -> float:
    return -self.VM.calc_curvature(math.radians(angle), self.v, 0.0) * self.v**2

  def step(self, torque: float) -> None:
    late, last = self.torques[0], self.torques[-1]
    if self.frame % 2 == 0:
      least = max(last - self.DOWN, -self.UP) if last > 0 else last - self.UP
      most = min(last + self.DOWN, self.UP) if last < 0 else last + self.UP
      last = min(max(torque, least), most)
    self.torques.append(last)
    self.frame += 1
    for _ in range(10):
      turn = -self.turning(self.angle)
      push = late - self.hold * turn * (1 - sc.HOLD_LESS * min(abs(turn), sc.MAX_TURN)) - self.crawl * min(max(self.angle, -40.0), 40.0)
      friction = self.friction + 0.043 * abs(turn)
      if self.rate == 0.0 and abs(push) <= friction * 1.1:
        break
      way = math.copysign(1.0, self.rate or push)
      rate = self.rate + 0.001 * (push - friction * way - 0.0033 * self.rate) / 0.00007
      self.rate = 0.0 if self.rate * rate < 0 else rate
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


def biggest_step(angle) -> float:
  """deg it runs without a stop"""
  moving = np.abs(np.diff(angle)) > 0.015
  edges = np.flatnonzero(np.diff(np.r_[0, moving, 0]))
  return max((abs(angle[b] - angle[a]) for a, b in zip(edges[::2], edges[1::2], strict=True)), default=0.0)


def bend(t: float) -> float:
  """Into a turn of 1.2 m/s^2 over 5 s, through it, and out again"""
  return 1.2 * float(np.interp(t, [1, 6, 9, 14], [0, 1, 1, 0]))


class TestSteerControl(OpenpilotTestCase):
  def control(self, make=SteerControl):
    return make(CP, CI, DT_CTRL)

  def test_a_slow_bend_without_jerks(self):
    for v in (9.0, 14.0, 20.0, 30.0):
      ours, commas = (drive(self.control(make), Wheel(v), bend, 16) for make in (SteerControl, LatControlTorque))
      whole = np.ptp(ours[:, 1])
      late = np.array([bend(k * DT_CTRL - DELAY) for k in range(len(ours))])
      assert np.sqrt(np.mean((ours[:, 0] - late)**2)) < 0.1, "it makes the turn that is asked for"
      steps = [biggest_step(r[:, 1]) for r in (ours, commas)]
      assert steps[0] < 0.75 * steps[1] and steps[0] < 0.12 * whole, (v, steps, whole)

  def test_other_wheels(self):
    for friction, hold in ((0.11, 1.0), (0.19, 1.0), (0.145, 0.85), (0.145, 1.15)):
      out = drive(self.control(), Wheel(14.0, friction, hold), bend, 16)
      late = np.array([bend(k * DT_CTRL - DELAY) for k in range(len(out))])
      assert np.sqrt(np.mean((out[:, 0] - late)**2)) < 0.15 and np.abs(out[:, 0]).max() < 1.45, (friction, hold)
      assert np.ptp(out[-100:, 1]) < 0.5, "and it comes to rest"

  def test_a_step(self):
    for v in (6.0, 8.0, 14.0, 30.0):
      out = drive(self.control(), Wheel(v), lambda t: 1.0 if t > 1 else 0.0, 8)[:, 0]
      assert abs(out[-1] - 1.0) < 0.12 and out.max() < 1.35 and abs(np.ptp(out[-200:])) < 0.1, (v, out[-1], out.max())

  def test_left_and_right_are_the_same(self):
    left, right = (drive(self.control(), Wheel(14.0), lambda t, s=side: s * bend(t), 12) for side in (1, -1))
    np.testing.assert_allclose(left, -right, atol=1e-6)

  def test_friction_is_overcome_before_the_wheel_is_behind(self):
    control, wheel = self.control(), Wheel(14.0)
    torque = drive(control, wheel, lambda t: 0.3 * t, 0.3)[:, 2]
    assert -torque[-1] > 0.8 * sc.FRICTION[0] and wheel.angle == 0.0

  def test_bank(self):
    control, CS = self.control(), NS(vEgo=20.0, steeringAngleDeg=0.0, steeringRateDeg=0.0, steeringPressed=False)
    VM = VehicleModel(CP)
    params = NS(roll=0.05, angleOffsetDeg=0.0)
    still = -VM.calc_curvature(0.0, 20.0, 0.05)
    CS.steeringAngleDeg = 0.0
    for _ in range(200):
      torque, _, _ = control.update(True, CS, VM, params, True, still, False, DELAY)
    turn = still * 400 - 0.05 * 9.81
    assert abs(-torque - np.interp(20.0, sc.SPEEDS, sc.HOLD) * turn * (1 - sc.HOLD_LESS * abs(turn))) < 0.02, "the wheel only has to hold what the bank doesn't"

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
      wheel.friction = 9.0  # stuck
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
    wheel.friction = 9.0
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

  def test_any_kind_of_number(self):
    f = np.float64
    CS = NS(vEgo=f(14), steeringAngleDeg=f(3), steeringRateDeg=f(0), steeringPressed=False)
    for active in (False, True):
      torque, angle, state = self.control().update(active, CS, VehicleModel(CP), NS(roll=f(0.01), angleOffsetDeg=f(1)), False, f(0.001), False, f(DELAY))
      assert type(torque) is float and angle == 0.0 and state.active is active

  def test_any_delay(self):
    for delay in (0.0, 0.1, 0.2, 0.7, 3.0):
      control, wheel = self.control(), Wheel(14.0)
      for _ in range(500):
        CS = NS(vEgo=14.0, steeringAngleDeg=wheel.angle, steeringRateDeg=wheel.rate, steeringPressed=False)
        wheel.step(control.update(True, CS, wheel.VM, NS(roll=0.0, angleOffsetDeg=0.0), False, 0.8 / 14.0**2, False, delay)[0])
      assert abs(wheel.turning(wheel.angle) - 0.8) < 0.15, delay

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
      wheel.friction, wheel.holds = (9.0, 1.0) if hold > 9 else (0.145, hold)
      return drive(self.control(), wheel, lambda t: turn * min(t / 2, 1.0), 4, **kw)[:, 3].sum() * DT_CTRL
    assert said(99, 1.5) > 2.0 and said(99, -1.5) > 2.0, "stuck, though there is torque left"
    assert said(1.0, 1.5) == said(1.2, 1.5) == said(1.0, -2.0) == 0.0
    assert said(99, 1.5, pressed=True) == said(99, 1.5, v=8.0) == 0.0
    control, wheel = self.control(), Wheel(20.0)
    drive(control, wheel, lambda t: 1.5, 4)
    wheel.friction = 9.0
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
    wheel.friction = 9.0
    params, state = NS(roll=0.0, angleOffsetDeg=0.0), None
    for _ in range(round(CP.steerLimitTimer / DT_CTRL) + 5):
      CS = NS(vEgo=14.0, steeringAngleDeg=0.0, steeringRateDeg=0.0, steeringPressed=False)
      _, _, state = control.update(True, CS, wheel.VM, params, False, 4.0 / 14.0**2, False, DELAY)
    assert state is not None and state.saturated


def smooth(x):
  k = np.hanning(11)[1:-1]
  return np.convolve(np.pad(x, 4, "edge"), k / k.sum(), "valid")
