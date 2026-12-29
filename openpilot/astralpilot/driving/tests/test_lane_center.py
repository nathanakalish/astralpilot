import random
from types import SimpleNamespace as NS

import numpy as np

from openpilot.astralpilot.driving.lane_center import (DAMPING, EDGE, EDGE_MAX_LAT_ACCEL, MAX_DAMPING, MAX_LAT_JERK, MAX_TOTAL_LAT_ACCEL, WAIT_T, WIDTH,
                                                       LaneCenter, get_line)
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


def run(m, frames=200, v=25.0, allowed=True, lc=None, curvature=0.0):
  lc = lc or LaneCenter(DT)
  for _ in range(frames):
    c = lc.update(m, v, allowed, curvature)
  return lc, c


class TestPull(OpenpilotTestCase):
  def test_reads_a_line(self):
    offset, drift, bend = get_line(model(0.3, heading=0.01, curvature=0.002).laneLines[2], 25.0)
    assert abs(offset - 2.0) < 1e-6 and abs(drift - 0.25) < 1e-6 and abs(bend - 0.002) < 1e-9

  def test_pulls_to_the_middle(self):
    assert run(model(0.3))[1] > 0.0, "the middle to the right: steer right, the sign of desiredCurvature in a right bend"
    assert run(model(-0.3))[1] < 0.0
    assert abs(run(model(0.0))[1]) < 1e-9

  def test_a_bend_is_not_an_offset(self):
    assert abs(run(model(0.0, curvature=0.003), curvature=0.003)[1]) < 1e-9

  def test_settles_a_car(self):
    y, yd, lc = 0.5, 0.0, LaneCenter(DT)  # 0.5 m right of the middle, a model that only damps drift
    late, worst = [0.0] * 7, 0.0
    for i in range(1200):
      late.append(lc.update(model(-y, heading=yd / 25.0), 25.0, True, 0.85 * late[-7] / 25.0**2) * 25.0**2 - 0.5 * yd)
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
      lc.update(model(1.2 if i % 60 < 30 else -1.2), 25.0, True, 0.0)
      assert abs(lc.lat_accel - last) <= 0.4 * DT + 1e-9
      last = lc.lat_accel

  def test_the_pull_by_speed(self):
    for v, pull, ahead in ((13.0, 0.25, 2.5), (15.5, 0.3, 2.25), (18.0, 0.35, 2.0), (35.0, 0.35, 2.0)):
      assert abs(run(model(0.4), v=v)[0].lat_accel - 0.4 * pull) < 1e-3, v
      lc = LaneCenter(DT)
      for i in range(120):  # it drifts by 0.1 m/s
        lc.update(model(0.5 - 0.005 * i, heading=0.1 / v), v, True, 0.0)
      assert abs(lc.error - (0.5 - 0.6 - 0.1 * ahead)) < 0.05, v

  def test_quiet_without_a_clear_lane(self):
    for m in (model(0.4, prob=0.4), model(0.4, prob_right=0.3), model(0.4, width=5.0)):
      assert abs(run(m)[1]) < 1e-6
    assert run(model(0.4), v=8.0)[1] == 0.0
    assert run(NS(laneLines=[], laneLineProbs=[]))[1] == 0.0

  def test_lets_go_smoothly(self):
    lc, _ = run(model(0.8))
    before = lc.lat_accel
    lc.update(model(0.8), 25.0, False, 0.0)
    assert 0.0 < lc.lat_accel < before
    assert abs(run(model(0.8), allowed=False, lc=lc)[1]) < 1e-6

  def test_an_exit_does_not_pull(self):
    lc, _ = run(model(0.0))
    peak = 0.0
    for i in range(120):  # the right line leaves at 0.5 m/s
      lc.update(model(0.0, right_shift=0.025 * i), 25.0, True, 0.0)
      peak = max(peak, abs(lc.lat_accel))
    assert peak < 0.07

  def test_width(self):
    for width, on in ((WIDTH[0] - 0.1, False), (WIDTH[0] + 0.1, True), (2.6, True), (WIDTH[1] - 0.1, True), (WIDTH[1] + 0.1, False)):
      assert (run(model(0.1, width=width))[0].strength > 0.9) == on, width

  def test_a_heading_that_does_not_move_the_car_is_no_drift(self):
    # the camera's yaw in a bend, or in its calibration: it points right at 0.3 m/s and goes straight
    assert abs(run(model(0.0, heading=0.3 / 25.0), frames=400)[0].lat_accel) < 0.01
    lc, _ = run(model(-1.0, heading=0.3 / 18.0, width=4.6, prob_left=0.4), frames=400, v=18.0)  # the right line 1.3 m away
    assert abs(lc.edge_error) < 0.01


