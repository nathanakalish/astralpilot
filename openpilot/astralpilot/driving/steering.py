"""Steering that stays on without cruise, and that can be switched off while cruise goes on.

comma has one state for everything: braking ends cruise and the steering with it. Here cruise keeps that state (selfdrived's state machine, not touched), and
the steering gets its own next to it. The driver switches it on with the main switch, SET, RES, the lane keep button or a tap on the wheel on the screen,
and off with the main switch, the button or the tap. Braking, the gas and cancel leave it alone.

  wanted   the driver has it switched on. The panda is told, and allows torque with cruise off only while it is
  waiting  wanted, but not now: the blinker is on in town, or the car isn't in a state to drive. Goes on by itself, unless there is a reason not to engage
  alone    openpilot steers with cruise off
  steering openpilot steers. controlsd goes by this one

Whatever makes openpilot let go of the whole car makes it let go of the steering alone as well, with the same alert and the same 3 s to take over, and
whatever keeps it from engaging keeps the steering from being switched on. Without the setting there is no `alone`: steering and cruise are one, as comma
has it.
"""
import copy

from openpilot.cereal import custom, log
from opendbc.car.structs import car
from opendbc.car.subaru.values import SubaruSafetyFlags
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import ET, EVENTS, Alert, AlertSize, AlertStatus, AudibleAlert, EngagementAlert, Priority, VisualAlert
from openpilot.selfdrive.selfdrived.state import SOFT_DISABLE_TIME, State

ButtonType = car.CarState.ButtonEvent.Type
EventName = log.OnroadEvent.EventName
LaneChangeState = log.LaneChangeState
LANE_CHANGING = (LaneChangeState.laneChangeStarting, LaneChangeState.laneChangeFinishing)
Waiting = custom.AstralpilotState.Waiting

BLINKER_SPEED = 25 * CV.MPH_TO_MS  # with one blinker on and slower than this the driver turns
BLINKER_SPEED_BACK = 30 * CV.MPH_TO_MS  # with it still on, that is over from here
# s with both on that make hazard lights. The car's state holds a blinker for half a second after its lamp, so straight from one side to the other is both, too
HAZARDS_T = 0.7
ROLLING_SPEED = 0.5  # m/s. Slower, and with the car not in a state to drive, there is nothing to take over
SLOW_SPEED = 3.0  # m/s. Slower, the driver is parking or standing, and a door, a belt or the lever is no reason for an alarm

ALWAYS_WAITS = frozenset((EventName.reverseGear, EventName.parkBrake))
WAITS_WHEN_SLOW = ALWAYS_WAITS | {EventName.wrongGear, EventName.doorOpen, EventName.seatbeltNotLatched}
# reasons not to engage that are only about gas and brakes
ONLY_CRUISE = frozenset((EventName.pedalPressed, EventName.buttonCancel, EventName.belowEngageSpeed, EventName.resumeBlocked, EventName.wrongCruiseMode))

OFF_ALERT_T = 3.0  # s
OFF_SOUND_T = 0.2  # s
# comma's last alarm for a driver who isn't looking, or doesn't answer. It says to disengage, and braking does that: comma's policy only forgives it then
DISENGAGE_ALARMS = frozenset((EventName.driverDistracted3, EventName.driverUnresponsive3))
NO_ANSWER_T = 2.0  # s without the panda's yes after switching on, with all that it needs there: something is wrong
NO_LONGER_T = 0.5  # s without it once it steers: the driver has to be told
PANDA_START_T = 12.0  # s after the start the panda may not be in the car's safety mode yet


def commas_alert(event: int, event_type: str, name: str) -> Alert:
  """One of comma's, to be shown under a name of ours"""
  alert = copy.copy(EVENTS[event][event_type])
  assert isinstance(alert, Alert)
  alert.alert_type = f"astralpilot{name}"
  return alert


def sound_alert(name: str, sound) -> Alert:
  alert = EngagementAlert(sound)
  alert.alert_type = f"astralpilot{name}"
  return alert


