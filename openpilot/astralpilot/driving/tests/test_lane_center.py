import random
from types import SimpleNamespace as NS

import numpy as np

from openpilot.astralpilot.driving.lane_center import (EDGE, EDGE_MAX_LAT_ACCEL, MAX_LAT_JERK, MAX_TOTAL_LAT_ACCEL, WAIT_T, WIDTH, LaneCenter, get_line)
from openpilot.cereal import log
from openpilot.common.test import OpenpilotTestCase

X = [192.0 * (i / 32) ** 2 for i in range(33)]
DT = 0.05
OFF = log.LaneChangeState.off


def model(offset=0.0, heading=0.0, curvature=0.0, width=3.4, prob=0.95, prob_right=None, prob_left=None, right_shift=0.0):
  """A lane whose middle is `offset` m right of the car, which points `heading` rad to the right of the lane"""
  center = np.array([offset - heading * x + curvature * x**2 / 2 for x in X])
  none = NS(x=X, y=[0.0] * 33)
  lines = [none, NS(x=X, y=(center - width / 2).tolist()), NS(x=X, y=(center + width / 2 + right_shift).tolist()), none]
  return NS(laneLines=lines, laneLineProbs=[0.0, prob if prob_left is None else prob_left, prob if prob_right is None else prob_right, 0.0],
            meta=NS(laneChangeState=OFF))


def run(m, frames=200, v=25.0, allowed=True, lc=None):
  lc = lc or LaneCenter(DT)
  for _ in range(frames):
    c = lc.update(m, v, allowed)
  return lc, c


class TestPull(OpenpilotTestCase):
  def test_reads_a_line(self):
    offset, drift = get_line(model(0.3, heading=0.01, curvature=0.002).laneLines[2], 25.0)
    assert abs(offset - 2.0) < 1e-6 and abs(drift - 0.25) < 1e-6

  def test_pulls_to_the_middle(self):
    assert run(model(0.3))[1] > 0.0, "the middle to the right: steer right, the sign of desiredCurvature in a right bend"
    assert run(model(-0.3))[1] < 0.0
    assert abs(run(model(0.0))[1]) < 1e-9

  def test_a_bend_is_not_an_offset(self):
    assert abs(run(model(0.0, curvature=0.003))[1]) < 1e-9

  def test_settles_a_car(self):
    y, yd, lc = 0.5, 0.0, LaneCenter(DT)  # 0.5 m right of the middle, a model that only damps drift
    late, worst = [0.0] * 7, 0.0
    for i in range(1200):
      late.append(lc.update(model(-y, heading=yd / 25.0), 25.0, True) * 25.0**2 - 0.5 * yd)
      yd += 0.85 * late[-8] * DT
      y += yd * DT
      if i > 100:
        worst = max(worst, -y)
    assert abs(y) < 0.05
    assert worst < 0.12, "how far it swings past"

  def test_limits(self):
    # the numbers themselves: these are what the driver was promised
    assert abs(run(model(1.5))[0].lat_accel - 0.35) < 1e-3, "to the middle alone: the line that is close is too close to be one"
    assert abs(run(model(1.35))[0].lat_accel - 0.5) < 1e-3, "and off a line as well"
    lc, last = LaneCenter(DT), 0.0
    for i in range(300):
      lc.update(model(1.2 if i % 60 < 30 else -1.2), 25.0, True)
      assert abs(lc.lat_accel - last) <= 0.4 * DT + 1e-9
      last = lc.lat_accel

  def test_quiet_without_a_clear_lane(self):
    for m in (model(0.4, prob=0.4), model(0.4, prob_right=0.3), model(0.4, width=5.0)):
      assert abs(run(m)[1]) < 1e-6
    assert run(model(0.4), v=8.0)[1] == 0.0
    assert run(NS(laneLines=[], laneLineProbs=[]))[1] == 0.0

  def test_lets_go_smoothly(self):
    lc, _ = run(model(0.8))
    before = lc.lat_accel
    lc.update(model(0.8), 25.0, False)
    assert 0.0 < lc.lat_accel < before
    assert abs(run(model(0.8), allowed=False, lc=lc)[1]) < 1e-6

  def test_an_exit_does_not_pull(self):
    lc, _ = run(model(0.0))
    peak = 0.0
    for i in range(120):  # the right line leaves at 0.5 m/s
      lc.update(model(0.0, right_shift=0.025 * i), 25.0, True)
      peak = max(peak, abs(lc.lat_accel))
    assert peak < 0.06

  def test_width(self):
    for width, on in ((WIDTH[0] - 0.1, False), (WIDTH[0] + 0.1, True), (2.6, True), (WIDTH[1] - 0.1, True), (WIDTH[1] + 0.1, False)):
      assert (run(model(0.1, width=width))[0].strength > 0.9) == on, width

  def test_a_heading_that_does_not_move_the_car_is_no_drift(self):
    # the camera's yaw in a bend, or in its calibration: it points right at 0.3 m/s and goes straight
    assert abs(run(model(0.0, heading=0.3 / 25.0), frames=400)[0].lat_accel) < 0.01
    lc, _ = run(model(-1.0, heading=0.3 / 18.0, width=4.6, prob_left=0.4), frames=400, v=18.0)  # the right line 1.3 m away
    assert abs(lc.edge_error) < 0.01


