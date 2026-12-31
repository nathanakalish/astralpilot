from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.turn_limit import CHANGE_T, HANDS_OFF_T, MUTE_T, PRESS_T, SHORT_T, TurnLimit, is_short_of_the_turn
from openpilot.common.test import OpenpilotTestCase


def car(angle, v=5.0, hands=True):
  return NS(steeringAngleDeg=angle, vEgo=v, steeringPressed=hands)


class TestTurnLimit(OpenpilotTestCase):
  def setup_method(self):
    self.t = TurnLimit()

  def step(self, CS, steering=True, short=False, saturated=False):
    self.t.update(CS, steering, short, saturated)
    return self.t.notice

  def test_from_letting_go_until_well_inside(self):
    for side in (1, -1):
      self.t = TurnLimit()
      assert [self.step(car(side * a, hands=False)) for a in (0, 70, 88, 89, 150, 85, 83, 88)] == [False, False, False, True, True, True, False, False]

  def test_quiet_while_the_driver_steers(self):
    assert not any(self.step(car(a)) for a in range(60, 140))  # 0.8 s of the driver turning the wheel
    assert not any(self.step(car(120, hands=False)) for _ in range(round(MUTE_T * 100) - 2)), "and letting it run back"
    assert [self.step(car(120, hands=False)) for _ in range(5)][-1], "still out there, and nobody has it"

  def test_a_flicker_is_not_steering(self):
    for a in range(60, 100):
      self.step(car(a, hands=a == 70))
    assert self.step(car(100, hands=False))

  def test_a_flicker_does_not_blank_it(self):
    assert all(self.step(car(120, hands=i % 120 > 113)) for i in range(500))

  def test_quiet_when_the_driver_just_took_the_wheel(self):
    for _ in range(300):
      self.step(car(75, hands=False))
    assert not any(self.step(car(a)) for a in range(75, 130))

  def test_quiet_parking_or_without_steering(self):
    assert not self.step(car(200, v=1.0, hands=False))
    assert self.step(car(200, hands=False))
    assert not self.step(car(200, hands=False), steering=False)

  def test_nobody_at_the_wheel(self):
    for _ in range(round(HANDS_OFF_T * 100) - 1):
      self.step(car(95, hands=False))
      assert not self.t.warning
    for _ in range(3):
      self.step(car(95, hands=False))
    assert self.t.warning
    self.step(car(95, v=0.5, hands=False))
    assert not self.t.warning, "stopped"
    self.step(car(95))
    assert not self.t.warning

  def test_short_of_the_turn(self):
    def warned(seconds, angle=30, **kw):
      out = []
      for _ in range(round(seconds * 100)):
        self.step(car(angle, hands=kw.get("hands", False)), short=kw.get("short", True), saturated=kw.get("saturated", True), steering=kw.get("steering", True))
        out.append(self.t.warning)
      return out
    out = warned(1.0)
    assert not any(out[:round(SHORT_T * 100)]) and all(out[round(SHORT_T * 100) + 1:]), "after a moment"
    assert not any(warned(1.0, short=False)) and not any(warned(1.0, saturated=False)) and not any(warned(1.0, steering=False))
    assert not any(warned(0.08) + warned(0.1, short=False) + warned(0.08)), "not from the lag of turning in"
    assert any(warned(1.0, angle=65, saturated=False)), "near the limit the controller never saturates"
    warned(0.02, hands=True)
    assert all(warned(1.0)[1:]), "a flicker does not mute"
    warned(PRESS_T + 0.05, hands=True)
    after = warned(MUTE_T + 0.5)
    assert not any(after[:round(MUTE_T * 100) - 1]) and all(after[round(MUTE_T * 100) + 1:]), "a press does"

  def test_a_lane_change_is_no_tight_turn(self):
    """Recorded: 59 mph, in a bend, the wheel at 5 deg and a hand on it"""
    def warned(seconds, angle, changing):
      out = []
      for _ in range(round(seconds * 100)):
        self.t.update(car(angle, v=26.0, hands=False), True, True, True, changing)
        out.append(self.t.warning)
      return out
    assert not any(warned(4.0, 5, True) + warned(CHANGE_T - 0.05, 5, False))
    assert warned(0.5, 5, False)[-1], "but after it"
    assert warned(0.5, 65, True)[-1], "nor does it hide a wheel that is turned far"

  def test_is_short(self):
    assert is_short_of_the_turn(0.010, 0.007, 15.0) and is_short_of_the_turn(-0.010, -0.007, 15.0)
    assert not is_short_of_the_turn(0.010, 0.009, 15.0)
    assert not is_short_of_the_turn(0.002, 0.001, 15.0), "hardly a turn"
