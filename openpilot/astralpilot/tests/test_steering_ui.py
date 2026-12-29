import os
import signal
import time
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np
import raylib_nb as rl

os.environ.setdefault("RAYLIB_BACKEND", "headless")

from openpilot.astralpilot.driving import is_engaged, is_partly_engaged
from openpilot.astralpilot.ui import onroad, steering
from openpilot.astralpilot.ui.onroad import ModelRenderer
from openpilot.astralpilot.ui.steering import TAP_HEIGHT, TAP_WIDTH, SpeedFade, SteeringFade, SteeringTap, driving_settings
from openpilot.cereal import log, messaging
from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad.augmented_road_view import AugmentedRoadView
from openpilot.selfdrive.ui.onroad import alert_renderer
from openpilot.selfdrive.ui.onroad.alert_renderer import ALERT_CRITICAL_TIMEOUT, get_alert
from openpilot.selfdrive.ui.soundd import SELFDRIVE_STATE_TIMEOUT, check_selfdrive_timeout_alert
from openpilot.selfdrive.ui.ui_state import UIStatus, ui_state
from openpilot.system.ui.lib.application import MousePos, gui_app

OpState = log.SelfdriveState.OpenpilotState


class TestSteering(OpenpilotTestCase):
  def setup_method(self):
    for name in ("sm", "started", "status", "CP", "params", "has_longitudinal_control", "_started_frame", "_started_prev", "_engaged_prev"):
      self.addCleanup(setattr, ui_state, name, getattr(ui_state, name))
    ui_state.params = Params()
    ui_state.sm = messaging.SubMaster(['selfdriveState', 'astralpilotState', 'carState', 'modelV2'])
    ui_state.sm.frame = 10
    ui_state.started = ui_state._started_prev = True
    ui_state._started_frame = 5
    SteeringTap._pm = None  # each test has sockets of its own
    for s in (signal.SIGINT, signal.SIGTERM):
      self.addCleanup(signal.signal, s, signal.getsignal(s))
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    gui_app.init_window("test", fps=60)
    self.addCleanup(gui_app.close)

  def tell(self, enabled: bool, own: bool = True, cruise=OpState.enabled, **state):
    sm = ui_state.sm
    sm.frame += 1
    sm.data['selfdriveState'] = log.SelfdriveState.new_message(enabled=enabled, state=cruise if enabled else OpState.disabled).as_reader()
    sm.updated['selfdriveState'] = True
    sm.recv_frame['selfdriveState'] = sm.frame
    if own:
      msg = messaging.new_message('astralpilotState')
      for name, value in ({"steeringSeparate": True} | state).items():
        setattr(msg.astralpilotState, name, value)
      sm.data['astralpilotState'], sm.recv_frame['astralpilotState'] = msg.astralpilotState.as_reader(), sm.frame
    ui_state._update_status()
    return ui_state.status

  def test_other_cars_show_what_comma_shows(self):
    assert self.tell(False, own=False) == UIStatus.DISENGAGED and not ui_state.steering_apart
    assert self.tell(True, own=False) == UIStatus.ENGAGED and ui_state.engaged
    assert SteeringFade().update(0.3, 0.7) == (0.3, 0.7) and SpeedFade().update(0.4) == 0.4
    tap = SteeringTap()
    tap.press(MousePos(5, 235), rl.Rectangle(0, 0, 536, 240))
    assert not tap.release(MousePos(5, 235))

  def test_what_is_on(self):
    assert self.tell(True, steering=True, steeringWanted=True) == UIStatus.ENGAGED and ui_state.engaged
    assert self.tell(True, steering=False) == UIStatus.OVERRIDE and ui_state.engaged, "gas and brakes"
    assert self.tell(False, steering=True, steeringAlone=True, steeringWanted=True) == UIStatus.OVERRIDE and ui_state.engaged, "steering"
    assert self.tell(False, steering=False, steeringWanted=True) == UIStatus.DISENGAGED and not ui_state.engaged, "waiting"
    assert self.tell(True, steering=True, cruise=OpState.overriding) == UIStatus.OVERRIDE

  def test_the_wheel_and_the_distance(self):
    self.tell(True, steering=False, steeringWanted=False)
    assert SteeringFade().update(1.0, 0.0) == (0.0, 1.0) and SpeedFade().update(1.0) == 0.0
    self.tell(False, steering=True, steeringAlone=True, steeringWanted=True)
    assert SteeringFade().update(0.0, 0.0) == (1.0, 0.0) and SpeedFade().update(0.0) == 1.0
    self.tell(False, steering=False, steeringWanted=True)
    assert SteeringFade().update(0.0, 1.0) == (0.0, 0.0), "neither lit nor off while it waits"

  def test_a_tap(self):
    tap, rect = SteeringTap(), rl.Rectangle(0, 0, 536, 240)
    sub = messaging.SubMaster(['astralpilotCommand'])
    sub.update(0)
    inside, above, beside = MousePos(TAP_WIDTH - 1, 240 - TAP_HEIGHT + 1), MousePos(20, 240 - TAP_HEIGHT - 1), MousePos(TAP_WIDTH + 1, 230)

    def touch(start: MousePos, end: MousePos | None = None) -> bool:
      tap.press(start, rect)
      return tap.release(end or start)

    self.tell(True, steering=True)
    assert not touch(above) and not touch(beside)
    assert not touch(MousePos(40, 10), MousePos(45, 220)) and not touch(MousePos(40, 200), MousePos(60, 200)), "a swipe is no tap"
    assert not tap.release(inside), "nor is a finger that came down elsewhere"
    sub.update(0)
    assert not sub.updated['astralpilotCommand']
    assert touch(inside) and touch(MousePos(40, 200), MousePos(31, 206))
    sub.update(1000)
    assert sub.updated['astralpilotCommand'] and sub.valid['astralpilotCommand'] and sub['astralpilotCommand'].toggleSteering
    self.tell(True, steering=True, steeringSeparate=False)
    assert not touch(inside), "nothing to switch without the setting"
    ui_state.started = False
    assert not touch(inside)

  def test_the_road_view_hands_it_the_tap(self):
    clicks: list = []
    view = AugmentedRoadView()
    self.addCleanup(view.close)
    view.set_click_callback(lambda: clicks.append(1))
    view.set_rect(rl.Rectangle(0, 0, 536, 240))
    self.tell(True, steering=True)

    def touch(x: int, y: int) -> None:
      view._handle_mouse_press(MousePos(x, y))
      view._handle_mouse_release(MousePos(x, y))
    touch(30, 230)
    view._bookmark_icon._interacting = True  # any finger that tapped has moved a pixel
    touch(30, 230)
    assert clicks == [] and not view._bookmark_icon.interacting()
    touch(300, 100)
    assert clicks == [1]

  def test_off_the_road_nothing_is_lit(self):
    wheel, distance = SteeringFade(), SpeedFade()
    self.tell(True, steering=True, steeringWanted=True)
    assert wheel.update(1.0, 0.0) == (1.0, 0.0) and distance.update(0.0) == 0.0
    ui_state.started = False
    assert not ui_state.steering_apart and wheel.update(0.0, 1.0) == (0.0, 1.0) and distance.update(1.0) == 1.0

  def test_the_path_is_white_while_it_only_steers(self):
    model = ModelRenderer()
    model._visible = 1.0
    model._path.projected_points = np.array([[0, 0], [10, 0], [10, 10]], dtype=np.float32)
    drawn: list = []
    with mock.patch.object(onroad, "draw_polygon", lambda *a, **kw: drawn.append(kw.get("gradient"))), \
         mock.patch.object(type(model).__mro__[1], "_draw_path", lambda _: drawn.append("comma's")):
      self.tell(False, steering=True, steeringAlone=True)
      model._draw_path()
      assert {(c.r, c.g, c.b) for c in drawn[-1].colors} == {(255, 255, 255)}
      ui_state.has_longitudinal_control = True
      self.tell(True, steering=False)
      model._draw_path()
      assert drawn[-1] == "comma's", "its colors say what the gas and brakes do"

  def test_settings(self):
    ui_state.CP, ui_state.has_longitudinal_control = None, True
    controls = driving_settings()
    assert controls.pop("QuietMode").is_visible, "for every car"
    assert not any(c.is_visible for c in controls.values())
    for fingerprint, shown in (("TOYOTA_RAV4_TSS2", False), ("SUBARU_IMPREZA_2020", True)):
      ui_state.CP = car.CarParams.new_message(carFingerprint=fingerprint).as_reader()
      assert [c.is_visible for c in controls.values()] == [shown] * 4
    centering, apart, blinker, speedometer = controls.values()
    ui_state.has_longitudinal_control = False
    assert not speedometer.is_visible and blinker.is_visible, "then the car's own cruise goes by it anyway"
    assert not apart.enabled and blinker.enabled and centering.enabled, "the panda and card learn it as the car starts"
    ui_state.started = False
    assert apart.enabled

  def test_engaged(self):
    for enabled, alone, on in ((False, False, False), (True, False, True), (False, True, True)):
      assert is_engaged({'selfdriveState': NS(enabled=enabled), 'astralpilotState': NS(steeringAlone=alone)}) is on
    assert not is_partly_engaged({'selfdriveState': NS(enabled=False), 'astralpilotState': NS(steeringAlone=False, steering=False)})

  def test_told_at_once_when_selfdrived_is_gone(self):
    for enabled, alone, after in ((True, False, SELFDRIVE_STATE_TIMEOUT), (False, True, 0.5), (False, False, None)):
      self.tell(enabled, steering=enabled or alone, steeringAlone=alone)
      sm = ui_state.sm
      sm.updated['selfdriveState'] = False
      for missing in (0.4, 0.6, 4.9, 5.1):
        sm.recv_time['selfdriveState'] = time.monotonic() - missing
        assert check_selfdrive_timeout_alert(sm) is (after is not None and missing > after), (enabled, alone, missing)
        with mock.patch.object(alert_renderer, "COMMA_HARDWARE", True):
          assert (get_alert(sm) is ALERT_CRITICAL_TIMEOUT) is (after is not None and missing > after)

  def test_large_enough_for_a_finger(self):
    assert steering.TAP_WIDTH >= 90 and steering.TAP_HEIGHT >= 90
