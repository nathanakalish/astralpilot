"""When the speed limit sign shows"""
import os
from types import SimpleNamespace as NS
from unittest import mock

os.environ.setdefault("RAYLIB_BACKEND", "headless")

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.astralpilot.ui import speed_limit
from openpilot.astralpilot.ui.speed_limit import ALWAYS, FORGET_T, GONE_T, NEVER, SETTLE_T, SHOW_T, WHEN_IT_CHANGES, SpeedLimitSign
from openpilot.common.constants import CV
from openpilot.common.test import OpenpilotTestCase


class TestSign(OpenpilotTestCase):
  def setUp(self):
    self.map = NS(speedLimit=0.0, speedLimitIsKmh=False)
    sm = type("SM", (dict,), {"alive": {"astralpilotMap": True}})({"astralpilotMap": self.map})
    self.ui, self.state = NS(sm=sm, received_since_started=lambda s: True), NS(speed_limit_sign=ALWAYS)
    for name, value in (("ui_state", self.ui), ("state", self.state)):
      patch = mock.patch.object(speed_limit, name, value)
      patch.start()
      self.addCleanup(patch.stop)
    self.start(ALWAYS)

  def start(self, mode: int) -> None:
    self.state.speed_limit_sign = mode
    self.sign = SpeedLimitSign.__new__(SpeedLimitSign)
    self.sign.reset()
    self.now = 100.0

  def run_for(self, t: float, mph: float | None = None, can_draw: bool = True) -> float:
    """Seconds with this limit; how long the sign was there"""
    self.map.speedLimit, self.map.speedLimitIsKmh = (mph or 0.0) * CV.MPH_TO_MS, False
    return self.go_on(t, can_draw)

  def go_on(self, t: float, can_draw: bool = True) -> float:
    shown = 0
    for _ in range(round(t * 20)):
      self.now += 0.05
      shown += self.sign.update(self.now, can_draw) and can_draw
    return shown / 20

  def test_when_it_changes(self):
    self.start(WHEN_IT_CHANGES)
    assert self.run_for(60, 35) == approx(SHOW_T, abs=0.1) and self.sign.limit == 35
    assert self.run_for(60, 35) == 0
    assert self.run_for(60, 25) == approx(SHOW_T, abs=0.1) and self.sign.limit == 25

  def test_always_and_never(self):
    assert self.run_for(60, 35) == approx(60 - SETTLE_T, abs=0.1)
    assert self.run_for(60) < GONE_T + 0.1, "not known: no sign, instead of an old one"
    assert self.run_for(10, 35) == approx(10, abs=SETTLE_T + 0.1)
    self.start(NEVER)
    assert self.run_for(60, 35) + self.run_for(60, 50) == 0

  def test_a_flip_is_no_change(self):
    self.start(WHEN_IT_CHANGES)
    self.run_for(30, 35)
    assert self.run_for(SETTLE_T - 0.1, 60) == 0 and self.run_for(20, 35) == 0 and self.sign.limit == 35
    assert self.run_for(5) + self.run_for(20, 35) == 0, "a short gap"
    self.run_for(FORGET_T + 1)
    assert self.run_for(30, 35) == approx(SHOW_T, abs=0.1), "a while without: new again"

  def test_nonsense(self):
    assert self.run_for(5, 0) == 0 and self.run_for(5, 500) == 0 and self.run_for(5, float("nan")) == 0

  def test_over_the_border(self):
    self.start(WHEN_IT_CHANGES)
    self.run_for(20, 50)
    assert (self.sign.limit, self.sign.kmh) == (50, False)
    self.map.speedLimit, self.map.speedLimitIsKmh = 50 * CV.KPH_TO_MS, True
    assert self.go_on(60) == approx(SHOW_T, abs=0.1) and (self.sign.limit, self.sign.kmh) == (50, True), "the same number is another limit"
    for number in range(10, 125, 5):
      self.map.speedLimit = number * CV.KPH_TO_MS
      self.go_on(1)
      assert self.sign.limit == number, "as on the signs, in whatever unit the driver's own speed is"

  def test_the_daemon_is_gone(self):
    self.run_for(5, 30)
    self.ui.sm.alive["astralpilotMap"] = False
    assert self.run_for(10, 30) < GONE_T + 0.1
    self.ui.sm.alive["astralpilotMap"] = True
    self.ui.received_since_started = lambda s: False
    assert self.run_for(10, 30) == 0, "from the drive before"

  def test_an_alert_does_not_use_up_its_time(self):
    self.start(WHEN_IT_CHANGES)
    assert self.run_for(3, 35) == approx(3 - SETTLE_T, abs=0.1)
    assert self.run_for(20, 35, can_draw=False) == 0
    assert self.run_for(60, 35) == approx(SHOW_T - 3 + SETTLE_T, abs=0.15)
    assert self.run_for(20, 35, can_draw=False) + self.run_for(20, 35) == 0