def steering_off_alert(sound: bool) -> Alert:
  """For one frame: it is given again as long as it is true, see OFF_ALERT_T. Its sound ends before, or the next one of the same kind wouldn't be heard"""
  alert = Alert("Steering Off", "Gas and brakes stay on", AlertStatus.normal, AlertSize.mid, Priority.LOW, VisualAlert.none,
                AudibleAlert.disengage if sound else AudibleAlert.none, DT_CTRL)
  alert.alert_type = "astralpilotSteeringOff"
  return alert


class Steering:
  def __init__(self, CP, dt=DT_CTRL):
    self.dt = dt
    self.can_be_alone = bool(CP.safetyConfigs[0].safetyParam & SubaruSafetyFlags.STEERING_ALONE)  # set by card at the start, by the setting
    self.blinker_pauses = True  # the setting

    self.wanted = False
    self.waiting = Waiting.no
    self.alone = False
    self.steering = False
    self.alerts: list[Alert] = []  # of this frame
    self.switched_on = False  # in this frame
    self.refused = False  # in this frame: switching it on, or going on from a wait
    self.running = False  # it steers, and has since the last wait. A "no" from the panda for a moment doesn't change that

    self.t = 0.0
    self.main: bool | None = None  # the main switch, unknown until the car has said it
    self.enabled = False
    self.soft_disabling_cruise = False  # comma's state machine, in the last frame
    self.off_alert_t = OFF_ALERT_T
    self.blinker = False
    self.both_blinkers_t = 0.0
    self.pauses = True  # the setting as it counts now
    self.no_answer_t = 0.0
    self.soft_disabling = False

  def on(self) -> None:
    self.wanted = self.switched_on = True
    self.no_answer_t = 0.0

  def off(self, *alerts: Alert) -> None:
    self.wanted = self.alone = self.running = self.soft_disabling = False
    self.no_answer_t = 0.0
    self.alerts += alerts

  def refuse(self, state_machine) -> None:
    self.refused = True
    state_machine.current_alert_types.append(ET.NO_ENTRY)
    self.off()

  def update_blinker(self, CS, lane_changing: bool) -> None:
    if not CS.leftBlinker and not CS.rightBlinker:
      self.pauses = self.blinker_pauses  # never in the middle of a turn: the setting can be changed from afar
    both = CS.leftBlinker and CS.rightBlinker
    self.both_blinkers_t = self.both_blinkers_t + self.dt if both else 0.0
    if not self.pauses or not (CS.leftBlinker or CS.rightBlinker) or self.both_blinkers_t > HAZARDS_T or CS.vEgo > BLINKER_SPEED_BACK:
      self.blinker = False
    elif not both and CS.vEgo < BLINKER_SPEED and not lane_changing:
      self.blinker = True

  def get_waiting(self, CS, events: set):
    if events & (WAITS_WHEN_SLOW if CS.vEgo < SLOW_SPEED else ALWAYS_WAITS):
      return Waiting.car
    return Waiting.blinker if self.blinker else Waiting.no

  @staticmethod
  def not_ours(CS) -> frozenset:
    """Events that are no reason to end the steering, or not to start it"""
    return ONLY_CRUISE | (WAITS_WHEN_SLOW if CS.vEgo < SLOW_SPEED else ALWAYS_WAITS)

  def reasons(self, events: set, event_type: str, CS) -> bool:
    return any(event_type in EVENTS.get(e, {}) for e in events - self.not_ours(CS))

  def update(self, CS, events: list, enabled: bool, active: bool, state_machine, lane_change_state, tapped: bool, panda_allows: bool) -> None:
    """Every 10 ms, after comma's state machine. enabled, active: what that says. state_machine: gets the alert types that are due for the steering."""
    self.t += self.dt
    self.alerts = []
    self.switched_on = self.refused = False
    names = set(events)
    lane_changing = lane_change_state in LANE_CHANGING
    self.update_blinker(CS, lane_changing)

    self.alone = False
    if not self.can_be_alone:
      self.wanted = enabled
      self.running = self.running and enabled
      self.waiting = Waiting.blinker if enabled and self.blinker else Waiting.no
    else:
      self.update_wanted(CS, names, enabled, state_machine, tapped)
      self.waiting = self.get_waiting(CS, names) if self.wanted else Waiting.no
      if self.waiting != Waiting.no:
        self.running = self.soft_disabling = False
        self.no_answer_t = 0.0
      elif self.wanted and not enabled:
        self.update_alone(CS, names, state_machine, panda_allows)
    self.enabled = enabled
    self.soft_disabling_cruise = state_machine.state == State.softDisabling
    self.steering = self.alone or (active and self.wanted and self.waiting == Waiting.no)
    self.running = self.running or self.steering
    self.off_alert_t += self.dt
    if enabled and not self.wanted and self.off_alert_t < OFF_ALERT_T:
      self.alerts.append(steering_off_alert(self.off_alert_t < OFF_SOUND_T))

  def update_wanted(self, CS, names: set, enabled: bool, state_machine, tapped: bool) -> None:
    main_was, self.main = self.main, CS.cruiseState.available if CS.canValid else self.main
    pressed = tapped or any(b.type == ButtonType.lkas and b.pressed for b in CS.buttonEvents)

    if self.wanted and not enabled and self.reasons(names, ET.IMMEDIATE_DISABLE, CS):
      # also while it waits for the end of a turn: the driver counts on it
      if (self.waiting != Waiting.car or CS.vEgo > ROLLING_SPEED) and ET.IMMEDIATE_DISABLE not in state_machine.current_alert_types:
        state_machine.current_alert_types.append(ET.IMMEDIATE_DISABLE)
      self.off()
    elif self.soft_disabling_cruise and not enabled and self.reasons(names, ET.SOFT_DISABLE, CS):
      self.off()  # cruise ended over something that ends the steering as well, whether its 3 s ran out or the driver was quicker. The alert is up
    elif self.wanted and (not self.main or EventName.steerDisengage in names or
                          (names & DISENGAGE_ALARMS and (EventName.pedalPressed in names or (self.enabled and not enabled)))):
      name = "SteeringEnds" if self.main else "SteeringEndsWithMain"  # the car can do that by itself, see quiet.py
      self.off(*([sound_alert(name, AudibleAlert.disengage)] if self.running and not self.enabled else []))
    elif enabled and not self.enabled:
      self.on()  # SET and RES bring everything on
    elif pressed and self.wanted:
      self.off(*([] if enabled else [sound_alert("SteeringEnds", AudibleAlert.disengage)]))
      self.off_alert_t = 0.0
    elif (pressed and self.main) or (self.main and main_was is False):
      if not enabled and self.reasons(names, ET.NO_ENTRY, CS):
        self.refuse(state_machine)
      else:
        self.on()
        self.alerts.append(sound_alert("SteeringStarts", AudibleAlert.engage))

  def update_alone(self, CS, names: set, state_machine, panda_allows: bool) -> None:
    if self.running and self.reasons(names, ET.SOFT_DISABLE, CS):
      # comma's 3 s. Its state machine isn't using the timer while cruise is off, but counts it down, and its alerts go by it
      if not self.soft_disabling:
        self.soft_disabling = True
        state_machine.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
      if state_machine.soft_disable_timer <= 0:
        self.off()
        return
      state_machine.current_alert_types.append(ET.SOFT_DISABLE)
    else:
      self.soft_disabling = False
      # switching it on, and going on from a wait, is like engaging. Going on after cruise isn't: it steered all along
      if not self.running and self.reasons(names, ET.NO_ENTRY, CS):
        self.refuse(state_machine)
        return

    # the power steering faults for the rest of the drive when the panda keeps its messages from it, so none are asked for without its yes
    self.no_answer_t = 0.0 if panda_allows else self.no_answer_t + self.dt
    if self.no_answer_t > (NO_LONGER_T if self.running else NO_ANSWER_T) and (self.running or self.t > PANDA_START_T):
      self.off(commas_alert(EventName.controlsMismatch, ET.IMMEDIATE_DISABLE, "SteeringMismatch"))
      return
    self.alone = panda_allows
    if self.alone:
      state_machine.current_alert_types.append(ET.WARNING)