class TestEdge(OpenpilotTestCase):
  def test_keeps_off_a_line_in_a_wide_lane(self):
    ramp = model(-1.4, width=4.4, prob_left=0.4)  # the right line 0.8 m from the middle of the car, the left one unsure
    lc, c = run(ramp, v=18.0)
    assert lc.strength < 1e-6 and -EDGE_MAX_LAT_ACCEL - 1e-9 <= lc.lat_accel < -0.1 and c < 0.0
    assert run(model(1.4, width=4.4, prob_right=0.4), v=18.0)[1] > 0.0
    assert run(model(-1.4, width=4.4, prob=0.4), v=18.0)[1] == 0.0, "neither line seen"
    assert run(ramp, v=18.0, allowed=False)[1] == 0.0
    assert run(ramp, v=8.0)[1] == 0.0

  def test_no_push_with_room_to_both(self):
    for offset in (-0.7, 0.0, 0.7):
      assert abs(run(model(offset, width=2 * (EDGE + 0.75)), v=18.0)[0].edge_error) < 1e-6
    assert abs(run(model(0.0, width=2.3), v=15.0)[1]) < 1e-9, "both close: nothing to choose"

  def test_settles_off_the_line(self):
    y, yd, lc = 1.4, 0.0, LaneCenter(DT)
    late, seen = [0.0] * 7, []
    for _ in range(600):
      late.append(lc.update(model(-y, heading=yd / 18.0, width=4.4, prob_left=0.4), 18.0, True) * 18.0**2 - 0.5 * yd)
      yd += 0.85 * late[-8] * DT
      y += yd * DT
      seen.append(2.2 - y)
    assert seen[-1] > EDGE - 0.1 and max(seen) < EDGE + 0.15

  def test_a_line_on_the_wrong_side_is_none(self):
    # doubled lines in a work zone: a "right" line left of the car's middle must not pull it further that way
    for m in (model(-2.0, prob_left=0.0), model(2.0, prob_right=0.0)):
      assert run(m, v=18.0)[1] == 0.0

  def test_bounded_and_less_when_slow(self):
    near = model(-1.6, width=4.4, prob_left=0.4)  # the right line 0.6 m away
    full = abs(run(near, v=18.0)[0].lat_accel)
    assert 0.15 < full < 0.2
    assert abs(run(near, v=11.0)[0].lat_accel) < 0.6 * full
    lc, worst = LaneCenter(DT), 0.0
    for _ in range(60):
      lc.update(model(-1.6, heading=0.2, width=4.4, prob_left=0.4), 18.0, True)
      worst = max(worst, abs(lc.lat_accel))
    assert worst <= 0.35 + 1e-9


