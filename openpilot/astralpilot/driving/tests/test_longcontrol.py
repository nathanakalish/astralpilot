from types import SimpleNamespace as NS

import numpy as np

from openpilot.astralpilot.driving.longcontrol import DELAY_V, MAX_INTEGRAL, START_FRAMES, STOPPING_RATE, STOPPING_RATE_ROLLING, STOPPING_ROLLING_FRAMES, \
                                                      LongControl
from openpilot.common.realtime import DT_CTRL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib import longcontrol as commas

LIMITS = (-3.5, 2.0)


def rig(v_ego=20.0, cls=LongControl):
  loc = cls(NS(longitudinalTuning=NS(kiBP=[0.0, 35.0], kiV=[0.25, 0.2]), stopAccel=-1.45))
  return loc, NS(brakePressed=False, cruiseState=NS(standstill=False), standstill=False, aEgo=0.0, vEgo=v_ego)


def drive(loc, CS, requests, delay, gain=1.0):
  """A car that answers `gain` times the command `delay` frames later. Returns the commands and the integral."""
  sent, out = [], []
  for k, request in enumerate(requests):
    CS.aEgo = gain * sent[k - delay] if k >= delay else 0.0
    sent.append(loc.update(True, CS, request, False, LIMITS))
    out.append(loc.integral)
  return np.array(sent), np.array(out)


class TestStopping(OpenpilotTestCase):
  def test_gentle_for_a_moment_only(self):
    for standstill in (False, True):
      loc, CS = rig(0.2)
      CS.standstill = standstill
      out = [loc.update(True, CS, -0.3, True, LIMITS) for _ in range(100)]
      rates = -np.diff(np.r_[0.0, out]) / DT_CTRL
      n = 0 if standstill else STOPPING_ROLLING_FRAMES - 1
      assert np.allclose(rates[:n], STOPPING_RATE_ROLLING) and np.allclose(rates[n:], STOPPING_RATE)

  def test_the_states_are_commas(self):
    rng = np.random.default_rng(0)
    (ours, CS), (theirs, _) = rig(), rig(cls=commas.LongControl)
    for _ in range(3000):
      CS.brakePressed, CS.cruiseState.standstill = bool(rng.random() < 0.1), bool(rng.random() < 0.05)
      active, stop = bool(rng.random() < 0.9), bool(rng.random() < 0.3)
      ours.update(active, CS, -0.5, stop, LIMITS)
      theirs.update(active, CS, -0.5, stop, LIMITS)
      assert ours.long_control_state == theirs.long_control_state


