from types import SimpleNamespace as NS

from openpilot.cereal import custom, log
from opendbc.car.structs import car
from opendbc.car.subaru.values import SubaruSafetyFlags
from openpilot.astralpilot.driving.selfdrive import NOTHING, Selfdrive
from openpilot.astralpilot.driving.steering import BLINKER_SPEED, BLINKER_SPEED_BACK, NO_ANSWER_T, PANDA_START_T, Steering
from openpilot.astralpilot.driving.turn_limit import TurnLimit
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import ET, EVENTS, AudibleAlert, EventName, Events
from openpilot.selfdrive.selfdrived.state import SOFT_DISABLE_TIME, StateMachine

ButtonType = car.CarState.ButtonEvent.Type
LaneChangeState = log.LaneChangeState
Waiting = custom.AstralpilotState.Waiting
BRAKE = (EventName.pedalPressed, EventName.pcmDisable)


class Drive:
  """selfdrived around the steering, a car, and a panda that answers ten times a second"""
  def __init__(self, setting=True, main=False, screen=False):
    self.steering = Steering(NS(safetyConfigs=[NS(safetyParam=SubaruSafetyFlags.STEERING_ALONE.value if setting else 0)]))
    self.own = Selfdrive.__new__(Selfdrive)  # without its sockets
    self.own.steering, self.own.turn_limit, self.own.asked = self.steering, TurnLimit(), NOTHING
    self.with_screen, self.screen = screen, AlertManager()
    self.cruise, self.events = StateMachine(), Events()
    self.main, self.v, self.left, self.right, self.valid = main, 20.0, False, False, True
    self.lane_change = LaneChangeState.off
    self.panda_works, self.panda_allows, self.heard = True, False, False
    self.frame = 0
    self.sounds: list = []
    self.texts: list = []
    self.types: list = []
    self.run(PANDA_START_T + 1.0)

  def step(self, *events, button=False, tap=False):
    self.events.clear()
    for e in events:
      self.events.add(e)
    if not self.main:
      self.events.add(EventName.wrongCarMode)
    enabled, active = self.cruise.update(self.events)
    CS = NS(cruiseState=NS(available=self.main), canValid=self.valid, vEgo=self.v, leftBlinker=self.left, rightBlinker=self.right,
            buttonEvents=[NS(type=ButtonType.lkas, pressed=True)] if button else [])
    self.steering.update(CS, self.events.names, enabled, active, self.cruise, self.lane_change, tap, self.panda_allows)
    self.frame += 1
    if self.frame % 10 == 0:  # what the panda says is from the heartbeat before
      self.panda_allows, self.heard = self.panda_works and self.heard and self.main, self.steering.wanted and self.steering.can_be_alone
    self.enabled, self.types = enabled, list(self.cruise.current_alert_types)
    self.sounds += [a.audible_alert for a in self.steering.alerts]
    self.texts += [a.alert_text_1 for a in self.steering.alerts if a.alert_text_1]
    if self.with_screen:
      self.update_screen(CS)
    return self.steering.steering

  def update_screen(self, CS):
    """as SelfdriveD.update_alerts"""
    clear = {ET.WARNING} - set(self.types) | ({ET.NO_ENTRY} if self.enabled or self.own.switched_on else set())
    sm = {'driverMonitoringState': NS(lockout=False)}
    alerts = self.events.create_alerts(self.types, [None, CS, sm, False, self.cruise.soft_disable_timer, None])
    self.screen.add_many(self.frame, self.own.add_alerts(CS, alerts, self.screen.current_alert))
    self.screen.process_alerts(self.frame, clear)

  @property
  def shown(self) -> str:
    alert = self.screen.current_alert
    return "/".join(filter(None, (alert.alert_text_1, alert.alert_text_2))) or ("sound" if alert.audible_alert != AudibleAlert.none else "")

  def run(self, seconds, *events):
    return [self.step(*events) for _ in range(round(seconds * 100))]

  def switch_main(self, on=True):
    self.main = on
    return self.run(0.5)

  def engage(self):
    self.step(EventName.pcmEnable)
    assert self.enabled
    return self.run(0.5)


