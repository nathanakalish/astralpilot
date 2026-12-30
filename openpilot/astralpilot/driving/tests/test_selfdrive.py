from types import SimpleNamespace as NS

from openpilot.astralpilot.driving.selfdrive import Selfdrive, selfdrive
from openpilot.astralpilot.driving.steering import commas_alert
from openpilot.cereal import custom, log, messaging
from opendbc.car.structs import car
from opendbc.car.subaru.values import CAR, SubaruSafetyFlags
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import ET, AudibleAlert, EmptyAlert, EventName, Events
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
    return self.own.add_alerts(self.CS, [], EmptyAlert)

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

  def test_the_speed_limit_question(self):
    pm, screen = messaging.PubMaster(['astralpilotCruise']), AlertManager()
    self.on, self.frame = True, 0

    def ask(limit: float, now: float, offered: float, *others, hint: str = 'none') -> tuple:
      """What is on the screen a frame later"""
      msg = messaging.new_message('astralpilotCruise', valid=True)
      cruise = msg.astralpilotCruise
      cruise.speedLimit, cruise.setSpeed, cruise.offered = (v * CV.MPH_TO_MS for v in (limit, now, offered))
      cruise.hint, cruise.carSetSpeed = hint, 65 * CV.MPH_TO_MS
      pm.send('astralpilotCruise', msg)
      self.own.update(self.CS, self.events, self.on, self.on, self.cruise, self.sm)
      self.frame += 1
      screen.add_many(self.frame, self.own.add_alerts(self.CS, list(others), screen.current_alert))
      screen.process_alerts(self.frame, set())
      return screen.current_alert.alert_text_1, screen.current_alert.alert_text_2, screen.current_alert.audible_alert
    nothing = ("", "", AudibleAlert.none)
    assert ask(45, 40, 0) == nothing
    assert ask(45, 40, 50) == ("Speed Limit 45", "Press RES + for 50 mph", AudibleAlert.prompt)
    seen = [ask(45, 40, 50)[2] for _ in range(300)]
    assert set(seen[:90]) == {AudibleAlert.prompt} and set(seen[110:]) == {AudibleAlert.none}, "once"
    assert ask(50, 65, 55) == ("Speed Limit 50", "Press SET - for 55 mph", AudibleAlert.prompt)
    assert ask(0, 40, 50)[0] == "New Speed Limit"
    ask(70, 40, 0)
    assert ask(70, 40, 50)[2] == AudibleAlert.prompt
    for _ in range(150):
      ask(70, 40, 50)
    assert {ask(70, 50, 0, hint='pressToGoFaster')[2] for _ in range(100)} == {AudibleAlert.none}, "one sound for each limit"

    # the limit allows more than the car's own set speed: one sound, and the same words while they press
    assert ask(55, 40, 0, hint='pressToGoFaster') == ("Speed Limit 55", "Press RES + to go faster", AudibleAlert.prompt)
    seen = [ask(55, 40 + 5 * (i // 100), 0, hint='pressToGoFaster') for i in range(300)]
    assert {a[1] for a in seen} == {"Press RES + to go faster"} and {a[2] for a in seen[110:]} == {AudibleAlert.none}
    ask(55, 60, 0)
    assert ask(55, 60, 0) == nothing
    # and an answer to a press doesn't sound
    assert {ask(55, 60, 0, hint='holdToGoFaster') for _ in range(100)} == {("Top Speed 65", "Hold RES + to go faster now", AudibleAlert.none)}
    ask(55, 60, 0)
    assert ask(55, 60, 0) == nothing
    self.on = False
    ask(45, 40, 50)
    assert ask(45, 40, 50) == nothing, "cruise is off"
    self.on = True

    # the gas, or a hand on the wheel, begins later than the question and has nothing to show
    for event, kind in ((EventName.gasPressedOverride, ET.OVERRIDE_LONGITUDINAL), (EventName.steerOverride, ET.OVERRIDE_LATERAL)):
      ask(45, 40, 0)
      ask(45, 40, 0)
      ask(45, 40, 50)
      override = commas_alert(event, kind, "Override")
      assert all(ask(45, 40, 50, override)[0] == "Speed Limit 45" for _ in range(200))

    # a warning stays up, and the question is heard once there is room for it
    ask(50, 40, 0)
    warning = commas_alert(EventName.steerSaturated, ET.WARNING, "Test")
    for _ in range(150):
      assert ask(50, 40, 60, warning)[0] == warning.alert_text_1
    after = [ask(50, 40, 60) for _ in range(400)]
    first = next(i for i, a in enumerate(after) if a[0] == "Speed Limit 50")
    assert first > 50 and {a[2] for a in after[first:first + 90]} == {AudibleAlert.prompt}

    self.own.sm.recv_time['astralpilotCruise'] -= 5.0
    self.own.update(self.CS, self.events, True, True, self.cruise, self.sm)
    assert self.alerts() == [], "card has gone"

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
