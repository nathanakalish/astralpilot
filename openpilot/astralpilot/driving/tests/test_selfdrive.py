from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.selfdrive import Selfdrive, selfdrive
from openpilot.cereal import custom, log, messaging
from opendbc.car.structs import car
from opendbc.car.subaru.values import CAR, SubaruSafetyFlags
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.events import AudibleAlert, EventName, Events
from openpilot.selfdrive.selfdrived.state import StateMachine

Waiting = custom.AstralpilotState.Waiting


class TestSelfdrive(OpenpilotTestCase):
  """What selfdrived's hooks do for this car, with the real messages"""
  def setup_method(self):
    CP = car.CarParams.new_message(carFingerprint=CAR.SUBARU_IMPREZA_2020)
    CP.safetyConfigs = [car.CarParams.SafetyConfig.new_message(safetyParam=SubaruSafetyFlags.STEERING_ALONE.value)]
    self.pm = messaging.PubMaster(['astralpilotPandaState', 'astralpilotCommand'])
    self.out = messaging.SubMaster(['astralpilotState'])
    own = selfdrive(CP)
    assert isinstance(own, Selfdrive)
    self.own, self.cruise, self.events = own, StateMachine(), Events()
    self.CS = NS(cruiseState=NS(available=True), canValid=True, vEgo=20.0, leftBlinker=False, rightBlinker=False, buttonEvents=[], steeringAngleDeg=0.0,
                 steeringPressed=False)
    self.sm = {'modelV2': log.ModelDataV2.new_message(), 'carControl': car.CarControl.new_message(), 'controlsState': log.ControlsState.new_message()}
    self.sm['controlsState'].lateralControlState.init('torqueState')
    self.own.publish()
    self.out.update(100)

  def alerts(self) -> list:
    return self.own.add_alerts(self.CS, [])

  def panda(self, allows: bool) -> None:
    msg = messaging.new_message('astralpilotPandaState', valid=True)
    msg.astralpilotPandaState.steeringAloneAllowed = allows
    self.pm.send('astralpilotPandaState', msg)

  def tap(self) -> None:
    msg = messaging.new_message('astralpilotCommand', valid=True)
    msg.astralpilotCommand.toggleSteering = True
    self.pm.send('astralpilotCommand', msg)

  def step(self) -> tuple:
    self.events.clear()
    self.own.update_events(self.CS, self.events, self.sm)
    self.own.update(self.CS, self.events, *self.cruise.update(self.events), self.cruise, self.sm)
    self.own.publish()
    self.out.update(100)
    s = self.out['astralpilotState']
    assert s.steeringSeparate and (self.own.steers_alone or not s.steeringAlone)
    return s.steering, s.steeringAlone, s.steeringWanted, s.steeringWaiting

  def test_from_the_tap_to_the_panda_and_back(self):
    assert self.step() == (False, False, False, Waiting.no)
    self.tap()
    assert self.step() == (False, False, True, Waiting.no), "wanted is what the panda hears, and nothing happens before its yes"
    assert [a.audible_alert for a in self.alerts()] == [AudibleAlert.engage]
    self.panda(True)
    assert self.step() == (True, True, True, Waiting.no)
    self.CS.vEgo, self.CS.leftBlinker = 5.0, True
    assert self.step() == (False, False, True, Waiting.blinker)
    self.CS.leftBlinker = False
    assert self.step()[0]
    self.own.sm.recv_time['astralpilotPandaState'] -= 1.5
    assert self.step() == (False, False, True, Waiting.no), "an old yes is none"
    self.panda(True)
    assert self.step()[0]
    self.panda(False)
    assert self.step() == (False, False, True, Waiting.no) and self.own.steers_alone, "for selfdrived a moment of that is nothing"
    self.tap()
    assert self.step() == (False, False, False, Waiting.no)

  def test_a_tap_from_before_it_was_ready(self):
    self.own.ready = False
    self.tap()
    self.own.publish()
    assert not self.step()[2]

  def test_the_setting(self):
    params = Params()
    self.own.read_params(params)
    assert self.own.steering.blinker_pauses
    params.put_bool("BlinkerPausesSteering", False, block=True)
    self.own.read_params(params)
    assert not self.own.steering.blinker_pauses

  def test_lane_centering_goes_to_controlsd(self):
    params = Params()
    for on in (False, True, False):
      params.put_bool("LaneCentering", on, block=True)
      self.own.read_params(params)
      self.step()
      assert self.out['astralpilotState'].laneCentering == on

  def test_a_turn_too_tight(self):
    self.sm['carControl'].latActive = True
    self.CS.steeringAngleDeg = 95.0
    self.step()
    assert not self.events.names and [a.alert_type for a in self.alerts()] == ["astralpilotTurnLimit"]
    assert self.alerts()[0].audible_alert == AudibleAlert.none and self.alerts()[0].alert_text_1 == "Take Control"
    for _ in range(210):
      self.step()
    assert self.events.names == [EventName.steerSaturated], "comma's own warning, once"
    self.sm['carControl'].latActive = False
    self.step()
    assert not self.events.names and self.alerts() == []

  def test_short_of_the_turn(self):
    self.sm['carControl'].latActive = True
    self.sm['modelV2'].action.desiredCurvature, self.sm['controlsState'].curvature = 0.01, 0.005
    lateral = self.sm['controlsState'].lateralControlState.torqueState
    lateral.active, lateral.saturated = True, True
    for _ in range(15):
      self.step()
    assert self.events.names == [EventName.steerSaturated]
