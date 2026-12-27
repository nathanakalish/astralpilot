from types import SimpleNamespace as NS

import numpy as np
from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.common.parameterized import parameterized
from openpilot.common.realtime import DT_MDL
from openpilot.astralpilot.driving.plan_brake import EXTRA_MAX, MAX_BRAKE, RATE_OFF, RATE_ON, STEADY_T, T_IDXS, PlanBrake
from openpilot.astralpilot.driving.soft_stop import SoftStop

NONE = NS(present=False, modelProb=0.0, dRel=0.0, vLead=0.0, aLeadK=0.0)
AHEAD = NS(present=True, modelProb=0.9, dRel=20.0, vLead=3.0, aLeadK=0.0)


def plan(v_ego, a, stop_at=None):
  """A plan that stops stop_at m ahead, or drives on at 5 m/s."""
  if stop_at is None:
    v = np.interp(T_IDXS, [0.0, 3.0, 10.0], [v_ego, min(5.0, v_ego), 8.0])
    x = np.r_[0.0, np.cumsum((v[1:] + v[:-1]) / 2 * np.diff(T_IDXS))]
  else:
    brake = v_ego**2 / (2 * max(stop_at, 0.1)) + 1e-6
    t = np.minimum(T_IDXS, v_ego / brake)
    v, x = v_ego - brake * t, v_ego * t - brake * t**2 / 2
  return NS(velocity=NS(x=v.tolist()), position=NS(x=x.tolist()), action=NS(desiredAcceleration=a))


def approach(share=0.75, stop_at=60.0, v0=13.0, leads=(NONE, NONE), green_at=None, brake=None, soft=False):
  """The model plans a stop and asks for a share of what it takes. The car does what it is told."""
  h, s, v, x, log = brake or PlanBrake(), SoftStop(), v0, 0.0, []
  for k in range(600):
    left = stop_at - x
    green = green_at is not None and left < green_at
    a = 0.5 if green else -share * v**2 / (2 * max(left, 0.5))
    a = max(a, -3.0)
    out = h.update(plan(v, a, None if green else left), leads, v, a)
    if soft:
      out = s.update(leads, v, log[-1][3] if log else 0.0, v < 0.05, out, h.left)
    log.append((left, v, a, out))
    v = max(v + out * DT_MDL, 0.0)
    x += v * DT_MDL
    if v < 0.05 or k * DT_MDL > 25.0:
      break
  return np.array(log)