class TestWithoutTheSetting(OpenpilotTestCase):
  def test_steering_and_cruise_are_one(self):
    d = Drive(setting=False, main=True)
    assert not any(d.run(1.0)) and not d.steering.wanted
    d.engage()
    assert all(d.run(1.0)) and not d.steering.alone
    d.step(button=True)
    d.step(tap=True)
    assert all(d.run(0.5)), "nothing to switch"
    d.step(*BRAKE)
    assert not d.enabled and not any(d.run(1.0)) and not d.steering.wanted
    d.step(button=True)
    assert not any(d.run(1.0)) and d.sounds == [], "comma's sounds are the only ones"
    d.engage()
    d.step(*BRAKE)
    assert not d.steering.running and not d.own.steers_alone

  def test_the_blinker_still_pauses(self):
    d = Drive(setting=False, main=True)
    d.engage()
    d.v, d.left = 8.0, True
    assert not any(d.run(1.0)) and d.enabled
    d.left = False
    assert all(d.run(0.5))


class TestOnAndOff(OpenpilotTestCase):
  def test_the_main_switch(self):
    d = Drive()
    assert not any(d.run(1.0))
    seen = d.switch_main()
    assert seen[-1] and d.steering.alone and not d.enabled
    assert seen.index(True) >= 10, "not before the panda has said yes"
    assert d.sounds == [AudibleAlert.engage]
    d.main = False
    assert not d.step() and not any(d.run(1.0))
    assert d.sounds == [AudibleAlert.engage, AudibleAlert.disengage]

  def test_on_already_as_the_car_starts(self):
    d = Drive(main=True)
    assert not any(d.run(2.0)) and d.sounds == []
    d.engage()
    d.step(*BRAKE)
    assert all(d.run(1.0))

  def test_the_button_and_the_tap(self):
    for how in ("button", "tap"):
      d = Drive(main=True)
      d.step(**{how: True})
      assert d.run(0.5)[-1]
      d.step(**{how: True})
      assert not any(d.run(1.0)) and d.sounds == [AudibleAlert.engage, AudibleAlert.disengage]

  def test_not_with_the_main_switch_off(self):
    d = Drive()
    d.step(button=True)
    d.step(tap=True)
    assert not any(d.run(1.0)) and not d.steering.wanted and d.sounds == []

  def test_braking_leaves_it_on(self):
    d = Drive()
    d.switch_main()
    d.engage()
    assert not d.steering.alone
    assert d.step(*BRAKE) and not d.enabled and d.steering.alone, "not a frame without it"
    assert all(d.run(2.0, EventName.pedalPressed)) and all(d.run(2.0))
    assert d.step(EventName.buttonCancel) and all(d.run(1.0, EventName.gasPressedOverride))
    assert d.sounds == [AudibleAlert.engage], "the rest is comma's"
    assert ET.WARNING in d.types

  def test_only_the_steering_off_with_cruise_on(self):
    for how in ("button", "tap"):
      d = Drive(main=True)
      d.engage()
      d.step(**{how: True})
      assert not any(d.run(3.0)) and d.enabled and set(d.texts) == {"Steering Off"}
      d.step(**{how: True})
      assert all(d.run(1.0)) and d.enabled
      d.step(**{how: True})
      d.step(*BRAKE)
      assert not any(d.run(2.0)) and not d.enabled, "nothing is left on"
      assert all(d.engage()), "RES brings both back"

  def test_steer_disengage(self):
    d = Drive()
    d.switch_main()
    d.step(EventName.steerDisengage)
    assert not any(d.run(1.0)) and d.sounds == [AudibleAlert.engage, AudibleAlert.disengage]