class TestIntegral(OpenpilotTestCase):
  """The car is held to what was asked when it could last have answered"""

  def test_a_car_that_only_answers_late_is_left_alone(self):
    for peak, delay in ((-2.0, DELAY_V[0]), (0.8, DELAY_V[1])):
      loc, CS = rig()
      start = 0.7 * np.sign(peak)
      _, integral = drive(loc, CS, np.r_[np.full(50, start), np.linspace(start, peak, 100), np.full(100, peak)], round(delay / DT_CTRL))
      assert np.abs(integral).max() < 0.01

  def test_takes_out_a_brake_that_is_too_strong_or_too_weak(self):
    for gain in (0.8, 1.2):
      loc, CS = rig()
      sent, integral = drive(loc, CS, np.full(600, -1.5), 25, gain)
      assert abs(gain * sent[-1] + 1.5) < 0.02
      assert np.sign(integral[-1]) == np.sign(gain - 1.0)
      assert ((gain * sent[100:] + 1.5) * np.sign(1.0 - gain)).min() > -0.08  # past the request on the other side

  def test_stays_within_its_limit_and_does_not_wind_up(self):
    loc, CS = rig()
    for _ in range(3000):  # a hill the car cannot climb
      loc.update(True, CS, 0.5, False, LIMITS)
    assert loc.integral == MAX_INTEGRAL
    loc, CS = rig()
    for _ in range(3000):  # at the limit of what may be asked for already
      out = loc.update(True, CS, -3.5, False, LIMITS)
    assert out == -3.5 and loc.integral == 0.0
    CS.aEgo = -4.5
    for _ in range(100):  # full braking stays full, however hard the car slows
      assert loc.update(True, CS, -3.5, False, LIMITS) == -3.5
    assert loc.integral == 0.0
    CS.aEgo = -2.5
    for _ in range(300):  # an ordinary stop is brought back to what was asked
      loc.update(True, CS, -1.5, False, LIMITS)
    assert loc.integral > 0.3
    loc.update(True, CS, -3.2, False, LIMITS)  # and all of it is there at once if it turns into an emergency
    assert loc.integral <= 0.0

  def test_starts_afresh(self):
    for active, stop in ((False, False), (True, True)):
      loc, CS = rig()
      drive(loc, CS, np.full(300, -1.0), 25, 0.7)
      assert loc.integral < -0.1
      loc.update(active, CS, -1.0, stop, LIMITS)
      assert loc.integral == 0.0 and len(loc.targets) == 0
      CS.aEgo = -1.0
      loc.update(True, CS, -1.0, False, LIMITS)
      assert abs(loc.integral) < 1e-9, "nothing from before"

  def test_eases_in_after_engaging_only(self):
    loc, CS = rig()
    loc.update(False, CS, 0.0, False, LIMITS)
    accel, out = 0.0, []
    for _ in range(200):  # a car that lets the brakes on at 1.5 m/s^3
      CS.aEgo = accel
      out.append(loc.update(True, CS, -1.0, False, LIMITS))
      accel = max(accel - 0.015, out[-1])
    assert min(out) > -1.12
    assert loc.active_frames > START_FRAMES
    loc.update(True, CS, -1.0, True, LIMITS)  # a stop in between does not start it over
    assert loc.active_frames > START_FRAMES
    loc.update(False, CS, 0.0, False, LIMITS)
    assert loc.active_frames == 0

  def test_a_jump_is_not_an_error(self):
    # -2.5 for 0.6 s and away again, passed on at 4 m/s^3 to a car that answers 0.25 s later
    loc, CS = rig()
    drive(loc, CS, np.zeros(200), 25)
    passed, sent, most = 0.0, [0.0] * 25, 0.0
    for k in range(300):
      request = -2.5 if k < 60 else 0.0
      CS.aEgo = sent[-25]
      loc.update(True, CS, request, False, LIMITS)
      passed += float(np.clip(request - passed, -0.04, 0.04))
      sent.append(passed)
      most = max(most, abs(loc.integral))
    assert most < 0.12

  def test_the_throttle_does_not_wait_for_the_brakes(self):
    # what weak brakes taught it goes twice as fast once they are no longer asked for, and does not swing past
    steps = {}
    for learned in (-0.2, 0.2, -0.001):
      loc, CS = rig()
      drive(loc, CS, np.zeros(300), 45)
      loc.integral, CS.aEgo = learned, -0.3
      loc.update(True, CS, 0.0, False, LIMITS)
      steps[learned] = loc.integral - learned
    assert steps[0.2] > 0.0
    assert abs(steps[-0.2] - 2.0 * steps[0.2]) < 1e-9
    assert abs(steps[-0.001] - max(steps[0.2], 0.001)) < 1e-9

  def test_a_bad_value_changes_nothing(self):
    loc, CS = rig()
    drive(loc, CS, np.full(300, -1.0), 25, 0.7)
    before, kept = loc.integral, list(loc.targets)
    assert np.isnan(loc.update(True, CS, float("nan"), False, LIMITS))  # controlsd sends 0 and logs it
    CS.aEgo = float("nan")
    assert np.isfinite(loc.update(True, CS, -1.0, False, LIMITS))
    assert loc.integral == before and list(loc.targets) == kept

  def test_logged(self):
    loc, CS = rig()
    drive(loc, CS, np.full(300, -1.0), 25, 0.7)
    out = loc.update(True, CS, -1.0, False, LIMITS)
    assert loc.pid.f == -1.0 and loc.pid.i == loc.integral and loc.pid.p == 0.0
    assert abs(out - (loc.pid.f + loc.pid.i)) < 1e-9