@parameterized.expand([(v, x, share) for v, x in ((6.0, 14.0), (9.0, 30.0), (13.0, 60.0), (16.0, 90.0)) for share in (0.6, 0.75, 0.9)])
class TestPlanBrake(OpenpilotTestCase):
  def test_it_stops_where_the_plan_does(self, v0, stop_at, share):
    without = approach(share, v0=v0, stop_at=stop_at, brake=NS(update=lambda m, leads, v, a: a, left=None), soft=True)
    log = approach(share, v0=v0, stop_at=stop_at, soft=True)
    assert log[-1, 1] < 0.5 and -1.0 < log[-1, 0] < 1.5
    assert without[-1, 0] < log[-1, 0] - 0.5
    assert log[:, 3].min() > without[:, 3].min() - 0.1, "and no harder: the model alone has the most of it at the end"
    log = approach(share, v0=v0, stop_at=stop_at)
    assert (log[:, 3] <= log[:, 2] + 1e-9).all(), "never less braking than asked"
    assert (log[:, 2] - log[:, 3]).max() <= EXTRA_MAX + 1e-9

  def test_a_request_that_does_it_alone_stays(self):
    log = approach(share=1.15)
    assert np.abs(log[:, 3] - log[:, 2])[log[:, 1] > 4.0].max() < 0.15

  def test_a_green_light_ends_it(self):
    log = approach(green_at=35.0)
    k = int(np.argmax(log[:, 0] < 35.0))
    assert log[k - 1, 3] < log[k - 1, 2] - 0.2
    after = log[k + round(EXTRA_MAX / RATE_OFF / DT_MDL) + 1:]
    assert np.allclose(after[:, 3], after[:, 2])

  def test_not_behind_a_lead_nor_without_a_stop(self):
    for log in (approach(leads=(AHEAD, NONE)), approach(leads=(NONE, AHEAD)), approach(green_at=1e3)):
      assert np.allclose(log[:, 3], log[:, 2])

  def test_only_a_steady_stop_counts(self):
    h, rng = PlanBrake(), np.random.default_rng(0)
    for k in range(100):
      assert h.update(plan(12.0, -1.0, 40.0 if k % 2 else None), (NONE, NONE), 12.0, -1.0) == -1.0
    for _ in range(100):  # all over the place
      out = h.update(plan(12.0, -1.0, float(rng.uniform(20.0, 60.0))), (NONE, NONE), 12.0, -1.0)
      assert out >= -1.0 - EXTRA_MAX
    h.reset()
    first = [h.update(plan(12.0, -1.0, 40.0), (NONE, NONE), 12.0, -1.0) for _ in range(round(STEADY_T / DT_MDL) - 3)]
    assert first == [-1.0] * len(first)

  def test_it_builds_and_is_bounded(self):
    h, out = PlanBrake(), []
    for _ in range(60):
      out.append(h.update(plan(15.0, -1.0, 25.0), (NONE, NONE), 15.0, -1.0))
    assert min(np.diff(out)) >= -RATE_ON * DT_MDL - 1e-9
    assert out[-1] == approx(-1.0 - EXTRA_MAX)
    assert h.update(plan(15.0, -MAX_BRAKE - 0.2, 25.0), (NONE, NONE), 15.0, -3.2) <= -3.2

  def test_rolling_out_is_left_alone(self):
    h = PlanBrake()
    for _ in range(40):
      out = h.update(plan(6.0, -0.05, 12.0), (NONE, NONE), 6.0, -0.05)
    assert out == -0.05

  def test_junk_from_the_model(self):
    h = PlanBrake()
    empty = NS(velocity=NS(x=[]), position=NS(x=[]), action=NS(desiredAcceleration=0.0))
    nan = plan(10.0, -1.0, 30.0)
    nan.position.x = [float("nan")] * len(T_IDXS)
    for m in (empty, nan):
      for _ in range(20):
        assert h.update(m, (NONE, NONE), 10.0, -0.5) == -0.5
      assert h.left is None

  def test_the_soft_end_does_not_run_past_it(self):
    hard = approach(v0=9.0, stop_at=30.0, soft=True)
    assert hard[-1, 0] > -1.0
    s = SoftStop()
    assert s.update((NONE, NONE), 1.5, -1.2, False, -1.2, room=0.0) == -1.2
    s.reset()
    assert s.update((NONE, NONE), 1.5, -1.2, False, -1.2, room=5.0) > -1.2
    s.reset()
    assert s.update((NONE, NONE), 1.5, -1.2, False, -1.2) > -1.2, "no line known"

  def test_a_stop_that_jumps_closer_does_not_let_go(self):
    """Recorded: 50 m, then 34 at once, at 29 mph; and a plan whose lowest speed wanders around 1 m/s"""
    h, out = PlanBrake(), []
    for k in range(80):
      out.append(h.update(plan(13.0, -1.2, 50.0 if k < 40 else 34.0), (NONE, NONE), 13.0, -1.2))
    assert max(np.diff(out)) < 0.03
    h, out = PlanBrake(), []
    for k in range(80):
      m = plan(11.0, -1.1, 38.0)
      if k > 30 and k % 14 > 6:
        m.velocity.x = np.maximum(m.velocity.x, 1.2).tolist()
      out.append(h.update(m, (NONE, NONE), 11.0, -1.1))
    assert max(np.diff(out)) < 0.03

  def test_it_fades_out_at_the_end(self):
    """No let-go at walking pace: the extra runs out with the speed."""
    log = approach(v0=9.0, stop_at=30.0)
    extra, v = log[:, 2] - log[:, 3], log[:, 1]
    assert extra[(v > 1.0) & (v < 2.0)].max() > 0.1
    slow = v < 1.2
    assert np.diff(extra[slow]).min() > -RATE_OFF * DT_MDL - 1e-9
    assert extra[v < 0.7].max(initial=0.0) < 0.45
