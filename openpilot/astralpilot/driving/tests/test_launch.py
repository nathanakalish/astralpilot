from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from openpilot.astralpilot.driving.launch import Launch, get_launch_jerk, get_launch_target

P = log.LongitudinalPersonality


def model(a=0.5, v=0.0, gain=1.0, should_stop=False, curvature=0.0, empty=False):
  t = [i * 10 / 32 for i in range(33)]
  return NS(action=NS(shouldStop=should_stop, desiredCurvature=curvature, desiredAcceleration=a),
            velocity=NS(t=[] if empty else t, x=[] if empty else [v + gain * x for x in t]))


class TestLaunch(OpenpilotTestCase):
  def test_full_once_the_model_goes(self):
    assert get_launch_target(P.aggressive, model(), 0.0, 0.0, 0.0) == 1.0
    assert get_launch_target(P.standard, model(), 0.0, 0.0, 0.0) == 0.5
    assert get_launch_target(P.relaxed, model(), 0.0, 0.0, 0.0) == 0.0

  def test_capnp_enum_personality(self):
    sd = log.SelfdriveState.new_message()
    sd.personality = P.aggressive
    assert get_launch_target(sd.personality, model(), 0.0, 0.0, 0.0) == 1.0

  def test_never_starts_the_car(self):
    assert get_launch_target(P.aggressive, model(a=0.1), 0.0, 0.0, 0.0) == 0.0
    assert get_launch_target(P.aggressive, model(a=-0.5), 0.0, 0.0, 0.0) == 0.0
    assert get_launch_target(P.aggressive, model(should_stop=True), 0.0, 0.0, 0.0) == 0.0
    assert get_launch_target(P.aggressive, model(gain=0.1), 0.0, 0.0, 0.0) == 0.0  # a creep, not a start
    assert get_launch_target(P.aggressive, model(empty=True), 0.0, 0.0, 0.0) == 0.0

  def test_not_in_a_turn_or_for_a_curve(self):
    assert get_launch_target(P.aggressive, model(v=5.0, curvature=2.0 / 25), 5.0, 0.0, 0.0) == 0.0
    assert get_launch_target(P.aggressive, model(), 0.0, -0.3, 0.0) == 0.0

  def test_not_with_the_wheel_turned(self):
    # a slow turn that the driver steers, with the wheel far over
    for angle in (-131.0, 60.0, 400.0):
      assert get_launch_target(P.aggressive, model(v=2.0), 2.0, 0.0, angle) == 0.0
    assert get_launch_target(P.aggressive, model(v=2.0), 2.0, 0.0, -45.0) == approx(0.5)
    assert get_launch_target(P.aggressive, model(v=2.0), 2.0, 0.0, 20.0) == 1.0

  def test_over_by_ten_mps(self):
    assert get_launch_target(P.aggressive, model(v=6.0), 6.0, 0.0, 0.0) == 1.0
    assert get_launch_target(P.aggressive, model(v=10.0), 10.0, 0.0, 0.0) == 0.0

  def test_jerk(self):
    assert get_launch_jerk(P.aggressive, 0.0) == 3.0
    assert get_launch_jerk(P.aggressive, 10.0) == 0.0
    assert get_launch_jerk(P.standard, 0.0) == 0.0

  def test_ramps_and_resets(self):
    launch = Launch(0.05)
    assert launch.update(P.aggressive, model(), 0.0, 0.0, 0.0) == approx(0.15)
    for _ in range(10):
      launch.update(P.aggressive, model(), 0.0, 0.0, 0.0)
    assert launch.allowance == 1.0
    assert launch.update(P.aggressive, model(should_stop=True), 0.0, 0.0, 0.0) == approx(0.85)
    launch.reset()
    assert launch.allowance == 0.0
