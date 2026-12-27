"""One lane change per signal.

comma's helper goes straight back to waiting for a nudge when a lane change is done and the blinker is still on, and one frame of a resting hand is enough for
the next one: just moved into a turn lane, the car would set off again. The same after a turn, when the blinker is still on as steering comes back. So a
signal is used up by its lane change, by going slower than lane changes are made at, and by steering that stops while it is on. The next one takes a new
signal. Switching steering on with the blinker already on still gets its lane change, as comma has it.
"""
from openpilot.selfdrive.controls.lib import desire_helper as commas
from openpilot.selfdrive.controls.lib.desire_helper import LaneChangeState


class NoSignal:
  """The car's state, with the blinkers off."""
  leftBlinker = rightBlinker = False

  def __init__(self, carstate):
    self._carstate = carstate

  def __getattr__(self, name):
    return getattr(self._carstate, name)


class DesireHelper(commas.DesireHelper):
  def __init__(self):
    super().__init__()
    self.signal: tuple[bool, bool] = (False, False)
    self.signal_used = False
    self.prev_lateral_active = False

  def update(self, carstate, lateral_active, lane_change_prob):
    signal = (carstate.leftBlinker, carstate.rightBlinker)
    on = signal[0] != signal[1]
    if signal != self.signal and (on or self.signal[0] != self.signal[1]):  # straight from one side to the other is a new one too
      self.signal_used = False
      self.prev_one_blinker = False
    self.signal = signal
    if on and (carstate.vEgo < commas.LANE_CHANGE_SPEED_MIN or (self.prev_lateral_active and not lateral_active)):
      self.signal_used = True
    self.prev_lateral_active = lateral_active

    was = self.lane_change_state
    super().update(NoSignal(carstate) if self.signal_used else carstate, lateral_active, lane_change_prob)
    if self.lane_change_state == LaneChangeState.laneChangeStarting and was != LaneChangeState.laneChangeStarting:
      self.signal_used = True
