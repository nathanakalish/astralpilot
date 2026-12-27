from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.test import OpenpilotTestCase
from openpilot.astralpilot.driving.stop_guard import GAP, MAX_BRAKE, REACT_T, StopGuard, get_needed_brake


def lead(d_rel, v_lead=0.0, a_lead=0.0, prob=0.99, present=True):
  return NS(present=present, dRel=d_rel, vLead=v_lead, aLeadK=a_lead, modelProb=prob)


def stop(d_rel, v, v_lead=0.0, lag=0.45, dt=0.05):
  """Drive on nothing but the guard, through the car's delay; returns the gap left behind a lead holding v_lead."""
  guard, asked, a = StopGuard(dt), [0.0] * round(lag / dt), 0.0
  for _ in range(1200):
    asked.append(guard.update((lead(d_rel, v_lead),), v) or 0.0)
    a = asked[-1 - round(lag / dt)]
    v = max(0.0, v + a * dt)
    d_rel += (v_lead - v) * dt
    if v <= v_lead + 0.4:  # the planner's own stop has it from here
      break
  return d_rel


class TestStopGuard(OpenpilotTestCase):
  def test_quiet_without_need(self):
    assert get_needed_brake(lead(30.0), 5.0) == 0.0  # plenty of room
    assert get_needed_brake(lead(5.0, v_lead=3.0), 3.0) == 0.0  # not closing
    assert get_needed_brake(lead(4.0), 0.0) == 0.0  # at rest
    assert get_needed_brake(lead(12.0, v_lead=9.7), 10.0) == 0.0  # following, closing by noise

  def test_needs_a_sure_lead(self):
    assert get_needed_brake(lead(8.0, prob=0.3), 5.0) == 0.0
    assert get_needed_brake(lead(8.0, present=False), 5.0) == 0.0

  def test_kinematics(self):
    v = 5.0
    assert get_needed_brake(lead(15.0), v) == approx(v**2 / (2 * (15.0 - GAP - v * REACT_T)))

  def test_stops_that_ended_too_close(self):
    # recorded: the planner asked for -0.79 and the car was heading for 1.6 m
    assert get_needed_brake(lead(5.6, v_lead=1.39, a_lead=-0.47), 3.35) > 1.3
    # and uphill, where it asked for -0.96
    assert get_needed_brake(lead(21.0, v_lead=0.67, a_lead=-0.11), 6.97) > 1.3

  def test_bounded(self):
    assert get_needed_brake(lead(4.1), 8.0) == MAX_BRAKE
    assert get_needed_brake(lead(3.0), 0.5) <= 1.0  # crawling in close: no lurch

  def test_not_early(self):
    # 25 mph with a stopped car 120 m ahead, 11 mph with one 25 m ahead
    assert get_needed_brake(lead(120.0), 8.9) == 0.0
    assert get_needed_brake(lead(25.0), 5.0) < 0.15

  def test_leaves_speed_to_the_mpc(self):
    assert get_needed_brake(lead(30.0), 12.0) == 0.0

  def test_stops_with_room(self):
    for v, d in ((8.0, 25.0), (6.0, 15.0), (4.0, 10.0), (3.0, 8.0)):
      gap = stop(d, v)
      assert 3.0 < gap < 6.5, (v, d, gap)

  def test_ramps_and_resets(self):
    guard = StopGuard(0.05)
    assert guard.update((lead(6.0),), 5.0) == approx(-0.15)
    for _ in range(40):
      guard.update((lead(6.0),), 5.0)
    assert guard.brake > 2.5
    guard.reset()
    assert guard.update((lead(60.0),), 5.0) is None

  def test_worst_of_two_leads(self):
    guard = StopGuard(10.0)
    assert guard.update((lead(60.0), lead(15.0)), 5.0) == approx(-get_needed_brake(lead(15.0), 5.0))
