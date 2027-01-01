import itertools
import random
from types import SimpleNamespace as NS

from openpilot.astralpilot import driving
from openpilot.astralpilot.driving.limit_cruise import (ASK, AUTOMATIC, FORGET_T, HELD_T, HIGHEST, HOLD, JUST_SET_T, NO_HINT, OFF, OFFER_T,
                                                        OFFSETS, OLD_T, PRESS, QUESTION, RES, SET, SETTLE_T, Choice, Limit, LimitCruise, RoadLimit,
                                                        SetSpeed)
from openpilot.astralpilot.driving.tests.near import approx
from openpilot.cereal import messaging
from opendbc.car.structs import car
from opendbc.car.subaru.impreza_2020.cruise_taps import CruiseTaps
from opendbc.car.subaru.impreza_2020.low_set_speed import LowSetSpeed
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.common.test import OpenpilotTestCase

ButtonType = car.CarState.ButtonEvent.Type


class TheCars:
  """Its own set speed: a tap goes to the next 5, a held button by 1, SET takes the present speed when it switches cruise on or the car is faster on the gas.
  It shows 0.2 s later, and is never under 20"""
  def __init__(self):
    self.number, self.engaged, self.shown, self.t = 0, False, [0] * 20, 0.0

  def step(self, button: int, was: int, v: float, gas: bool = False) -> int:
    self.t = self.t + DT_CTRL if button else self.t
    if button and not was:
      self.t = 0.0
      self.counts = self.engaged
    if button and not self.engaged and not self.counts and self.t > 0.05:
      self.engaged = True
      self.number = max(round(v), 20) if button == SET or not self.number else self.number
    step = round((self.t - 0.77) / 0.75, 2)
    if button and self.counts and step >= 0 and step % 1 == 0:
      self.number = max(self.number + button, 20)
    if was and not button and self.counts and step < 0:
      down = round(v) if gas and v > self.number else max((-(-self.number // 5) - 1) * 5, 20)
      self.number = down if was == SET else (self.number // 5 + 1) * 5
    self.shown = [*self.shown[1:], self.number]
    return self.shown[0]


class Drive:
  def __init__(self, mode=AUTOMATIC, offset=5, percent=False, limit=35.0, v=35.0):
    self.cars, self.law, self.road = TheCars(), SetSpeed(), RoadLimit()
    self.law.wanted = Choice(mode, offset, percent)
    self.limit: float | None = limit
    self.told: Limit | None = None
    self.freeway, self.calm, self.gas, self.main, self.news, self.v = False, True, False, True, True, v
    self.button, self.n, self.number = 0, 0, 0
    self.on_screen = True  # nothing else is
    self.seen: list[int] = []
    self.run(2.0)

  def step(self, button: int = 0) -> int:
    shown = self.cars.step(button, self.button, self.v, self.gas)
    events = [] if button == self.button else [(self.button, False)] if not button else [(button, True)]
    self.button = button
    self.n += 1
    is_new = self.news and self.n % 40 == 0
    if is_new:
      self.told = None if self.limit is None else Limit(self.limit, self.freeway)
    road = self.road.update(self.told, is_new)
    if not self.main:
      self.cars.number, self.cars.engaged, self.cars.shown, shown = 0, False, [0] * 20, 0
    self.number = self.law.update(self.main, self.cars.engaged, shown, events, self.v, self.gas, self.calm, road,
                                  self.on_screen and self.law.offer is not None)
    assert self.number <= (shown or self.cars.number) or not self.cars.engaged, "the engine computer would switch cruise off"
    self.seen.append(self.number)
    return self.number

  def run(self, seconds: float, button: int = 0) -> int:
    for _ in range(round(seconds * 100)):
      self.step(button)
    return self.number

  def press(self, button: int, seconds: float = 0.15, wait: float = 1.5) -> int:
    self.run(seconds, button)
    return self.run(wait)

  def set(self, most: int = 80) -> int:
    """SET, and the car's own number is still up there from before"""
    self.press(SET)
    self.cars.number, self.cars.shown = most, [most] * 20
    return self.run(0.1)

  def beyond(self) -> int:
    """RES held for one step"""
    return self.press(RES, seconds=1.0)

  def brake(self) -> int:
    self.cars.engaged = False
    return self.run(1.0)

  def drive_into(self, limit: float | None, seconds: float = 3.0, freeway: bool = False) -> int:
    self.limit, self.freeway = limit, freeway
    return self.run(seconds)

  @property
  def offered(self) -> int:
    return self.law.offer.number if self.law.offer is not None and not self.law.offer.more else 0


class TestChoice(OpenpilotTestCase):
  def test_every_offset(self):
    assert [Choice(AUTOMATIC, o).set_speed(45.0) for o in OFFSETS] == [30, 35, 40, 45, 50, 55, 60]
    assert [Choice(AUTOMATIC, o, True).set_speed(50.0) for o in OFFSETS] == [43, 45, 48, 50, 53, 55, 58]
    assert Choice(AUTOMATIC, 10, True).set_speed(35.0) == 39 and Choice(AUTOMATIC, 15, True).set_speed(60.0) == 69

  def test_never_nothing_and_never_too_much(self):
    """0 would be no set speed at all, and the car would go on without one"""
    for limit in (1.0, 5.0, 10.0, 15.0, 20.0):
      for percent in (False, True):
        assert 5 <= Choice(AUTOMATIC, -15, percent).set_speed(limit) <= limit or limit < 5
    assert Choice(AUTOMATIC, 15).set_speed(85.0) == HIGHEST == 90

  def test_a_limit_in_kmh(self):
    assert Choice(AUTOMATIC, 0).set_speed(80 * CV.KPH_TO_MPH) == 50 and Choice(AUTOMATIC, 5).set_speed(100 * CV.KPH_TO_MPH) == 67

  def test_the_settings(self):
    params = Params()
    assert Choice.read(params) == Choice(OFF, 0, False), "off, and at the limit, until somebody changes it"
    for key, value in (("SpeedLimitCruise", 2), ("SpeedLimitOffset", 6), ("SpeedLimitOffsetUnit", 1)):
      params.put(key, value, block=True)
    assert Choice.read(params) == Choice(AUTOMATIC, 15, True)
    params.put_bool("IsMetric", True, block=True)
    assert Choice.read(params).mode == OFF, "the car's rules are only known in mph"
    params.put_bool("IsMetric", False, block=True)
    for key, value in (("SpeedLimitCruise", 7), ("SpeedLimitOffset", -1), ("SpeedLimitOffsetUnit", 9)):
      params.put(key, value, block=True)
    assert Choice.read(params) == Choice(OFF, 0, False)


class TestRoadLimit(OpenpilotTestCase):
  def test_it_has_to_last(self):
    road = RoadLimit()

    def told(mph: float | None, seconds: float, speaks: bool = True) -> list:
      return [road.update(None if mph is None else Limit(mph), speaks and i % 40 == 0) for i in range(round(seconds * 100))]
    first = told(35.0, 3.0)
    assert first.index(Limit(35.0)) == approx(SETTLE_T * 100, abs=2)
    assert set(told(25.0, 0.8)) == {Limit(35.0)} and set(told(35.0, 3.0)) == {Limit(35.0)}, "a crossing road for a moment"
    assert told(45.0, 2.0)[-1] == Limit(45.0)
    assert told(None, 0.02)[-1] is None, "unknown at once"
    assert told(45.0, 0.5)[-1] is None and told(45.0, 1.0)[-1] == Limit(45.0)
    silence = told(45.0, 3.0, speaks=False)
    assert silence[0] is not None and silence.index(None) == approx(OLD_T * 100, abs=60), "the map has died, or there is no GPS"


class TestSetSpeed(OpenpilotTestCase):
  def test_off(self):
    """The car's own number, frame by frame"""
    d = Drive(OFF)
    for button in (SET, RES, RES, SET, RES):
      d.press(button)
      d.drive_into(25.0)
      d.drive_into(55.0)
      assert set(d.seen[-600:]) == {d.cars.number} and not d.offered and d.law.number == 0

  def test_automatic(self):
    d = Drive()
    assert d.set() == 35, "what the driver sets is what it is set to"
    assert d.run(20.0) == 35
    assert d.drive_into(45.0) == 50 and d.law.by_map
    assert d.drive_into(25.0) == 30 and d.law.by_map
    assert not d.offered and d.cars.number == 80, "the car's stays behind"

  def test_ask_first(self):
    d = Drive(ASK)
    d.set()
    assert d.drive_into(25.0) == 30 and not d.offered, "slower by itself"
    assert d.drive_into(45.0) == 30 and d.offered == 50
    assert d.press(RES) == 50 and not d.offered and not d.law.by_map
    assert d.press(RES) == 50 and d.law.hint == HOLD, "that is what the limit allows"

  def test_no_answer(self):
    d = Drive(ASK)
    d.set()
    d.drive_into(45.0)
    assert d.offered == 50 and d.run(OFFER_T) == 35 and not d.offered
    assert d.press(RES) == 40, "too late for that: a tap"
    assert d.run(30.0) == 40 and not d.offered, "asked once"

  def test_no(self):
    d = Drive(ASK)
    d.set()
    d.drive_into(45.0)
    assert d.press(SET) == 30 and not d.offered

  def test_answered_with_a_long_press(self):
    d = Drive(ASK)
    d.set()
    d.drive_into(45.0)
    assert d.press(RES, seconds=3.0) == 50

  def test_a_new_limit_ends_the_question(self):
    d = Drive(ASK)
    d.set()
    d.drive_into(45.0)
    assert d.offered == 50 and d.drive_into(55.0) == 35 and d.offered == 60
    assert d.drive_into(25.0) == 30 and not d.offered

  def test_a_press_that_is_no_answer(self):
    """They were at the buttons anyway, and can't have seen the question yet"""
    d = Drive(ASK)
    d.set()
    d.limit = 45.0
    while not d.offered:
      d.step()
    assert d.press(RES, wait=0.5) == 40 and not d.offered
    assert d.run(1.2) == 40 and d.offered == 50, "asked again once they are done"
    d.run(0.5)
    assert d.press(RES) == 50

  def test_a_question_nobody_could_see(self):
    """A warning is on the screen"""
    d = Drive(ASK)
    d.set()
    d.on_screen = False
    d.drive_into(45.0, 10.0)
    assert d.offered == 50 and d.press(RES) == 40, "a tap like any other"
    d.run(5.0)
    assert d.offered == 50
    d.on_screen = True
    assert d.run(1.0) == 40 and d.press(RES) == 50
    d = Drive(ASK)
    d.set()
    d.on_screen = False
    assert d.drive_into(45.0, FORGET_T - 1.0) == 35 and d.offered
    assert d.run(5.0) == 35 and not d.offered

  def test_nothing_happens_while_they_are_at_the_buttons(self):
    d = Drive(ASK, limit=30.0)
    d.press(SET)
    d.limit = 45.0
    for _ in range(6):
      d.press(RES, wait=0.5)
      assert not d.offered
    assert d.number == 50 and d.run(3.0) == 50 and not d.offered and d.cars.number == 65
    d = Drive(AUTOMATIC, limit=30.0)
    d.set()
    d.limit = 20.0
    d.run(3.0, RES)
    assert d.number > 35 and d.run(0.9) > 35 and d.run(0.3) == 25

  def test_no_while_it_waits_for_a_straight_road(self):
    d = Drive()
    d.set()
    d.calm = False
    assert d.drive_into(55.0) == 35 and d.press(SET) == 30 and d.press(SET) == 25
    d.calm = True
    assert d.run(60.0) == 25, "they have said how fast"
    d = Drive()
    d.set()
    d.calm = False
    d.drive_into(55.0)
    assert d.press(RES) == 40
    d.calm = True
    assert d.run(3.0) == 60, "faster is what they want, too"

  def test_no_while_it_waits_for_the_buttons(self):
    for taps in (1, 2, 3, 4):
      for wait in (0.2, 0.4, 0.8):
        d = Drive(v=60.0)
        d.press(SET)
        d.run(JUST_SET_T)
        d.limit = 55.0
        while d.law.road != Limit(55.0):  # at the buttons as it begins to count
          d.press(SET, 0.05, 0.05)
          d.press(RES, 0.05, 0.05)
        number = d.number
        for _ in range(taps):
          d.press(SET, wait=wait)
        assert number > d.number == d.run(60.0), (taps, wait)
    d = Drive()
    d.press(SET)
    d.run(JUST_SET_T)
    d.limit = 55.0
    d.run(1.2, SET)
    d.run(4.0, SET)
    assert d.run(30.0) < 35, "held"

  def test_a_limit_found_right_after_set(self):
    """At the start of a drive the map takes a while"""
    for v, limit, offset in ((25.0, 25.0, 15), (50.0, 45.0, 0)):
      d = Drive(offset=offset, limit=None, v=v)
      assert d.set() == v and d.drive_into(limit, 20.0) == v
      assert d.drive_into(35.0) == 35 + offset

  def test_a_big_drop_on_a_freeway(self):
    for mode in (ASK, AUTOMATIC):
      d = Drive(mode, limit=60.0, v=65.0)
      d.press(SET)
      assert d.drive_into(50.0, freeway=True) == 65 and d.offered == 55
      assert d.press(SET) == 55 and not d.offered
      d = Drive(mode, limit=60.0, v=65.0)
      d.press(SET)
      assert d.drive_into(55.0, freeway=True) == 60, "5 is nothing"
      assert d.drive_into(35.0, freeway=False) == 40, "off the freeway"
      d = Drive(mode, limit=45.0, v=50.0)
      d.press(SET)
      assert d.drive_into(35.0, freeway=True) == 40, "a main road in a town"

  def test_by_hand_until_the_limit_changes(self):
    d = Drive()
    d.set()
    assert d.press(RES) == 40 and d.beyond() == 41
    assert d.press(RES) == 45 and d.run(60.0) == 45 and d.law.hint == NO_HINT
    d.drive_into(None)
    assert d.drive_into(35.0) == 45, "a gap in the map is no new limit"
    d.brake()
    assert d.press(RES) == 45, "and a stop isn't one either"
    assert d.drive_into(25.0) == 30

  def test_switched_on_at_the_sign(self):
    for limit, v, offset, then in ((55.0, 25.0, 5, 25.0), (35.0, 50.0, 0, 45.0), (65.0, 35.0, 5, 35.0)):
      d = Drive(offset=offset, limit=limit, v=v)
      assert d.press(SET) == v and d.drive_into(then, 20.0) == v, "SET means this speed"
    d = Drive(limit=55.0, v=25.0)
    d.set()
    d.run(JUST_SET_T)
    assert d.drive_into(25.0) == 30

  def test_set_just_before_the_sign(self):
    d = Drive(offset=0)
    d.set()
    assert d.beyond() == 36
    for _ in range(3):
      d.press(RES, wait=0.5)
    assert d.number == 50 and d.drive_into(45.0) == 45, "past a limit is past that one"
    assert d.press(RES) == 45 and d.law.hint == HOLD
    assert d.drive_into(55.0) == 55 and d.press(RES) == 55, "and with the next one it stops at the limit again"
    d = Drive(offset=0)
    d.set()
    assert d.beyond() == 36 and d.press(RES) == 40 and d.drive_into(45.0) == 45, "but all of the way"
    d = Drive(offset=0, limit=35.0, v=30.0)
    d.press(SET)
    assert [d.press(RES, wait=0.5) for _ in range(5)][-1] == 35 and d.drive_into(45.0) == 45, "taps aren't for more than the limit"
    d = Drive(offset=5)
    d.press(SET)
    assert [d.press(SET) for _ in range(3)] == [30, 25, 20] and d.drive_into(25.0) == 20
    d = Drive(offset=5)
    d.set()
    assert [d.press(SET) for _ in range(3)][-1] == 20
    d.run(JUST_SET_T)
    assert d.drive_into(25.0) == 30, "long ago"
    d = Drive(offset=5)
    d.set()
    d.press(SET)
    assert d.drive_into(45.0) == 50, "slower, and then the limit goes up: that wasn't meant for it"

  def test_resume(self):
    """The limit has changed while cruise was off"""
    d = Drive()
    d.set()
    d.brake()
    assert d.drive_into(45.0) == 35, "nothing changes while it is off"
    assert d.press(RES) == 50
    d.brake()
    d.drive_into(25.0)
    assert d.press(RES) == 30
    d = Drive(ASK)
    d.set()
    d.brake()
    d.drive_into(45.0)
    assert d.press(RES) == 35 and d.offered == 50
    d.brake()
    assert not d.offered
    assert d.press(RES) == 35 and d.offered == 50, "asked again"

  def test_set_again(self):
    """SET means this speed, whatever the limit has done in the meantime"""
    d = Drive()
    d.press(SET)
    d.brake()
    d.drive_into(45.0)
    d.v = 41.0
    assert d.press(SET) == 41 and d.run(30.0) == 41

  def test_resume_without_a_number(self):
    d = Drive()
    assert d.press(RES) == 35 and d.law.hint == PRESS, "at the present speed, which is all the car's number allows"
    assert d.press(RES) == 40

  def test_a_limit_that_is_found_later(self):
    d = Drive(limit=None)
    assert d.set() == 35 and d.run(20.0) == 35
    assert d.drive_into(45.0) == 50

  def test_no_news(self):
    d = Drive()
    d.set()
    d.drive_into(45.0)
    d.news = False
    d.limit = 25.0
    assert d.run(30.0) == 50
    d.news = True
    assert d.run(3.0) == 30

  def test_faster_only_on_a_straight_road(self):
    d = Drive()
    d.set()
    d.calm = False
    assert d.drive_into(45.0, 10.0) == 35
    d.calm = True
    assert d.run(0.5) == 50
    d.calm = False
    assert d.drive_into(25.0) == 30, "slower at once"
    assert d.drive_into(45.0) == 30 and d.drive_into(25.0) == 30, "never got that far"

  def test_never_the_cars_number(self):
    """With 75 left in it, no way out of a slow street may end there"""
    def slow_street(mode=AUTOMATIC) -> Drive:
      d = Drive(mode, limit=65.0, v=75.0)
      d.press(SET)
      assert d.number == 75
      d.v = 25.0
      assert d.drive_into(25.0) == 30 and d.cars.number == 75
      return d
    d = slow_street()
    d.drive_into(None, 20.0)
    d.news = False
    d.run(20.0)
    assert set(d.seen[-4000:]) == {30}
    d = slow_street()
    d.brake()
    d.press(RES)
    assert set(d.seen[-250:]) == {30}
    assert d.press(SET) == 25 and d.press(RES) == 30 and d.press(RES) == 30 and d.cars.number > 70
    # the setting: off, for a moment on the way to the next one, or for good
    for off in ("on the way", "paused", "a moment"):
      d = slow_street()
      if off != "on the way":
        d.brake()
      d.law.wanted = Choice(OFF)
      d.run(0.6)
      if off == "a moment":
        d.law.wanted = Choice(ASK, 5)
      d.run(5.0)
      if off == "on the way":
        assert d.drive_into(55.0) == 30, "it counts at once"
        d.brake()
      d.limit = None
      d.press(RES)
      assert set(d.seen[-900:]) == {30}, off
      assert d.press(RES) == 35 and d.press(SET) == 30 and d.press(SET, seconds=0.78 + 0.5 * 0.75) == 29
      d.brake()
      d.v = 40.0
      assert d.press(SET) == 40 and max(d.seen[-165:]) == 40, "not even for a moment"
    for wait in (0.03, 0.1, 0.2, 0.3, 0.6):
      d = slow_street()
      d.brake()
      d.press(SET, seconds=0.1, wait=wait)
      d.press(RES)
      assert max(d.seen[-250:]) == 30 == d.number, wait
    # cruise comes on, and nobody has seen a button
    d = slow_street()
    d.brake()
    d.cars.engaged = True
    assert d.run(5.0) == 30

  def test_off_and_back_at_the_cars_number(self):
    d = Drive()
    d.set()
    d.drive_into(45.0)
    assert d.number == 50 and d.cars.number == 80
    d.law.wanted = Choice(OFF)
    assert d.press(SET) == 45 and d.law.number == 45 and d.cars.number == 75
    d.brake()
    d.v = 52.0
    assert d.press(SET) == 52 and d.law.number == 0, "SET: from here on it is the car's"
    assert d.press(RES) == 55 == d.cars.number and d.law.hint == NO_HINT
    d = Drive()
    d.press(SET)
    d.drive_into(25.0)
    d.law.wanted = Choice(OFF)
    assert d.press(SET) == 25 and d.cars.number == 30
    d.cars.number = 25
    assert d.run(1.0) == 25 and d.law.number == 0, "or as soon as the two agree"

  def test_a_choice_while_cruise_is_on(self):
    d = Drive()
    d.set()
    d.law.wanted = Choice(OFF)
    d.run(0.5)
    d.law.wanted = Choice(ASK, 15)
    assert d.drive_into(45.0) == 35 and d.offered == 50, "less by itself counts at once, another offset doesn't"
    d.law.wanted = Choice(OFF)
    assert d.run(0.1) == 35 and not d.offered
    d = Drive(ASK)
    d.set()
    d.law.wanted = Choice(AUTOMATIC, 5)
    assert d.drive_into(45.0) == 35 and d.offered == 50, "more by itself waits for the next RES"
    d.brake()
    assert d.press(RES) == 50 and not d.offered
    # once around, as the button on the screen does, and back later on another road
    for there in (45.0, 65.0):
      d = Drive(limit=45.0, v=40.0)
      d.set()
      for mode in (OFF, ASK, AUTOMATIC):
        d.law.wanted = Choice(mode, 5)
        d.run(1.0)
        if mode == OFF:
          d.drive_into(there, 5.0)
      assert d.run(20.0) == 40 and not d.offered
      assert d.drive_into(55.0) == 60, "the next one counts"

  def test_the_cars_message_is_missing_for_a_moment(self):
    d = Drive(limit=65.0, v=75.0)
    d.press(SET)
    d.drive_into(25.0)
    assert d.law.update(True, True, 0, [], 30.0, False, True, None, False) == 30

  def test_the_main_switch(self):
    d = Drive()
    d.press(SET)
    d.drive_into(45.0)
    d.main = False
    assert d.run(1.0) == 0 and d.law.number == 0
    d.main = True
    assert d.run(1.0) == 0 and d.press(SET) == 35

  def test_another_choice_counts_from_the_next_resume(self):
    d = Drive(offset=0)
    d.set()
    assert d.drive_into(45.0) == 45
    d.law.wanted = Choice(AUTOMATIC, 10, False)
    assert d.run(5.0) == 45
    d.brake()
    assert d.press(RES) == 55

  def test_held(self):
    d = Drive()
    d.set()
    d.drive_into(45.0)
    assert d.press(RES, seconds=0.78 + 2.5 * 0.75) == 53
    assert d.press(SET, seconds=60.0) == 5
    assert d.press(RES) == 10

  def test_set_on_the_gas(self):
    d = Drive()
    d.set()
    d.drive_into(45.0)
    d.v, d.gas = 57.0, True
    assert d.press(SET) == 57
    d.gas = False
    d.run(1.0)
    assert d.press(SET) == 55

  def test_the_buttons_while_cruise_comes_on(self):
    """Held for long, and a second one right after: the car's own number has all of it"""
    d = Drive()
    assert d.press(SET, seconds=0.5) == 35
    d = Drive()
    d.press(SET, wait=0.2)
    assert d.press(RES) == 40 and d.law.number == 40
    for wait in (0.1, 0.2, 0.4, 0.7, 1.0, 2.0):
      for v, at_most in ((35.0, 40), (43.0, 43)):
        d = Drive(v=v)
        d.press(SET, seconds=0.1, wait=0.1)
        for _ in range(7):
          d.press(RES, seconds=0.1, wait=wait)
        assert d.run(5.0) == at_most == max(d.seen) and d.cars.number >= 70, f"{wait} their number for a faster road, and not for this one"
        d.v = 30.0
        assert d.drive_into(55.0) == 60 and d.law.hint == NO_HINT
    for wait in range(5, 90, 5):
      for taps in ((RES,), (SET,), (RES, RES), (SET, SET), (RES, SET)):
        d = Drive(ASK, limit=None)
        for button in (SET, *taps):
          d.press(button, seconds=0.1, wait=wait / 100)
        assert d.run(2.0) == d.cars.number, (wait, taps)


class TestAtMostTheCars(OpenpilotTestCase):
  """The engine computer switches cruise off for the rest of the drive when the car accelerates past its own set speed. Drive.step() looks at every frame"""
  def test_the_limit_allows_more(self):
    d = Drive()
    assert d.press(SET) == 35 and d.run(15.0) == 35 and d.law.hint == NO_HINT
    assert d.drive_into(45.0) == 35 and d.law.hint == PRESS and not d.offered
    assert d.press(RES) == 40 and d.law.hint == PRESS and not d.law.by_map, "it stays up: there is more"
    assert d.press(RES) == 45 and d.law.hint == PRESS
    assert d.press(RES) == 50 == d.cars.number and d.law.hint == NO_HINT, "there"
    assert d.press(RES) == 50 and d.law.hint == HOLD
    assert d.run(HELD_T) == 50 and d.law.hint == NO_HINT
    assert d.drive_into(25.0) == 30 and d.drive_into(45.0) == 50 and d.law.hint == NO_HINT, "from now on by itself"
    assert d.drive_into(65.0) == 55 == d.cars.number and d.law.by_map and d.law.hint == PRESS, "as far as it goes"

  def test_the_hint_goes(self):
    d = Drive()
    d.press(SET)
    d.drive_into(45.0)
    assert d.law.hint == PRESS and d.run(OFFER_T) == 35 and d.law.hint == NO_HINT
    assert d.run(60.0) == 35 and d.law.hint == NO_HINT, "once"
    assert d.press(RES) == 40 and d.law.hint == NO_HINT
    for way_out in (lambda d: d.press(SET), lambda d: d.drive_into(25.0), lambda d: d.brake()):
      d = Drive()
      d.press(SET)
      d.drive_into(45.0)
      way_out(d)
      assert d.law.hint == NO_HINT
    assert d.press(RES) == 35 and d.law.hint == PRESS, "cruise is back on, and there still is more"

  def test_held(self):
    """RES held goes past the limit, which is meant. The way there may be long"""
    d = Drive()
    d.press(SET)
    assert d.press(RES, seconds=0.78 + 7.5 * 0.75) == 43 and d.law.hint == NO_HINT
    assert d.press(RES) == 45 and d.press(RES) == 50 and d.run(30.0) == 50
    assert d.press(SET) == 45 and d.press(SET) == 40 and d.press(RES) == 40 and d.law.hint == HOLD, "back at the limit"

  def test_ask_first(self):
    d = Drive(ASK)
    d.press(SET)
    d.press(RES)
    assert d.drive_into(25.0) == 30 and d.drive_into(55.0) == 30 and d.offered == 40, "as much as one press gives"
    assert d.press(RES) == 40 and not d.offered and d.law.hint == PRESS
    assert d.press(RES) == 45 and d.press(RES) == 50 and d.press(RES) == 55 and d.press(RES) == 60 and d.law.hint == NO_HINT

  def test_a_limit_that_comes_back(self):
    """What they do while it isn't known is for the car's number, too"""
    d = Drive()
    d.press(SET)
    d.drive_into(None)
    for _ in range(6):
      d.press(RES)
    assert d.number == 65 and d.law.hint == NO_HINT
    assert d.drive_into(35.0) == 40 and d.law.by_map
    d = Drive(limit=None)
    d.press(SET, seconds=0.1, wait=0.1)
    for _ in range(6):
      d.press(RES, seconds=0.1, wait=0.1)
    assert d.run(1.0) == 65 and d.drive_into(35.0) == 40
    d = Drive()
    d.press(SET)
    assert d.press(RES) == 40 and d.beyond() == 41 and d.press(RES) == 45
    d.drive_into(None)
    assert d.press(RES) == 50 and d.drive_into(35.0) == 50, "they had gone past it before"
    d = Drive(limit=65.0, v=65.0)
    d.set()
    for _ in range(4):
      d.press(SET)
    assert d.run(30.0) == 45
    d.drive_into(None)
    assert d.press(RES) == 50 and d.drive_into(65.0) == 50 == d.run(30.0), "rain, say: slower than the limit is still what they have chosen"
    assert d.drive_into(55.0) == 60, "until there is another one"

  def test_the_hints_are_true(self):
    d = Drive()
    d.set()
    assert d.press(RES) == 40 and d.press(RES) == 40 and d.law.hint == HOLD
    assert d.press(SET, wait=0.3) == 35 and d.law.hint == NO_HINT, "a tap would do"
    assert d.press(RES, wait=0.3) == 40 and d.law.hint == NO_HINT
    d.calm = False
    d.limit = 55.0
    d.run(0.2)
    assert d.press(RES, wait=1.4) == 40 and d.law.by_limit == 60 and d.law.hint == NO_HINT

  def test_set_on_the_gas_just_under_the_cars_number(self):
    d = Drive(limit=50.0, v=55.0)
    d.set(60)
    d.v, d.gas = 58.0, True
    assert d.press(SET) == 55 == d.cars.number and d.law.hint == HOLD, "to the car that was a tap down"
    d.gas = False
    assert d.beyond() == 56 and d.press(RES) == 60
    d.v, d.gas = 63.0, True
    assert d.press(SET) == 63 == d.cars.number and d.law.hint == NO_HINT

  def test_res_held_right_after_set(self):
    d = Drive(v=45.0)
    d.press(SET, wait=0.2)
    assert d.press(RES, seconds=2.6) == 48 and d.law.hint == NO_HINT and d.press(RES) == 50
    d = Drive()
    d.press(SET, seconds=0.1, wait=0.1)
    for _ in range(6):
      d.press(RES, seconds=0.1, wait=0.1)
    assert d.press(RES, seconds=1.0) == 41 and d.cars.number > 60, "from the limit on, not from the car's number"

  def test_taps_right_after_set_in_a_slow_street(self):
    """With what gives the numbers under 20 between the car and this"""
    for v, limit in ((12.0, 15.0), (8.0, 10.0), (18.0, 20.0)):
      for wait in (0.15, 0.3, 0.5, 1.0):
        d, low = Drive(offset=0, limit=limit, v=v), LowSetSpeed()
        cars = d.cars.step

        def step(button: int, was: int, v: float, gas: bool = False, cars=cars, low=low, d=d) -> int:
          return low.update(True, d.cars.engaged, button == SET, button == RES, cars(button, was, v, gas), v * CV.MPH_TO_MS, gas)
        d.cars.step = step
        d.press(SET, seconds=0.1, wait=wait)
        for _ in range(4):
          d.press(RES, seconds=0.1, wait=wait)
        assert d.run(2.0) == limit == max(d.seen), (v, wait, d.number)

  def test_nothing_gets_at_what_is_left_in_the_car(self):
    """SET, and a row of quick taps for later: 70 in the car, 40 on the dash. Whatever comes next, only the driver or a limit gets the car over 40"""
    def quick(d: Drive) -> Drive:
      d.press(SET, seconds=0.1, wait=0.3)
      for _ in range(7):
        d.press(RES, seconds=0.1, wait=0.3)
      return d
    for mode in (ASK, AUTOMATIC):
      for lost_at in range(0, 330, 15):
        d = Drive(mode)
        step, count = d.step, [0]

        def lose(button: int = 0, step=step, count=count, d=d, lost_at=lost_at) -> int:
          count[0] += 1
          if count[0] == 40 + lost_at:
            d.limit = None
          return step(button)
        d.step = lose  # type: ignore[method-assign]
        quick(d)
        d.run(10.0)
        assert d.drive_into(35.0, 10.0) == 40 and d.cars.number == 70, lost_at
      for wait in (0.05, 0.2, 0.4, 0.55, 0.7):
        for then in (None, 35.0, 55.0):
          for off in (False, True):
            d = quick(Drive(mode))
            d.press(RES, seconds=0.1, wait=wait)
            d.brake()
            d.law.wanted = Choice(OFF) if off else d.law.wanted
            assert d.drive_into(then, 20.0) == 40
            n = len(d.seen)
            d.press(RES)
            assert max(d.seen[n:n + 90]) == 40, "RES comes back to what was on the dash"
            assert d.run(5.0) == (60 if then == 55.0 and mode == AUTOMATIC and not off else 40)
      d = quick(Drive(mode))
      d.law.wanted = Choice(OFF)
      assert d.run(10.0) == 40
    d = quick(Drive())
    assert [d.press(SET, seconds=0.1, wait=0.3) for _ in range(3)] == [35, 30, 25] and d.law.hint == NO_HINT, "slower at once"

  def test_beyond_is_over_once_they_are_back(self):
    for gap in (False, True):
      d = Drive(offset=10, percent=True)
      d.set()
      while d.number < 41:
        d.beyond()
      if gap:
        d.drive_into(None)
      assert d.press(SET) == 40 and d.press(SET) == 35
      if gap:
        d.drive_into(35.0)
      assert d.press(RES) == 39 and d.press(RES) == 39 and d.law.hint == HOLD

  def test_what_was_meant_for_one_limit(self):
    def past() -> Drive:
      d = Drive()
      d.set()
      assert d.press(RES) == 40 and d.beyond() == 41 and d.press(RES) == 45
      return d
    # back under it while it isn't known
    d = past()
    d.drive_into(None)
    assert [d.press(SET) for _ in range(3)] == [40, 35, 30] and [d.press(RES) for _ in range(4)] == [35, 40, 45, 50]
    assert d.drive_into(35.0) == 40 == d.press(RES) and d.law.hint == HOLD
    # another one while the setting is off
    d = past()
    d.law.wanted = Choice(OFF, 5)
    d.run(1.0)
    d.drive_into(25.0)
    d.law.wanted = Choice(AUTOMATIC, 5)
    assert d.run(2.0) == 45 == d.press(RES)
    # another one between two presses
    d = past()
    d.limit = 25.0
    assert max(d.press(RES, seconds=0.1, wait=0.8) for _ in range(6)) <= 55 and d.run(3.0) == 30
    # a limit that came up while they held RES, and was gone past before anything was done about it
    for gap in (0.0, 3.0):
      d = Drive(offset=0, limit=None, v=70.0)
      d.set(90)
      d.limit = 65.0
      d.run(0.7)
      assert d.press(RES, seconds=1.7, wait=0.1) == 72 and d.law.road == Limit(65.0)
      if gap:
        d.drive_into(None, gap)
      assert d.drive_into(25.0) == 25
    # taps while none is known, after going past the last one
    d = past()
    d.drive_into(None)
    assert [d.press(RES) for _ in range(3)] == [50, 55, 60] and d.drive_into(45.0) == 50
    # back at it by a limit that was only dealt with after they had gone past it
    d = Drive(offset=0, limit=None, v=60.0)
    d.set()
    d.limit = 60.0
    d.run(1.0)
    assert d.press(RES, seconds=1.0, wait=0.1) == 61 and d.run(3.0) == 60
    d.drive_into(None)
    assert d.press(RES) == 65 and d.drive_into(60.0) == 60 == d.press(RES)
    # the same, with a question about a freeway in between that nobody has seen yet
    d = Drive(offset=0, v=35.0)
    d.press(SET)
    d.drive_into(None)
    for _ in range(8):
      d.press(RES)
    d.limit, d.freeway = 55.0, True
    while not d.offered:
      d.step()
    assert d.number == 75 and d.press(SET, seconds=0.1, wait=0.1) == 70
    assert d.drive_into(35.0) == 35
    # SET at the lowest there is
    d = Drive(offset=-10, limit=35.0, v=25.0)
    d.press(SET)
    assert d.drive_into(15.0) == 5
    d.limit = 40.0
    d.run(1.8, SET)
    assert d.law.road == Limit(40.0) and d.run(20.0) == 5
    # another one for a moment
    d = past()
    d.calm = False
    assert d.drive_into(65.0, 2.0) == 45 and d.drive_into(35.0) == 45
    assert d.press(RES) == 45 and d.law.hint == HOLD
    # and a button that is down as cruise goes off
    d = Drive()
    d.set()
    d.run(0.3, RES)
    d.cars.engaged = False
    assert d.run(10.0, RES) == 35 == d.run(1.0)

  def test_the_cars_number_is_gone_for_a_moment(self):
    for limit in (None, 25.0):
      d = Drive(limit=65.0, v=75.0)
      d.press(SET)
      d.v = 25.0
      assert d.drive_into(25.0) == 30 and d.cars.number == 75
      d.drive_into(limit)
      d.brake()
      d.cars.shown = [75, *[0] * 10, *[75] * 9]
      n = len(d.seen)
      d.run(0.5)
      d.press(RES)
      assert set(d.seen[n:]) == {30}

  def test_the_cars_number_is_missing_right_after_set(self):
    d = Drive(offset=0, limit=10.0, v=33.0)
    d.press(SET)
    d.brake()
    d.v = 0.0
    d.run(0.15, SET)
    d.cars.shown = [0] * 20
    n = len(d.seen)
    step = d.cars.step
    for i in range(100):
      d.cars.step = (lambda *a, **k: 0) if i < 40 else step  # type: ignore[method-assign]
      d.step()
    assert set(d.seen[n:]) == {20}, "what it must be, and not what it was before"

  def test_no_question_for_a_mile(self):
    d = Drive(ASK, v=31.0)
    d.press(SET)
    d.run(JUST_SET_T)
    assert d.drive_into(25.0) == 30 and d.cars.number == 31
    assert d.drive_into(45.0) == 30 and not d.offered and d.law.hint == PRESS and d.press(RES) == 35

  def test_the_car_missed_a_press(self):
    d = Drive()
    d.press(SET)
    d.drive_into(65.0)
    d.press(RES)
    d.cars.number = 35
    assert d.run(1.0) == 35 == d.law.number and d.press(RES) == 40

  def test_anything(self):
    """Hours of it: never past the car's number (step), and never faster without a press or another limit"""
    for seed in range(40):
      rng = random.Random(seed)
      d = Drive(rng.choice((ASK, AUTOMATIC)), rng.choice(OFFSETS), rng.random() < 0.3, rng.choice((25.0, 35.0, 60.0)), rng.choice((25.0, 40.0, 65.0)))
      quiet = 0.0
      for _ in range(120):
        what, before = rng.random(), d.number
        if what < 0.4:
          d.press(rng.choice((SET, RES)), rng.choice((0.05, 0.15, 0.4, 1.0, 2.5)), rng.choice((0.05, 0.2, 0.7, 1.5)))
          quiet = 0.0
        elif what < 0.6:
          d.drive_into(rng.choice((None, 15.0, 25.0, 35.0, 45.0, 55.0, 65.0, 70.0)), rng.choice((0.5, 3.0)), rng.random() < 0.3)
          quiet = 0.0
        elif what < 0.7:
          d.brake()
        elif what < 0.8:
          d.v, d.calm = rng.choice((15.0, 30.0, 45.0, 60.0, 75.0)), rng.random() < 0.7
          quiet = 0.0
        elif what < 0.83:
          d.law.wanted = Choice(rng.choice((OFF, ASK, AUTOMATIC)), rng.choice(OFFSETS), rng.random() < 0.3)
        elif what < 0.85:
          d.main = False
          d.run(0.3)
          d.main = True
        else:
          seconds = rng.choice((1.0, 5.0, 15.0))
          d.run(seconds)
          assert quiet < 5.0 or d.number == before, seed
          quiet += seconds
        limit = d.law.by_limit
        assert limit is None or d.law.hint != PRESS or d.number < limit, "nothing to go faster for"


class RaisedCar:
  """The car as it is with openpilot in the camera's place: it gets the buttons from ES_Distance only, 20 times a second, and everybody hears of it late"""
  def __init__(self, v=35.0, offset=5, mode=AUTOMATIC, limit: float | None = 35.0, answers=True):
    self.engine, self.taps, self.law, self.road, self.low, self.camera = TheCars(), CruiseTaps(), SetSpeed(), RoadLimit(), LowSetSpeed(), TheCars()
    self.law.wanted = Choice(mode, offset, False)
    self.limit, self.v, self.answers = limit, v, answers
    self.brake = self.cancel = self.gas = False
    self.n = self.was = self.button = self.number = self.past_t = 0
    self.bus = 0  # the button as the car has it
    self.dash = 0
    self.seen = [(False, 0)] * 6  # engaged and the number, 0.06 s until openpilot has them
    self.made_up, self.numbers, self.driven_past = 0, [0], False
    self.run(2.0)

  def step(self, button: int = 0) -> None:
    self.n += 1
    engaged, engines = self.seen[0]
    if self.n % 5 == 0:
      out = {"Cruise_Set": int(button == SET), "Cruise_Resume": int(button == RES), "Cruise_Cancel": int(self.cancel)}
      out |= self.taps.update(self.law.needs, engines, engaged, self.v > 0.5, button != 0, self.cancel or self.brake)
      bus = SET if out["Cruise_Set"] else RES if out["Cruise_Resume"] else 0
      self.made_up += bus != 0 and button == 0
      self.bus = bus if self.answers or button else 0
      if out["Cruise_Cancel"] or self.brake:
        self.engine.engaged = False
        self.bus = 0
    shown = self.engine.step(self.bus, self.was, self.v, self.gas)
    self.was = self.bus
    self.seen = [*self.seen[1:], (self.engine.engaged, shown)]
    # the camera counts the wheel's buttons by itself, so its number is another one. Only without the engine computer's it would be all there is
    low = self.low.update(True, engaged, self.bus == SET, self.bus == RES, engines or self.camera.step(button, self.button, self.v, self.gas),
                          self.v * CV.MPH_TO_MS, self.gas)
    events = [] if button == self.button else [(self.button, False)] if not button else [(button, True)]
    self.button = button
    is_new = self.n % 40 == 0
    road = self.road.update(None if self.limit is None else Limit(self.limit), is_new)
    self.law.raises, self.law.engines = engines > 0 and not self.taps.failed, engines
    self.number = self.law.update(True, engaged, low, events, self.v, self.gas, True, road, self.law.offer is not None)
    self.past_t = self.past_t + 1 if engaged and self.engine.engaged and self.number > max(self.engine.number, 20) else 0
    if self.past_t > 30:  # right after SET the number from before is still on its way
      self.driven_past = True
    self.numbers.append(self.number)
    self.dash = self.law.shown(self.number)

  def run(self, seconds: float, button: int = 0) -> int:
    for _ in range(round(seconds * 100)):
      self.step(button)
    return self.number

  def press(self, button: int, seconds: float = 0.15, wait: float = 1.5) -> int:
    self.run(seconds, button)
    return self.run(wait)


class TestRaised(OpenpilotTestCase):
  """With taps of openpilot's own on RES"""
  def test_a_faster_road(self):
    d = RaisedCar(v=35.0, limit=35.0)
    assert d.press(SET) == 35 and d.engine.number == 35 and d.made_up == 0
    d.limit = 50.0
    assert d.run(4.0) == 55 and d.engine.number == 55, "35 to 50, and 5 over it"
    changes = [b for a, b in itertools.pairwise(d.numbers) if b != a]
    assert changes[-4:] == [40, 45, 50, 55], "as the car takes them"
    made_up = d.made_up
    d.limit = 35.0
    assert d.run(4.0) == 40 and d.engine.number == 55, "down it can stay"
    d.limit = 50.0
    assert d.run(4.0) == 55 and d.made_up == made_up and not d.driven_past

  def test_in_a_second(self):
    d = RaisedCar(v=25.0, limit=25.0)
    d.press(SET)
    d.limit = 65.0
    d.run(SETTLE_T + 0.5)
    while d.number == 25:
      d.step()
    assert d.run(1.9) == 70, "nine taps"

  def test_the_buttons_are_the_drivers(self):
    d = RaisedCar(v=42.0, limit=45.0)
    assert d.press(SET) == 42
    assert [d.press(RES) for _ in range(4)] == [45, 50, 55, 60], "past the limit as well"
    assert [d.press(SET) for _ in range(2)] == [55, 50] and d.engine.number == 60, "the car's own isn't lowered"
    assert d.law.hint == NO_HINT
    assert d.run(20.0) == 50, "until the limit changes"
    assert d.press(RES, seconds=1.0) == 51 and d.press(RES, seconds=1.7) == 53, "held, by 1"
    assert d.press(SET, seconds=1.0) == 52
    d.limit = 35.0
    assert d.run(4.0) == 40 and not d.driven_past

  def test_braking_and_going_on(self):
    d = RaisedCar(v=40.0, limit=45.0)
    d.press(SET)
    d.limit = 55.0
    d.run(4.0)
    d.brake = True
    d.run(1.0)
    d.brake = False
    made_up = d.made_up
    d.run(3.0)
    assert not d.engine.engaged and d.made_up == made_up, "nobody switches it on again"
    assert d.press(RES) == 60 and d.engine.engaged
    d.cancel = True
    d.run(0.2)
    d.cancel = False
    d.run(1.0)
    assert not d.engine.engaged
    d.v = 30.0
    assert d.press(SET) == 30 and d.engine.number == 30

  def test_slower_than_the_car_can(self):
    d = RaisedCar(v=12.0, limit=25.0)
    assert d.press(SET) == 12 and d.engine.number == 20
    assert d.press(SET) == 10
    d.limit = 35.0
    assert d.run(4.0) == 40 and d.engine.number == 40

  def test_a_car_that_does_not_answer(self):
    """Then it is as without them"""
    d = RaisedCar(v=35.0, limit=35.0, answers=False)
    d.press(SET)
    d.limit = 50.0
    assert d.run(8.0) == 35 and d.taps.failed and not d.driven_past
    made_up = d.made_up
    d.run(10.0)
    assert d.made_up == made_up
    assert d.press(RES) == 40 and d.engine.number == 40, "the driver's own presses get through"

  def test_it_stops_answering(self):
    """The camera has the driver's taps, the engine computer doesn't"""
    d = RaisedCar(v=35.0, limit=35.0)
    d.press(SET)
    d.run(JUST_SET_T)
    d.answers = False
    assert d.press(RES) == 35 and d.dash == 40, "it tries"
    d.run(1.0)
    assert d.taps.failed and d.number == d.dash == d.engine.number == 35 and d.law.hint == PRESS, "then it asks for the driver's, as without them"
    assert d.press(RES) == 40 and d.engine.number == 40 and d.law.hint == NO_HINT
    d.limit = 45.0
    d.run(4.0)
    assert d.number == 40 and d.law.hint == PRESS
    assert [d.press(RES) for _ in range(2)] == [45, 50] and not d.driven_past

  def test_it_never_answers(self):
    """Right after SET, too, and only what it was going to needs a word"""
    d = RaisedCar(v=35.0, limit=35.0, answers=False)
    d.press(SET)
    d.limit = 50.0
    d.run(6.0)
    assert d.taps.failed and d.number == 35 and d.law.hint == PRESS
    d = RaisedCar(v=35.0, limit=50.0)
    d.press(SET)
    d.run(JUST_SET_T)
    d.taps.failed = True
    d.run(3.0)
    assert d.number == 35 and d.law.hint == NO_HINT, "their own speed, which needed nothing"

  def test_held_goes_up_while_it_is_held(self):
    d = RaisedCar(v=45.0, limit=45.0)
    d.press(SET)
    d.run(2.9, RES)
    assert d.number == 48 and d.engine.number == 50
    assert d.run(1.0) == 48

  def test_down_while_it_still_goes_up(self):
    d = RaisedCar(v=25.0, limit=25.0)
    d.press(SET)
    d.run(JUST_SET_T)
    d.limit = 65.0
    while d.number < 40:
      d.step()
    assert d.press(SET) in (35, 40), "from what the car does, not from where it was going"
    assert d.run(10.0) in (35, 40)

  def test_the_dash_is_ahead(self):
    """A tap shows at once, the planner gets it as the car's number arrives"""
    d = RaisedCar(v=42.0, limit=45.0)
    d.press(SET)
    d.run(0.1, RES)
    d.run(0.05)
    assert d.dash == 45 and d.number == 42
    assert d.run(1.0) == 45 == d.dash

  def test_ask_first(self):
    d = RaisedCar(v=35.0, limit=35.0, mode=ASK)
    d.press(SET)
    d.limit = 50.0
    d.run(3.0)
    assert d.law.offer is not None and (d.number, d.law.offer.number, d.engine.number) == (35, 55, 35)
    assert d.press(RES, wait=2.5) == 55 and d.engine.number == 55

  def test_switched_off_while_it_drives(self):
    d = RaisedCar(v=35.0, limit=50.0)
    d.press(SET)
    d.run(JUST_SET_T)
    d.limit = 60.0
    assert d.run(4.0) == 65
    d.limit = 40.0
    assert d.run(4.0) == 45 and d.engine.number == 65
    d.law.wanted = Choice()
    assert d.run(4.0) == 45, "not the car's 65"
    assert d.press(RES) == 50 and d.press(SET) == 45

  def test_anything(self):
    """Whatever happens: never past the car's number, and cruise never comes on by itself"""
    for seed in range(40):
      rng = random.Random(seed)
      d = RaisedCar(v=rng.choice((8.0, 25.0, 45.0)), limit=45.0, mode=rng.choice((ASK, AUTOMATIC)), offset=rng.choice(OFFSETS))
      on, asked = False, 0
      for _ in range(60):
        faster = rng.uniform(-0.04, 0.03)  # mph each 10 ms
        what = rng.random()
        if what < 0.35:
          d.limit = rng.choice((None, 25.0, 35.0, 45.0, 55.0, 60.0, 70.0))
        d.brake, d.cancel, d.gas = what > 0.93, 0.86 < what < 0.93, rng.random() < 0.15
        button, down = rng.choice((SET, RES)) if 0.35 < what < 0.7 else 0, rng.choice((6, 15, 30, 120))
        for i in range(down + rng.choice((25, 60, 300))):
          d.v = min(max(d.v + faster, 0.0), 80.0)
          d.answers = d.answers and not (seed % 4 == 0 and d.n > 9000)
          d.step(button if i < down else 0)
          asked = d.n if d.button else asked
          if d.engine.engaged and not on and d.n - asked > 60:
            # one of ours came as cruise went off: it goes off again at once
            for _ in range(40):
              d.step()
            assert not d.engine.engaged, (seed, d.n)
          on = d.engine.engaged
        assert not d.driven_past, (seed, d.n)


class TestInCard(OpenpilotTestCase):
  """With the real messages"""
  def setup_method(self):
    self.params = Params()
    self.params.put("SpeedLimitCruise", AUTOMATIC, block=True)
    self.params.put("SpeedLimitOffset", 4, block=True)
    self.map = messaging.PubMaster(['astralpilotMap', 'selfdriveState'])
    self.out = messaging.SubMaster(['astralpilotCruise'])
    self.car_state = NS(mph=True, engine_set_speed=0, cruise_taps=CruiseTaps(), wanted_set_speed=0)
    self.own = LimitCruise(self.car_state)
    self.own.read_params(self.params)
    self.CS = NS(cruiseState=NS(available=True, enabled=False, speed=75 * CV.MPH_TO_MS), buttonEvents=[], vEgo=11.0, gasPressed=False, leftBlinker=False,
                 rightBlinker=False, steeringAngleDeg=0.0, vCruise=120.7, vCruiseCluster=120.7)
    self.frame = 0

  def say(self, limit: float, freeway: bool = False) -> None:
    self.road = limit, freeway

  def run_for(self, seconds: float) -> tuple[int, int]:
    for _ in range(round(seconds * 100)):
      if self.frame % 40 == 0:
        msg = messaging.new_message('astralpilotMap', valid=True)
        msg.astralpilotMap.speedLimit, msg.astralpilotMap.freeway = self.road[0] * CV.MPH_TO_MS, self.road[1]
        self.map.send('astralpilotMap', msg)
      self.frame += 1
      msg = messaging.new_message('selfdriveState', valid=True)
      msg.selfdriveState.alertType = QUESTION if self.own.set_speed.offer is not None else ""
      self.map.send('selfdriveState', msg)
      self.CS.vCruise = self.CS.vCruiseCluster = self.CS.cruiseState.speed * CV.MS_TO_KPH
      self.own.update(self.CS)
      self.CS.buttonEvents = []
    self.out.update(20)
    return round(self.CS.vCruise * CV.KPH_TO_MPH), round(self.CS.vCruiseCluster * CV.KPH_TO_MPH)

  def press(self, button) -> None:
    self.CS.buttonEvents = [car.CarState.ButtonEvent.new_message(pressed=True, type=button)]
    self.run_for(0.1)
    self.CS.cruiseState.enabled = True
    self.CS.buttonEvents = [car.CarState.ButtonEvent.new_message(pressed=False, type=button)]
    self.run_for(1.0)

  def test_all_of_it(self):
    self.say(65)
    assert self.run_for(2.0) == (75, 75)
    self.press(ButtonType.resumeCruise)  # not one of this car's
    assert self.out['astralpilotCruise'].mode == 'automatic' and not self.out['astralpilotCruise'].byMap
    self.say(25)
    assert self.run_for(3.0) == (30, 30)
    cruise = self.out['astralpilotCruise']
    assert cruise.byMap and cruise.speedLimit == approx(25 * CV.MPH_TO_MS) and cruise.setSpeed == approx(30 * CV.MPH_TO_MS) and cruise.offset == 5
    self.CS.leftBlinker = True
    self.say(45)
    assert self.run_for(3.0) == (30, 30)
    self.CS.leftBlinker = False
    assert self.run_for(0.9) == (30, 30) and self.run_for(0.3) == (50, 50)
    self.CS.steeringAngleDeg = -25.0
    self.say(55)
    assert self.run_for(3.0) == (50, 50)
    self.press(ButtonType.accelCruise)
    assert self.run_for(0.1) == (55, 55) and not self.out['astralpilotCruise'].byMap and not self.out['astralpilotCruise'].atLimit
    assert self.out['astralpilotCruise'].hint == 'none'
    self.CS.steeringAngleDeg = 0.0
    assert self.run_for(3.0) == (60, 60) and self.out['astralpilotCruise'].atLimit
    self.say(45, freeway=True)
    assert self.run_for(3.0) == (60, 60) and self.out['astralpilotCruise'].offered == approx(50 * CV.MPH_TO_MS)
    assert self.out['astralpilotCruise'].byMap and not self.out['astralpilotCruise'].atLimit
    self.press(ButtonType.decelCruise)
    assert self.run_for(0.1) == (50, 50) and self.out['astralpilotCruise'].offered == 0
    self.press(ButtonType.accelCruise)
    assert self.run_for(0.1) == (50, 50) and self.out['astralpilotCruise'].hint == 'holdToGoFaster'
    assert self.out['astralpilotCruise'].carSetSpeed == approx(75 * CV.MPH_TO_MS)
    self.CS.cruiseState.speed = 52 * CV.MPH_TO_MS
    self.say(65)
    assert self.run_for(3.0) == (52, 52)
    cruise = self.out['astralpilotCruise']
    assert cruise.hint == 'pressToGoFaster' and cruise.setSpeed == approx(52 * CV.MPH_TO_MS) and not cruise.offered and not cruise.atLimit

  def test_the_car_is_told_what_it_needs(self):
    self.CS.cruiseState.speed = 30 * CV.MPH_TO_MS
    self.car_state.engine_set_speed = 30
    self.say(25)
    self.press(ButtonType.decelCruise)
    assert self.run_for(3.0) == (30, 30) and self.car_state.wanted_set_speed == 30
    self.say(45)
    assert self.run_for(3.0) == (30, 50) and self.car_state.wanted_set_speed == 50, "not before the car has it"
    for number in (35, 50, 55):
      self.car_state.engine_set_speed = number
      assert self.run_for(0.1) == (min(number, 50), 50)
    assert self.out['astralpilotCruise'].carSetSpeed == approx(55 * CV.MPH_TO_MS) and self.out['astralpilotCruise'].hint == 'none'
    self.CS.cruiseState.enabled = False
    self.run_for(0.1)
    assert self.car_state.wanted_set_speed == 0
    self.CS.cruiseState.enabled = True
    assert self.run_for(1.0) == (50, 50) and self.car_state.wanted_set_speed == 50
    self.car_state.cruise_taps.failed = True
    self.run_for(0.1)
    assert self.car_state.wanted_set_speed == 0, "left to the driver"

  def test_off_leaves_the_message_as_it_is(self):
    self.params.put("SpeedLimitCruise", OFF, block=True)
    self.own.read_params(self.params)
    self.say(25)
    self.press(ButtonType.accelCruise)
    self.CS.cruiseState.speed, self.CS.vCruise = 33.5277, 123.456789
    self.own.update(self.CS)
    assert self.CS.vCruise == 123.456789 and self.run_for(5.0) == (75, 75)

  def test_a_cluster_in_kmh(self):
    """The buttons go by another step there"""
    self.say(65)
    self.run_for(2.0)
    self.press(ButtonType.decelCruise)
    self.car_state.mph = False
    self.CS.cruiseState.enabled = False
    self.run_for(0.1)
    self.press(ButtonType.decelCruise)
    self.say(25)
    assert self.run_for(5.0) == (75, 75) and self.out['astralpilotCruise'].mode == 'off'

  def test_a_change_is_told_at_once(self):
    self.say(65)
    self.run_for(2.0)
    self.press(ButtonType.decelCruise)
    self.say(25)
    for _ in range(400):
      before = round(self.CS.vCruise * CV.KPH_TO_MPH)
      if self.run_for(0.01)[0] != before:
        break
    assert self.out.updated['astralpilotCruise'] and self.out['astralpilotCruise'].byMap, "the planner sees both together"

  def test_only_on_this_car_with_openpilots_gas_and_brakes(self):
    for fingerprint, alpha, ours in ((driving.FINGERPRINT, True, True), (driving.FINGERPRINT, False, False), ("TOYOTA_RAV4_TSS2", True, False)):
      made = driving.limit_follower(NS(carFingerprint=fingerprint, passive=False, openpilotLongitudinalControl=alpha), NS(CS=None))
      assert isinstance(made, LimitCruise) is ours and (ours or made is None)