class TestWhen(OpenpilotTestCase):
  def test_waits_after_the_driver(self):
    lc, _ = run(model(0.8))
    run(model(0.8), frames=60, allowed=False, lc=lc)
    peak = 0.0
    for i in range(120):  # torque that flickers around the threshold for hands on
      lc.update(model(0.8), 25.0, i % 20 < 14)
      peak = max(peak, abs(lc.lat_accel))
    assert peak < 0.01
    run(model(0.8), frames=round((WAIT_T + 3.0) / DT), lc=lc)
    assert lc.lat_accel > 0.1

  def test_starts_after_the_wait(self):
    lc = LaneCenter(DT)
    quiet = [lc.update(model(0.4), 25.0, True) for _ in range(round(WAIT_T / DT) - 1)]
    assert not any(quiet) and run(model(0.4), frames=20, lc=lc)[1] > 0.0

  def test_off_is_the_model_alone(self):
    for m in (model(0.4), model(0.1, width=2.6), model(-1.4, width=4.4, prob_left=0.4)):
      lc = LaneCenter(DT)
      assert not any(lc.update(m, 18.0, False) for _ in range(200))

  def test_the_setting_can_change_on_the_road(self):
    lc, last, seen = LaneCenter(DT), 0.0, []
    for i in range(900):
      lc.update(model(-1.4, width=4.4, prob_left=0.4), 18.0, i % 200 < 100)
      assert abs(lc.lat_accel - last) <= MAX_LAT_JERK * DT + 1e-9
      last = lc.lat_accel
      seen.append(last)
    assert min(seen) < -0.1 and abs(seen[199]) < 1e-3

  def test_bad_numbers(self):
    lc, _ = run(model(0.4))
    nan = float("nan")
    for m, v in ((model(nan), 25.0), (model(0.4, prob=nan), 25.0), (model(0.4, heading=float("inf")), 25.0), (model(0.4), nan)):
      assert np.isfinite(lc.update(m, v, True))
    assert run(model(0.4), lc=lc)[1] > 0.0
    short = model(0.4)
    short.laneLines[1].x = short.laneLines[1].x[:3]
    assert np.isfinite(lc.update(short, 25.0, True))

  def test_anything_stays_within_its_limits(self):
    r = random.Random(0)
    lc, last = LaneCenter(DT), 0.0
    for _ in range(4000):
      v = r.uniform(0.0, 45.0)
      lc.update(model(r.uniform(-3, 3), r.uniform(-0.2, 0.2), r.uniform(-0.05, 0.05), r.uniform(1, 7), prob_left=r.random(), prob_right=r.random()), v,
                r.random() < 0.9)
      assert abs(lc.lat_accel) <= MAX_TOTAL_LAT_ACCEL + 1e-9 and abs(lc.lat_accel - last) <= MAX_LAT_JERK * DT + 1e-9
      assert abs(lc.curvature) <= MAX_TOTAL_LAT_ACCEL / 25.0 + 1e-9
      last = lc.lat_accel


class TestFollow(OpenpilotTestCase):
  """As controlsd asks it, 100 times a second"""

  def setUp(self):
    self.lc = LaneCenter()
    self.CS = NS(vEgo=25.0, steeringPressed=False, leftBlinker=False, rightBlinker=False)
    self.model, self.own = model(0.8), NS(laneCentering=True)

  def follow(self, t=5.0, steering=True):
    for i in range(round(t * 100)):
      sm = type("SM", (dict,), {"updated": {'modelV2': i % 5 == 0}})(carState=self.CS, modelV2=self.model, astralpilotState=self.own)
      curvature = self.lc.follow(sm, steering)
    return curvature

  def test_once_per_model_frame(self):
    curvature = self.follow()
    assert curvature > 0.0 and curvature == run(self.model, frames=100)[1]

  def test_when_not(self):
    for change, back in ((lambda: setattr(self.own, "laneCentering", False), lambda: setattr(self.own, "laneCentering", True)),
                         (lambda: setattr(self.CS, "steeringPressed", True), lambda: setattr(self.CS, "steeringPressed", False)),
                         (lambda: setattr(self.CS, "leftBlinker", True), lambda: setattr(self.CS, "leftBlinker", False)),
                         (lambda: setattr(self.CS, "rightBlinker", True), lambda: setattr(self.CS, "rightBlinker", False)),
                         (lambda: setattr(self.model.meta, "laneChangeState", log.LaneChangeState.laneChangeStarting),
                          lambda: setattr(self.model.meta, "laneChangeState", OFF))):
      assert self.follow() > 1e-4
      change()
      assert 0.0 < self.follow(0.05) and self.follow(10.0) < 1e-7
      back()

  def test_steering_off_forgets(self):
    assert self.follow() > 1e-4
    assert self.follow(0.01, steering=False) == 0.0
    assert self.follow(WAIT_T - 0.1) == 0.0, "from the start again"
