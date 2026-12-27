from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.lane_change import DesireHelper
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib import desire_helper as commas
from openpilot.selfdrive.controls.lib.desire_helper import LaneChangeDirection, LaneChangeState

OFF, PRE, STARTING = LaneChangeState.off, LaneChangeState.preLaneChange, LaneChangeState.laneChangeStarting
LEFT, RIGHT = {"left": True}, {"right": True}


class TestLaneChange(OpenpilotTestCase):
  def setup_method(self):
    self.dh = DesireHelper()

  def step(self, t=DT_MDL, mph=50, left=False, right=False, nudge=0, steering=True, prob=0.0):
    """nudge: 1 to the left, -1 to the right"""
    seen = []
    for _ in range(max(1, round(t / DT_MDL))):
      self.dh.update(NS(vEgo=mph * CV.MPH_TO_MS, leftBlinker=left, rightBlinker=right, steeringPressed=nudge != 0, steeringTorque=nudge * 100.,
                        leftBlindspot=False, rightBlindspot=False), steering, prob)
      seen.append(self.dh.lane_change_state)
    return seen

  def nudge(self, side, **kw):
    return self.step(nudge=1 if side is LEFT else -1, **side, **kw)

  def change(self, side):
    """Signal, nudge, and the model finishes it"""
    assert set(self.step(1.0, **side)) == {PRE}
    assert self.nudge(side) == [STARTING]
    assert set(self.step(3.0, prob=1.0, **side)) == {STARTING}

  def test_a_resting_hand_does_not_start_another(self):
    for side in (LEFT, RIGHT):
      self.step()
      self.change(side)
      for _ in range(20):
        assert set(self.step(0.3, **side)) == {OFF}
        assert self.nudge(side) == [OFF]
      assert self.dh.lane_change_direction == LaneChangeDirection.none

  def test_commas_would(self):
    self.dh = commas.DesireHelper()
    self.change(LEFT)
    self.step(0.3, **LEFT)
    assert self.nudge(LEFT) == [STARTING], "comma changed this: is ours still needed?"

  def test_a_new_signal_gets_a_new_change(self):
    self.change(LEFT)
    self.step(1.0, **LEFT)
    self.step()
    self.change(LEFT)
    self.step()
    self.change(RIGHT)

  def test_signaled_again_during_the_change(self):
    self.change(LEFT)
    self.step(prob=1.0)  # off for one frame
    self.step(0.5, prob=1.0, **LEFT)
    assert set(self.step(1.0, **LEFT)) == {PRE}
    assert self.nudge(LEFT) == [STARTING]
    self.step(3.0, prob=1.0, **LEFT)
    assert set(self.step(1.0, **LEFT)) == {OFF}

  def test_straight_to_the_other_side(self):
    self.change(LEFT)
    self.step(1.0, **LEFT)
    self.change(RIGHT)

  def test_the_other_side_during_the_change(self):
    self.change(LEFT)
    self.step(0.5, prob=1.0, **RIGHT)
    assert self.step(**RIGHT) == [PRE] and self.dh.lane_change_direction == LaneChangeDirection.right

  def test_hazards_are_no_signal(self):
    self.step(1.0, **LEFT)
    assert set(self.step(1.0, left=True, right=True)) == {OFF}
    self.step(1.0, **LEFT)
    assert self.dh.lane_change_state == PRE

  def test_a_signal_for_a_turn(self):
    self.step(1.0, mph=30, **LEFT)
    self.step(3.0, mph=12, **LEFT)
    assert set(self.step(3.0, mph=30, **LEFT)) == {OFF}
    self.step(mph=30)
    assert self.step(mph=30, **LEFT) == [PRE]

  def test_steering_that_stops_while_it_is_on(self):
    self.step(1.0, mph=24, **LEFT)
    self.step(1.0, mph=24, steering=False, **LEFT)
    assert set(self.step(2.0, mph=30, **LEFT)) == {OFF}

  def test_steering_switched_on_with_the_blinker_on(self):
    self.step(1.0, steering=False, **LEFT)
    assert self.step(**LEFT) == [PRE]

  def test_blindspot_and_time_are_commas(self):
    self.step(**LEFT)
    cs = NS(vEgo=25.0, leftBlinker=True, rightBlinker=False, steeringPressed=True, steeringTorque=100., leftBlindspot=True, rightBlindspot=False)
    self.dh.update(cs, True, 0.0)
    assert self.dh.lane_change_state == PRE