class TestWaiting(OpenpilotTestCase):
  def test_the_blinker_in_town(self):
    d = Drive()
    d.switch_main()
    d.v, d.left = BLINKER_SPEED - 0.1, True
    assert not d.step() and d.steering.waiting == Waiting.blinker and not any(d.run(5.0))
    d.left = False
    assert d.step() and all(d.run(1.0)) and d.steering.waiting == Waiting.no
    d.v, d.right = BLINKER_SPEED + 0.1, True
    assert all(d.run(1.0)), "faster it goes on"
    d.right = False
    d.step()
    assert d.sounds == [AudibleAlert.engage], "all of it without a sound"

  def test_the_blinker_until_it_is_off_or_much_faster(self):
    d = Drive()
    d.switch_main()
    d.v, d.left = BLINKER_SPEED - 1.0, True
    d.run(0.5)
    d.v = BLINKER_SPEED_BACK - 0.1
    assert not any(d.run(1.0))
    d.v = BLINKER_SPEED_BACK + 0.1
    assert all(d.run(1.0))
    d.v = BLINKER_SPEED + 0.1
    assert all(d.run(1.0))

  def test_not_in_the_middle_of_a_lane_change(self):
    d = Drive()
    d.switch_main()
    d.left, d.lane_change = True, LaneChangeState.laneChangeStarting
    d.run(1.0)
    d.v = BLINKER_SPEED - 1.0
    assert all(d.run(2.0))
    d.lane_change = LaneChangeState.off
    assert not d.step()

  def test_hazards_and_the_setting(self):
    d = Drive()
    d.switch_main()
    d.v, d.left, d.right = 5.0, True, True
    assert all(d.run(1.0))
    d.left = d.right = False
    d.steering.blinker_pauses = False
    d.step()
    d.left = True
    assert all(d.run(1.0))
    d.steering.blinker_pauses = True
    assert all(d.run(1.0)), "nothing changes in the middle of a turn"
    d.left = False
    d.step()
    d.left = True
    assert not d.step()
    d.steering.blinker_pauses = False
    assert not any(d.run(1.0))

  def test_straight_from_one_side_to_the_other(self):
    """The car's state holds a blinker for half a second after its lamp, so both are on for a moment"""
    for cruise in (False, True):
      d = Drive(main=cruise)
      if cruise:
        d.engage()
      else:
        d.switch_main()
      d.v, d.right = 5.0, True
      d.run(2.0)
      d.left = True
      assert not any(d.run(0.5))
      d.right = False
      assert not any(d.run(2.0))
      d.right = True
      assert d.run(1.0)[-1], "but hazard lights are no turn"

  def test_with_cruise_on(self):
    d = Drive(main=True)
    d.engage()
    d.v, d.left = 5.0, True
    assert not any(d.run(1.0)) and d.enabled
    d.left = False
    assert all(d.run(1.0))

  def test_braking_while_it_waits(self):
    d = Drive(main=True)
    d.engage()
    d.v, d.left = 5.0, True
    d.run(1.0)
    d.step(*BRAKE)
    assert not any(d.run(2.0))
    d.left = False
    assert d.step() and d.steering.alone

  def test_parked(self):
    d = Drive()
    d.v = 0.0
    parked = (EventName.wrongGear, EventName.doorOpen, EventName.seatbeltNotLatched, EventName.parkBrake)
    d.main = True
    assert not any(d.run(3.0, *parked)) and d.steering.wanted and d.steering.waiting == Waiting.car
    assert d.sounds == [AudibleAlert.engage] and ET.NO_ENTRY not in d.types
    assert d.step() and all(d.run(1.0)), "and goes on in D"
    assert not any(d.run(1.0, EventName.reverseGear, EventName.wrongGear)) and ET.SOFT_DISABLE not in d.types
    assert all(d.run(1.0))

  def test_no_going_on_from_a_wait_with_a_reason_against_it(self):
    for e in (EventName.tooDistracted, EventName.commIssue):
      d = Drive()
      d.switch_main()
      d.v, d.left = 5.0, True
      d.run(1.0, e)
      d.left = False
      assert not d.step(e) and ET.NO_ENTRY in d.types and ET.SOFT_DISABLE not in d.types
      assert not any(d.run(1.0)) and not d.steering.wanted, "and not by itself later"


