from types import SimpleNamespace as NS

import numpy as np

from openpilot.common.test import OpenpilotTestCase
from openpilot.astralpilot.driving.soft_stop import END_BRAKE, FINISH_MAX, HARD_BP, MAX_SPEED, STILL_T, SoftStop, ease, get_travel

DT = 0.05


def lead(d_rel, present=True, prob=0.99, v=0.0):
  return NS(present=present, dRel=d_rel, modelProb=prob, vLead=v)


NONE = (lead(0.0, present=False), lead(0.0, present=False))


def stop(brake, d_rel=None, v=4.0, soft=True, lag=0.45):
  """A steady request to rest through the car's delay: (deceleration as the wheels stop, m covered)."""
  asked, a, x = [-brake] * round(lag / DT), -brake, 0.0
  while v > 0.0:
    leads = NONE if d_rel is None else (lead(d_rel - x), NONE[1])
    asked.append(ease(leads, v, a, -brake) if soft else -brake)
    a = asked[-1 - round(lag / DT)]
    v, x = v + a * DT, x + v * DT
  return -a, x


class TestSoftStop(OpenpilotTestCase):
  def test_softer_end_for_little_room(self):
    for brake in (0.8, 1.2, 1.6):
      hard, x_hard = stop(brake, soft=False)
      end, x = stop(brake)
      assert hard == brake
      assert end < max(0.55, 0.45 * brake), (brake, end)
      assert 0.0 <= x - x_hard < 0.75, (brake, x - x_hard)

  def test_never_harder_and_never_released(self):
    for v in np.linspace(0.0, 3.0, 13):
      for a_ego in (-2.0, -0.5, 0.3):
        for a in np.linspace(-3.5, 2.0, 23):
          out = ease(NONE, v, a_ego, a)
          assert out >= a and (out == a or out <= -END_BRAKE + 1e-6)

  def test_finishes_the_stop(self):
    # rolling at 1 mph 4.5 m behind a stopped car, asking for less than the converter's creep
    def out(leads, v, a, a_ego=0.0, standstill=False):
      s = SoftStop(DT)
      for _ in range(round(STILL_T / DT) + 1):  # the lead seen at rest, or not, on the way there
        s.update(leads, 1.5, a_ego, False, 0.0)
      return s.update(leads, v, a_ego, standstill, a)
    assert out((lead(4.5), NONE[0]), 0.45, -0.14) == -END_BRAKE
    assert out((lead(6.5), NONE[0]), 0.45, -0.14) == -END_BRAKE
    assert out(NONE, 0.45, -0.14, a_ego=-0.2) == -END_BRAKE  # a light or a sign
    assert out((lead(10.0), NONE[0]), 0.45, -0.14, a_ego=-0.2) == -END_BRAKE  # a car stands beyond the line
    for leads, v, a in (((lead(4.5), NONE[0]), 0.45, 0.2),  # moving off
                        ((lead(4.5, v=0.25), NONE[0]), 0.45, -0.14),  # creeping along with it
                        ((lead(8.0), NONE[0]), 0.45, -0.14),  # still closing up
                        (NONE, 0.45, -0.05), (NONE, 0.45, -0.14),  # hardly asked to stop; not slowing
                        ((lead(4.5), NONE[0]), 0.9, -0.14)):
      assert out(leads, v, a) == a
    # the speed filter rings around zero at rest: that is no rolling
    assert out((lead(4.4), NONE[0]), 1e-4, -0.05, standstill=True) == -0.05

  def test_finishing_goes_on_until_it_stands_or_the_lead_moves(self):
    s = SoftStop(DT)
    def step(d, v, a, v_lead=0.0, standstill=False):
      return s.update((lead(d, v=v_lead), NONE[0]), v, -0.1, standstill, a)
    for _ in range(round(STILL_T / DT) + 1):
      step(6.9, 0.45, -0.14)
    asks = [step(d, 0.4, a) for d, a in ((7.4, 0.05), (6.8, -0.1)) * 40]  # noise in the distance, the planner turning back and forth
    assert np.all(np.diff(asks) <= 0.0) and asks[0] < -END_BRAKE and asks[-1] == -FINISH_MAX
    assert step(4.4, 0.4, 0.4, v_lead=0.5) == 0.4
    step(4.5, 0.45, -0.14)
    assert step(4.5, 0.1, 0.3, standstill=True) == 0.3 and s.finish == 0.0
    step(4.5, 0.45, -0.14)
    s.reset()
    assert step(4.5, 0.45, 0.3) == 0.3

  def test_no_more_brakes_while_it_slows(self):
    """Most stops ended with a grab: more brakes in the last half second, for a car that was slowing as it should"""
    def asks(a_ego):
      s = SoftStop(DT)
      return [s.update((lead(4.2), NONE[0]), 0.45, a_ego, False, -0.15) for _ in range(20)]
    assert asks(-0.4) == [-END_BRAKE] * 20
    assert asks(-0.05)[-1] < -0.4, "one that rolls on gets them"

  def test_a_creeping_lead_is_not_at_rest(self):
    # recorded: one at 0.5 mph reads 0.1 m/s for a frame
    s = SoftStop(DT)
    for i in range(200):
      v_lead = 0.1 if i % 9 == 0 else 0.25
      assert s.update((lead(6.0, v=v_lead), NONE[0]), 0.5, -0.1, False, -0.14) == -0.14
    # with the room used up it does not wait
    assert s.update((lead(4.4, v=0.1), NONE[0]), 0.5, -0.1, False, -0.14) == -END_BRAKE

  def test_ends_a_slow_roll_near_a_standing_lead(self):
    # rolling at 1.6 mph on a light request
    s = SoftStop(DT)
    for _ in range(round(STILL_T / DT) + 1):
      assert s.update((lead(4.4), NONE[0]), 0.72, 0.0, False, -0.2) in (-0.2, -END_BRAKE)
    assert s.finish > 0.0
    s = SoftStop(DT)
    for _ in range(40):
      assert s.update((lead(5.5), NONE[0]), 0.72, 0.0, False, -0.2) == -0.2  # not there yet
      assert s.finish == 0.0

  def test_with_no_lead_a_go_ends_it(self):
    s = SoftStop(DT)
    s.update(NONE, 0.45, -0.2, False, -0.3)
    assert s.update(NONE, 0.4, -0.2, False, 0.1) < -END_BRAKE
    assert s.update(NONE, 0.4, -0.2, False, 0.3) == 0.3

  def test_only_near_rest(self):
    assert ease(NONE, MAX_SPEED, -1.5, -1.5) == -1.5
    assert ease(NONE, 10.0, -1.5, -1.5) == -1.5

  def test_not_when_it_matters(self):
    assert ease(NONE, 1.0, -1.5, HARD_BP[0]) == HARD_BP[0]
    for leads in ((lead(3.5), NONE[0]), (NONE[0], lead(3.5)), (lead(3.5, prob=0.4), NONE[0])):  # no room to spare
      assert ease(leads, 1.0, -1.0, -1.2) == -1.2

  def test_room_is_kept(self):
    # stopping 4.0 m behind a lead without easing: still 3.2 m or more with it
    for brake in (0.8, 1.2, 1.6):
      _, x_hard = stop(brake, soft=False)
      _, x = stop(brake, d_rel=x_hard + 4.0)
      assert x_hard + 4.0 - x > 3.2

  def test_travel(self):
    v, x = 1.5, 0.0
    while v > 0.0:
      x += v * 0.001
      v -= (END_BRAKE + 0.9 * v) * 0.001
    assert abs(get_travel(1.5) - x) < 0.01