class TestDamping(OpenpilotTestCase):
  """Less of what the wheel already does"""

  def weave(self, v=30.0, period=3.0, size=0.3, bend=0.0, seconds=12.0, m=None, allowed=True) -> tuple[LaneCenter, np.ndarray]:
    """The wheel goes back and forth by size m/s^2: that, and what comes off for it"""
    lc, out = LaneCenter(DT), []
    for i in range(round(seconds / DT)):
      turn = size * np.sin(2 * np.pi * i * DT / period)
      c = lc.update(m or model(0.0, curvature=bend), v, allowed, bend + turn / v**2)
      out.append((turn, c * v**2))
    return lc, np.array(out)

  def test_against_what_the_wheel_does(self):
    turn, off = self.weave()[1][-120:].T
    share = float(off @ turn / (turn @ turn))
    assert -DAMPING - 0.01 < share < -0.75 * DAMPING and np.corrcoef(turn, off)[0, 1] < -0.97

  def test_the_road_s_own_bend_is_no_weave(self):
    for bend in (0.002, -0.002):
      np.testing.assert_allclose(self.weave(bend=bend)[1][-120:, 1], self.weave()[1][-120:, 1], atol=2e-3)
    crooked = model(0.0)  # only the left line bends: half of it counts
    crooked.laneLines[1].y = [y + 0.0005 * x**2 for x, y in zip(X, crooked.laneLines[1].y, strict=True)]
    lc, _ = run(crooked, v=30.0, frames=60)
    assert abs(lc.bend - 0.0005 * 900) < 0.01
    lc, peak = LaneCenter(DT), 0.0
    for i in range(400):  # into a bend of 1.8 m/s^2 within 3 s, the wheel along with it
      bend = 0.002 * min(max(i * DT - 5.0, 0.0) / 3.0, 1.0)
      peak = max(peak, abs(lc.update(model(0.0, curvature=bend), 30.0, True, bend)) * 900)
    assert 0.05 < peak < 0.13

  def test_not_in_a_sharp_one(self):
    half, none = (abs(self.weave(bend=turn / 900)[1][-120:, 1]).max() / abs(self.weave()[1][-120:, 1]).max() for turn in (2.5, 3.1))
    assert abs(half - 0.5) < 0.05 and none < 1e-6

  def test_not_for_long(self):
    """The lines may show the bend wrong, or the wind blows from the side: that is no reason to pull"""
    lc = LaneCenter(DT)
    c = [lc.update(model(0.0), 30.0, True, (0.3 if i > 100 else 0.0) / 900) * 900 for i in range(600)]
    assert -0.13 < min(c) < -0.08 and -0.06 < c[180] < -0.03 and abs(c[-1]) < 0.01

  def test_bounded(self):
    assert 0.29 < abs(self.weave(size=3.0)[1][:, 1]).max() <= 0.3 + 1e-9

  def test_when(self):
    for quiet in (self.weave(v=12.9), self.weave(m=model(0.0, prob=0.4)), self.weave(allowed=False), self.weave(m=model(0.0, width=5.0))):
      assert abs(quiet[1][:, 1]).max() < 1e-9
    slower, faster = (abs(self.weave(v=v)[1][-120:, 1]).max() for v in (15.5, 25.0))
    assert abs(slower / faster - 0.5) < 0.05

  def test_from_the_driver_s_hands(self):
    """What the wheel did before is forgotten, such as straightening after a lane change, and it comes and goes softly"""
    lc, out = self.weave()
    before = out[-1, 1]
    c = [before] + [lc.update(model(0.0), 30.0, False, 0.3 / 900) * 900 for _ in range(100)]
    assert abs(np.diff(c)).max() < 0.02 and abs(c[-1]) < 0.01
    assert abs(np.array([lc.update(model(0.0), 30.0, True, 0.0) for _ in range(200)])).max() * 900 < 1e-3
    lc = run(model(0.0), frames=100, v=30.0, allowed=False)[0]
    c = [0.0] + [lc.update(model(0.0), 30.0, True, 0.3 / 900) * 900 for _ in range(60)]
    assert abs(np.diff(c)).max() < 0.015 and min(c) < -0.05

  def test_a_missed_frame(self):
    lc, _ = self.weave(seconds=9.6)
    before = lc.damping
    lc.update(NS(laneLines=[], laneLineProbs=[]), 30.0, True, 0.0)
    lc.update(model(0.0), 30.0, True, 0.3 * np.sin(2 * np.pi * 9.7 / 3) / 900)
    assert abs(lc.damping - before) < 0.1 and lc.damping_strength > 0.8

  def test_a_car_that_answers_late_weaves_less(self):
    """As measured on the road: the model wants 0.5 m/s^2 back for a meter and 1.0 for a meter a second, the wheel does it 0.3 s later, the camera sees that
    0.14 s later, and the wind blows"""
    class Undamped(LaneCenter):
      def get_damping(self, bend, turning):
        return 0.0

    def weaves(lc: LaneCenter) -> tuple[float, float]:
      rng, v, dt = np.random.default_rng(2), 30.0, 0.01
      y, h, turn, want, wind = 0.0, 0.0, 0.0, 0.0, 0.0
      seen, asked, out = [(0.0, 0.0)] * 14, [0.0] * 20, []
      for i in range(24000):
        if i % 5 == 0:
          sy, sh = seen[-14]
          want = -0.5 * sy - sh * v + lc.update(model(-sy, heading=sh), v, True, turn / v**2) * v**2
        asked.append(want)
        wind += (rng.normal(0, 0.6) - wind) * dt / 0.5
        turn += (asked[-20] - turn) * dt / 0.12
        h += (0.88 * turn + wind) / v * dt
        y += h * v * dt
        seen.append((y, h))
        out.append((turn, y))
      turns, places = np.array(out[2000:]).T
      f, p = np.fft.rfftfreq(len(turns), dt), np.abs(np.fft.rfft(turns))**2
      return float(np.sqrt(p[(f > 0.25) & (f < 0.7)].sum())), float(places.std())
    (weave, off), (weave_before, off_before) = weaves(LaneCenter(DT)), weaves(Undamped(DT))
    assert weave < 0.75 * weave_before and off < 1.25 * off_before, (weave / weave_before, off, off_before)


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
      late.append(lc.update(model(-y, heading=yd / 18.0, width=4.4, prob_left=0.4), 18.0, True, 0.0) * 18.0**2 - 0.5 * yd)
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
      lc.update(model(-1.6, heading=0.2, width=4.4, prob_left=0.4), 18.0, True, 0.0)
      worst = max(worst, abs(lc.lat_accel))
    assert worst <= 0.35 + 1e-9