class TestCommasReasons(OpenpilotTestCase):
  def test_every_reason_not_to_engage_counts(self):
    only_cruise = {EventName.pedalPressed, EventName.buttonCancel, EventName.belowEngageSpeed, EventName.resumeBlocked, EventName.wrongCruiseMode}
    waits = {EventName.parkBrake, EventName.reverseGear}
    for e, types in EVENTS.items():
      if ET.NO_ENTRY not in types or e in (EventName.wrongCarMode, EventName.steerDisengage):
        continue
      with self.subTest(event=e):
        d = Drive(main=True)
        d.step(e, button=True)
        assert d.steering.wanted == (e in only_cruise | waits)
        assert (ET.NO_ENTRY in d.types) == (e not in only_cruise | waits), "with comma's alert for it"
        assert d.sounds == ([AudibleAlert.engage] if d.steering.wanted else [])

  def test_immediately(self):
    for e, types in EVENTS.items():
      if ET.IMMEDIATE_DISABLE in types:
        with self.subTest(event=e):
          d = Drive()
          d.switch_main()
          assert not d.step(e) and ET.IMMEDIATE_DISABLE in d.types
          assert not any(d.run(3.0)) and not d.steering.wanted

  def test_immediately_while_it_waits(self):
    """The driver counts on it to come back after the turn"""
    d = Drive()
    d.switch_main()
    d.v, d.left = 5.0, True
    d.run(1.0)
    d.step(EventName.steerUnavailable)
    assert ET.IMMEDIATE_DISABLE in d.types and not d.steering.wanted
    d = Drive()
    d.v = 0.0
    d.main = True
    d.run(1.0, EventName.wrongGear)
    d.step(EventName.wrongGear, EventName.steerUnavailable)
    assert ET.IMMEDIATE_DISABLE not in d.types and not d.steering.wanted, "parked there is nothing to take over"
    d = Drive()
    d.switch_main()
    d.v = 2.0
    d.run(1.0, EventName.reverseGear)
    d.step(EventName.reverseGear, EventName.controlsMismatch)
    assert ET.IMMEDIATE_DISABLE in d.types, "backing up it won't come back afterwards, and that has to be said"

  def test_immediately_before_it_has_steered(self):
    """Switched on is what the driver knows"""
    d = Drive(main=True)
    d.v, d.left = 5.0, True
    d.step(tap=True)
    d.run(1.0)
    d.step(EventName.controlsMismatch)
    assert ET.IMMEDIATE_DISABLE in d.types and not d.steering.wanted
    d = Drive(main=True)
    d.panda_works, d.v = False, 0.0  # at a light
    d.step(tap=True)
    d.run(0.5)
    d.step(EventName.controlsMismatch)
    assert ET.IMMEDIATE_DISABLE in d.types

  def test_a_reason_in_the_very_frame_cruise_ends(self):
    """comma's state machine shows only the end of cruise then"""
    d = Drive(main=True)
    d.engage()
    d.step(EventName.seatbeltNotLatched, EventName.pcmDisable)
    assert d.steering.steering and ET.SOFT_DISABLE in d.types, "with the 3 s, and the alert"
    d.run(3.1, EventName.seatbeltNotLatched)
    assert not d.steering.wanted
    d = Drive(main=True)
    d.engage()
    d.step(EventName.commIssue, *BRAKE)
    assert all(d.run(1.0)), "one frame of it"

  def test_the_three_seconds_start_over_after_a_wait(self):
    d = Drive()
    d.switch_main()
    d.v = 4.0
    d.run(2.5, EventName.doorOpen)
    d.v = 1.0
    d.run(5.0, EventName.doorOpen)
    assert d.steering.wanted and not d.steering.steering
    d.run(0.1)
    d.v = 4.0
    assert all(d.run(2.5, EventName.doorOpen))

  def test_braking_goes_on_whatever_stands_against_engaging(self):
    for e in (EventName.tooDistracted, EventName.stockAeb, EventName.outOfSpace, EventName.speedTooHigh):
      d = Drive(main=True)
      d.engage()
      d.run(1.0, e)
      assert d.step(e, *BRAKE) and all(d.run(2.0, e)) and ET.NO_ENTRY not in d.types, "it steered all along"

  def test_three_seconds(self):
    for e, types in EVENTS.items():
      if ET.SOFT_DISABLE in types:
        with self.subTest(event=e):
          d = Drive()
          d.switch_main()
          seen = []
          for _ in range(round((SOFT_DISABLE_TIME + 1) * 100)):
            seen.append(d.step(e))
            if seen[-1]:
              assert ET.SOFT_DISABLE in d.types
              alerts = d.events.create_alerts([ET.SOFT_DISABLE], [NS(), NS(), {}, False, d.cruise.soft_disable_timer, None])
              urgent = any(a.priority == 5 for a in alerts)
              assert urgent == (d.cruise.soft_disable_timer < 50), "loud at the end, as comma has it"
          assert abs(sum(seen) - SOFT_DISABLE_TIME * 100) <= 2 and not seen[-1]
          assert not any(d.run(1.0)) and not d.steering.wanted

  def test_over_before_the_three_seconds(self):
    d = Drive()
    d.switch_main()
    assert all(d.run(2.0, EventName.espActive)) and all(d.run(1.0)) and all(d.run(2.5, EventName.espActive)) and all(d.run(1.0))

  def test_the_same_with_cruise_on(self):
    d = Drive(main=True)
    d.engage()
    assert all(d.run(2.9, EventName.commIssue))
    assert not any(d.run(1.0, EventName.commIssue)[20:]) and not any(d.run(1.0)) and not d.steering.wanted
    d = Drive(main=True)
    d.engage()
    d.run(1.0, EventName.commIssue)
    d.step(EventName.commIssue, *BRAKE)
    assert not any(d.run(1.0)), "the driver took over from the alert"
    d = Drive(main=True)
    d.engage()
    d.step(EventName.canError)
    assert not any(d.run(1.0)) and d.sounds == []

  def test_a_door_at_speed_is_an_alarm(self):
    d = Drive()
    d.switch_main()
    d.run(0.1, EventName.doorOpen)
    assert ET.SOFT_DISABLE in d.types and d.steering.steering

  def test_the_driver_alerts_leave_it_on(self):
    d = Drive()
    d.switch_main()
    assert all(d.run(5.0, EventName.driverDistracted2)) and all(d.run(5.0, EventName.driverDistracted3)), "as with cruise on"
    assert all(d.run(1.0, EventName.tooDistracted))
    d.step(EventName.tooDistracted, button=True)
    d.step(EventName.tooDistracted, button=True)
    assert not any(d.run(1.0, EventName.tooDistracted)) and not d.steering.wanted, "but it can't be switched on again"


  def test_braking_ends_commas_last_alarm(self):
    """It says to disengage, and its policy only forgives it when nothing is engaged any more"""
    for alarm in (EventName.driverDistracted3, EventName.driverUnresponsive3):
      d = Drive()
      d.switch_main()
      d.run(1.0, alarm)
      assert not d.step(alarm, EventName.pedalPressed) and not d.steering.wanted and d.sounds[-1] == AudibleAlert.disengage
      d = Drive(main=True)
      d.engage()
      d.run(1.0, alarm)
      assert not d.step(alarm, *BRAKE) and not d.steering.wanted
      d = Drive(main=True)
      d.engage()
      assert d.step(EventName.driverDistracted2, *BRAKE), "not the ones before it"


