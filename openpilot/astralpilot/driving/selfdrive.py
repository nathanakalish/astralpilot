"""What selfdrived does more for this car: the steering's own state (steering.py), the warnings about tight turns (turn_limit.py), the question whether cruise
may follow a new speed limit (limit_cruise.py), and the two follow distance buttons on the steering wheel."""
import openpilot.cereal.messaging as messaging
from opendbc.car.structs import car
from openpilot.astralpilot.driving import is_ours
from openpilot.astralpilot.driving.limit_cruise import QUESTION
from openpilot.astralpilot.driving.steering import Steering, commas_alert
from openpilot.astralpilot.driving.turn_limit import TurnLimit, is_short_of_the_turn
from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import ET, EVENT_NAME, Alert, AlertSize, AlertStatus, AudibleAlert, EventName, Priority, VisualAlert

ButtonType = car.CarState.ButtonEvent.Type
AGGRESSIVE, RELAXED = (log.LongitudinalPersonality.schema.enumerants[name] for name in ("aggressive", "relaxed"))
# This car has a button for more distance and one for less. comma's single one goes round and round as it comes up, so these only go down (carstate.py)
MORE_DISTANCE, LESS_DISTANCE = ButtonType.gapAdjustCruise, ButtonType.altButton2

QUESTION_SOUND_T = 1.0  # s: its sound ends before, or that of the next question wouldn't be heard


def turn_limit_notice() -> Alert:
  """comma's alert for it, without the sound and below it"""
  alert = commas_alert(EventName.steerSaturated, ET.WARNING, "TurnLimit")
  alert.priority, alert.audible_alert, alert.duration = Priority.LOWER, AudibleAlert.none, int(1. / DT_CTRL)
  return alert


def limit_question(cruise, sound: bool) -> Alert:
  """For one frame: it is given again as long as somebody is asked"""
  now, then, limit = (round(v * CV.MS_TO_MPH) for v in (cruise.setSpeed, cruise.offered, cruise.speedLimit))
  alert = Alert(f"Speed Limit {limit}" if limit else "New Speed Limit", f"Press {'RES +' if then > now else 'SET -'} for {then} mph", AlertStatus.normal,
                AlertSize.mid, Priority.LOWEST, VisualAlert.none, AudibleAlert.prompt if sound else AudibleAlert.none, DT_CTRL)
  alert.alert_type = QUESTION
  return alert


class CommasSelfdrive:
  """For any other car: nothing."""

  steers_alone = False  # with cruise off
  switched_on = False  # the steering, in this frame

  def add_alerts(self, CS, alerts: list[Alert], shown: Alert) -> list[Alert]:
    """alerts: comma's, of this frame. shown: the one on the screen until now"""
    return alerts

  def choose_personality(self, CS, personality: int) -> int:
    return personality

  def read_params(self, params) -> None:
    pass

  def update_events(self, CS, events, sm) -> None:
    pass

  def update(self, CS, events, enabled, active, state_machine, sm) -> None:
    pass

  def publish(self) -> None:
    pass


class Selfdrive(CommasSelfdrive):
  def __init__(self, CP):
    self.steering = Steering(CP)
    self.turn_limit = TurnLimit()
    self.asked, self.asked_t = 0.0, 0.0  # the set speed somebody is asked about, and how long it was on the screen
    self.sm = messaging.SubMaster(['astralpilotPandaState', 'astralpilotCommand', 'astralpilotCruise'])
    self.pm = messaging.PubMaster(['astralpilotState'])
    self.lane_centering = False
    self.ready = False  # selfdrived has started and asks update() now

  @property
  def steers_alone(self) -> bool:
    return self.steering.can_be_alone and self.steering.running and not self.steering.enabled

  @property
  def switched_on(self) -> bool:
    return self.steering.switched_on

  def add_alerts(self, CS, alerts: list[Alert], shown: Alert) -> list[Alert]:
    if self.steering.refused:
      # not the ones that don't count for the steering: a foot on the brake would be named as the reason
      names = {EVENT_NAME[e] for e in self.steering.not_ours(CS)}
      alerts = [a for a in alerts if a.event_type != ET.NO_ENTRY or a.alert_type.split('/')[0] not in names]
    alerts = alerts + self.steering.alerts + ([turn_limit_notice()] if self.turn_limit.notice else [])
    if self.asked:
      # any other alert goes first, but for those that neither show nor sound: they would only take it off the screen
      alerts = [a for a in alerts if a.alert_size != AlertSize.none or a.audible_alert != AudibleAlert.none or a.priority > Priority.LOWEST]
      if shown.alert_type == QUESTION:
        self.asked_t += DT_CTRL
      alerts.append(limit_question(self.sm['astralpilotCruise'], self.asked_t <= QUESTION_SOUND_T))
    return alerts

  def choose_personality(self, CS, personality: int) -> int:
    """With the follow distance: from aggressive over standard to relaxed, and back"""
    for b in CS.buttonEvents:
      if b.pressed and b.type in (MORE_DISTANCE, LESS_DISTANCE):
        personality = min(max(personality + (1 if b.type == MORE_DISTANCE else -1), AGGRESSIVE), RELAXED)
    return personality

  def read_params(self, params) -> None:
    self.steering.blinker_pauses = bool(params.get("BlinkerPausesSteering", return_default=True))
    self.lane_centering = params.get_bool("LaneCentering")

  def update_events(self, CS, events, sm) -> None:
    controls = sm['controlsState']
    lateral = getattr(controls.lateralControlState, controls.lateralControlState.which())
    self.turn_limit.update(CS, sm['carControl'].latActive, is_short_of_the_turn(sm['modelV2'].action.desiredCurvature, controls.curvature, CS.vEgo),
                           lateral.active and lateral.saturated)
    if self.turn_limit.warning and EventName.steerSaturated not in events.names:
      events.add(EventName.steerSaturated)

  def update(self, CS, events, enabled, active, state_machine, sm) -> None:
    self.ready = True
    self.sm.update(0)
    tapped = self.sm.updated['astralpilotCommand'] and self.sm['astralpilotCommand'].toggleSteering
    panda_allows = self.sm.alive['astralpilotPandaState'] and self.sm['astralpilotPandaState'].steeringAloneAllowed
    self.steering.update(CS, events.names, enabled, active, state_machine, sm['modelV2'].meta.laneChangeState, tapped, panda_allows)
    offered = self.sm['astralpilotCruise'].offered if enabled and self.sm.alive['astralpilotCruise'] else 0.0
    if offered != self.asked:
      self.asked, self.asked_t = offered, 0.0

  def publish(self) -> None:
    if not self.ready:
      self.sm.update(0)  # a tap from before isn't kept for later
    msg = messaging.new_message('astralpilotState', valid=True)
    state = msg.astralpilotState
    state.steering = self.steering.steering
    state.steeringAlone = self.steering.alone
    state.steeringWanted = self.steering.wanted
    state.steeringWaiting = self.steering.waiting
    state.steeringSeparate = self.steering.can_be_alone
    state.laneCentering = self.lane_centering
    self.pm.send('astralpilotState', msg)


def selfdrive(CP) -> CommasSelfdrive:
  return Selfdrive(CP) if is_ours(CP) else CommasSelfdrive()