class TestWhen(OpenpilotTestCase):
  def test_waits_after_the_driver(self):
    lc, _ = run(model(0.8))
    run(model(0.8), frames=60, allowed=False, lc=lc)
    peak = 0.0
    for i in range(120):  # torque that flickers around the threshold for hands on
      lc.update(model(0.8), 25.0, i % 20 < 14, 0.0)
      peak = max(peak, abs(lc.lat_accel))
    assert peak < 0.01
    run(model(0.8), frames=round((WAIT_T + 3.0) / DT), lc=lc)
    assert lc.lat_accel > 0.1

  def test_starts_after_the_wait(self):
    lc = LaneCenter(DT)
    quiet = [lc.update(model(0.4), 25.0, True, 0.0) for _ in range(round(WAIT_T / DT) - 1)]
    assert not any(quiet) and run(model(0.4), frames=20, lc=lc)[1] > 0.0

  def test_off_is_the_model_alone(self):
    for m in (model(0.4), model(0.1, width=2.6), model(-1.4, width=4.4, prob_left=0.4)):
      lc = LaneCenter(DT)
      assert not any(lc.update(m, 18.0, False, 0.001 * (i % 40)) for i in range(200))

  def test_the_setting_can_change_on_the_road(self):
    lc, last, seen = LaneCenter(DT), 0.0, []
    for i in range(900):
      lc.update(model(-1.4, width=4.4, prob_left=0.4), 18.0, i % 200 < 100, 0.0)
      assert abs(lc.lat_accel - last) <= MAX_LAT_JERK * DT + 1e-9
      last = lc.lat_accel
      seen.append(last)
    assert min(seen) < -0.1 and abs(seen[199]) < 1e-3

  def test_bad_numbers(self):
    lc, _ = run(model(0.4))
    nan = float("nan")
    for m, v, c in ((model(nan), 25.0, 0.0), (model(0.4, prob=nan), 25.0, 0.0), (model(0.4, heading=float("inf")), 25.0, 0.0), (model(0.4), nan, 0.0),
                    (model(0.4), 25.0, nan)):
      assert np.isfinite(lc.update(m, v, True, c))
    assert run(model(0.4), lc=lc)[1] > 0.0
    short = model(0.4)
    short.laneLines[1].x = short.laneLines[1].x[:3]
    assert np.isfinite(lc.update(short, 25.0, True, 0.0))

  def test_anything_stays_within_its_limits(self):
    r = random.Random(0)
    lc, last = LaneCenter(DT), 0.0
    for _ in range(4000):
      v = r.uniform(0.0, 45.0)
      lc.update(model(r.uniform(-3, 3), r.uniform(-0.2, 0.2), r.uniform(-0.05, 0.05), r.uniform(1, 7), prob_left=r.random(), prob_right=r.random()), v,
                r.random() < 0.9, r.uniform(-0.05, 0.05))
      assert abs(lc.lat_accel) <= MAX_TOTAL_LAT_ACCEL + 1e-9 and abs(lc.lat_accel - last) <= MAX_LAT_JERK * DT + 1e-9
      assert abs(lc.curvature) <= (MAX_TOTAL_LAT_ACCEL + MAX_DAMPING) / max(5.0, v)**2 + 1e-9
      last = lc.lat_accel


class TestFollow(OpenpilotTestCase):
  """As controlsd asks it, 100 times a second"""

  def setUp(self):
    self.lc = LaneCenter()
    self.CS = NS(vEgo=25.0, steeringPressed=False, leftBlinker=False, rightBlinker=False)
    self.model, self.own = model(0.8), NS(laneCentering=True)

  def follow(self, t=5.0, steering=True, curvature=0.0):
    for i in range(round(t * 100)):
      sm = type("SM", (dict,), {"updated": {'modelV2': i % 5 == 0}})(carState=self.CS, modelV2=self.model, astralpilotState=self.own)
      added = self.lc.follow(sm, steering, curvature)
    return added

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

  def test_against_the_wheel(self):
    """The wheel turns right, and the lane doesn't: less to the right. The sign of controlsd's curvature"""
    self.model = model(0.0)
    assert self.follow() == 0.0
    for side in (1, -1):
      assert 0.05 < -side * self.follow(0.3, curvature=side * 0.3 / 625) * 625 < 0.13
      self.follow(20.0)

  def test_steering_off_forgets(self):
    assert self.follow() > 1e-4
    assert self.follow(0.01, steering=False) == 0.0
    assert self.follow(WAIT_T - 0.1) == 0.0, "from the start again"