class TestPanda(OpenpilotTestCase):
  def test_nothing_is_asked_for_without_its_yes(self):
    d = Drive()
    d.panda_works = False
    d.main = True
    assert not any(d.run(NO_ANSWER_T - 0.1)) and d.steering.wanted and d.texts == []
    d.run(0.2)
    assert not d.steering.wanted and d.texts == ["TAKE CONTROL IMMEDIATELY"]

  def test_it_takes_it_back(self):
    d = Drive()
    d.switch_main()
    d.panda_works = False
    assert not any(d.run(0.3)[11:]), "within a tenth of a second"
    d.panda_works = True
    assert d.run(0.5)[-1] and d.texts == [], "a moment is no reason to end it"
    d.panda_works = False
    d.run(0.7)
    assert not d.steering.wanted and d.texts == ["TAKE CONTROL IMMEDIATELY"], "but the driver is told if it lasts"

  def test_switched_on_again_after_that(self):
    d = Drive()
    d.panda_works, d.main = False, True
    d.run(NO_ANSWER_T + 0.5)
    d.panda_works = True
    d.run(1.0)
    d.texts = []
    d.step(tap=True)
    assert d.run(1.0)[-1] and d.texts == []

  def test_an_event_just_after_its_no(self):
    # the two come over different sockets
    d = Drive()
    d.switch_main()
    d.panda_allows = d.panda_works = False
    assert not d.step()
    d.step(EventName.controlsMismatch)
    assert ET.IMMEDIATE_DISABLE in d.types and not d.steering.wanted
    d = Drive()
    d.switch_main()
    d.panda_allows = False
    d.step()
    d.step(EventName.commIssue)
    assert ET.SOFT_DISABLE in d.types and ET.NO_ENTRY not in d.types

  def test_waiting_isnt_no_answer(self):
    d = Drive()
    d.switch_main()
    d.panda_works, d.v, d.left = False, 5.0, True
    d.run(10.0)
    assert d.steering.wanted

  def test_told_as_soon_right_after_the_start(self):
    d = Drive(main=True)
    d.steering.t = 1.0
    d.step(tap=True)
    assert d.run(0.5)[-1]
    d.panda_works = False
    d.run(0.7)
    assert not d.steering.wanted and d.texts == ["TAKE CONTROL IMMEDIATELY"]

  def test_cruise_does_not_need_it(self):
    d = Drive(main=True)
    d.panda_works = False
    assert all(d.engage()) and all(d.run(5.0))

  def test_bad_can_is_not_the_main_switch(self):
    d = Drive()
    d.switch_main()
    d.valid, d.main = False, False
    d.steering.update(NS(cruiseState=NS(available=False), canValid=False, vEgo=20.0, leftBlinker=False, rightBlinker=False, buttonEvents=[]), [], False, False,
                      d.cruise, LaneChangeState.off, False, True)
    assert d.steering.wanted, "canError has its own say"


class TestWhatTheDriverSees(OpenpilotTestCase):
  """With comma's alert manager, which keeps an alert up for its time"""

  def test_steering_off_only_as_long_as_it_is_true(self):
    d = Drive(main=True, screen=True)
    d.engage()
    d.step(tap=True)
    assert d.shown == "Steering Off/Gas and brakes stay on"
    d.run(2.9)
    assert d.shown.startswith("Steering Off")
    d.run(0.3)
    assert d.shown == ""
    for then in ("tap", "brake"):
      d = Drive(main=True, screen=True)
      d.engage()
      d.step(tap=True)
      assert d.screen.current_alert.audible_alert == AudibleAlert.disengage
      d.run(1.0)
      assert d.screen.current_alert.audible_alert == AudibleAlert.none, "or comma's for the brake would be the same one going on"
      d.step(*(BRAKE if then == "brake" else ()), tap=then == "tap")
      assert d.shown == "sound"
      d.run(0.3)
      assert d.shown == "", then

  def test_a_refusal_ends_when_it_is_switched_on(self):
    for e in (EventName.commIssueAvgFreq, EventName.tooDistracted):
      d = Drive(main=True, screen=True)
      d.step(e, tap=True)
      assert "Unavailable" in d.shown and not d.steering.wanted
      d.run(1.0)
      assert "Unavailable" in d.shown
      d.step(tap=True)
      assert d.shown == "sound" and d.steering.wanted
      d.run(0.5)
      assert d.shown == "" and d.steering.steering

  def test_the_reason_that_counts(self):
    d = Drive(main=True, screen=True)
    d.step(EventName.pedalPressed, EventName.commIssueAvgFreq, tap=True)
    assert "Low Communication Rate" in d.shown
    d = Drive(screen=True)
    d.switch_main()
    d.v, d.left = 5.0, True
    d.run(1.0, EventName.pedalPressed, EventName.commIssueAvgFreq)
    d.left = False
    d.step(EventName.pedalPressed, EventName.commIssueAvgFreq)
    assert "Low Communication Rate" in d.shown and not d.steering.wanted

  def test_cruise_refusals_are_commas(self):
    d = Drive(main=True, screen=True)
    d.step(EventName.pcmEnable, EventName.pedalPressed)
    assert "Pedal Pressed" in d.shown
