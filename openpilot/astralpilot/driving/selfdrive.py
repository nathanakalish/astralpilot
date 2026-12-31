"""What selfdrived does more for this car: the steering's own state (steering.py), the warnings about tight turns (turn_limit.py), and what the buttons do for
cruise at the speed limit (limit_cruise.py): the question whether it may follow a new one, and how to go faster."""
import openpilot.cereal.messaging as messaging
from openpilot.astralpilot.driving import is_ours
from openpilot.astralpilot.driving.limit_cruise import NO_HINT, PRESS, QUESTION
from openpilot.astralpilot.driving.steering import LANE_CHANGING, Steering, commas_alert
from openpilot.astralpilot.driving.turn_limit import TurnLimit, is_short_of_the_turn
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import ET, EVENT_NAME, Alert, AlertSize, AlertStatus, AudibleAlert, EventName, Priority, VisualAlert

QUESTION_SOUND_T = 1.0  # s: its sound ends before, or that of the next question wouldn't be heard
NOTHING = (0.0, NO_HINT)


def turn_limit_notice() -> Alert:
  """comma's alert for it, without the sound and below it"""
  alert = commas_alert(EventName.steerSaturated, ET.WARNING, "TurnLimit")
  alert.priority, alert.audible_alert, alert.duration = Priority.LOWER, AudibleAlert.none, int(1. / DT_CTRL)
  return alert


def limit_question(cruise, sound: bool) -> Alert:
  """For one frame: it is given again as long as somebody is asked"""
  now, then, limit, most = (round(v * CV.MS_TO_MPH) for v in (cruise.setSpeed, cruise.offered, cruise.speedLimit, cruise.carSetSpeed))
  title = f"Speed Limit {limit}" if limit else "New Speed Limit"
  if then:
    text = f"Press {'RES +' if then > now else 'SET -'} for {then} mph"
  elif cruise.hint.raw == PRESS:
    text = "Press RES + to go faster"
  else:  # the answer to a tap: how far it may go once the limit is higher
    title, text, sound = f"Top Speed {most}", "Hold RES + to go faster now", False
  alert = Alert(title, text, AlertStatus.normal, AlertSize.mid, Priority.LOWEST, VisualAlert.none, AudibleAlert.prompt if sound else AudibleAlert.none, DT_CTRL)
  alert.alert_type = QUESTION
  return alert


class CommasSelfdrive:
  """For any other car: nothing."""

  steers_alone = False  # with cruise off
  switched_on = False  # the steering, in this frame

  def add_alerts(self, CS, alerts: list[Alert], shown: Alert) -> list[Alert]:
    """alerts: comma's, of this frame. shown: the one on the screen until now"""
    return alerts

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
    self.asked, self.asked_t = NOTHING, 0.0  # the set speed somebody is asked about and the hint, and how long anything about this limit was on the screen
    self.asked_limit = 0.0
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
    if self.asked != NOTHING:
      # any other alert goes first, but for those that neither show nor sound: they would only take it off the screen
      alerts = [a for a in alerts if a.alert_size != AlertSize.none or a.audible_alert != AudibleAlert.none or a.priority > Priority.LOWEST]
      if shown.alert_type == QUESTION:
        self.asked_t += DT_CTRL
      alerts.append(limit_question(self.sm['astralpilotCruise'], self.asked_t <= QUESTION_SOUND_T))
    return alerts

  def read_params(self, params) -> None:
    self.steering.blinker_pauses = bool(params.get("BlinkerPausesSteering", return_default=True))
    self.lane_centering = params.get_bool("LaneCentering")

  def update_events(self, CS, events, sm) -> None:
    controls = sm['controlsState']
    lateral = getattr(controls.lateralControlState, controls.lateralControlState.which())
    self.turn_limit.update(CS, sm['carControl'].latActive, is_short_of_the_turn(sm['modelV2'].action.desiredCurvature, controls.curvature, CS.vEgo),
                           lateral.active and lateral.saturated, sm['modelV2'].meta.laneChangeState in LANE_CHANGING)
    if self.turn_limit.warning and EventName.steerSaturated not in events.names:
      events.add(EventName.steerSaturated)

  def update(self, CS, events, enabled, active, state_machine, sm) -> None:
    self.ready = True
    self.sm.update(0)
    tapped = self.sm.updated['astralpilotCommand'] and self.sm['astralpilotCommand'].toggleSteering
    panda_allows = self.sm.alive['astralpilotPandaState'] and self.sm['astralpilotPandaState'].steeringAloneAllowed
    self.steering.update(CS, events.names, enabled, active, state_machine, sm['modelV2'].meta.laneChangeState, tapped, panda_allows)
    cruise = self.sm['astralpilotCruise']
    self.asked = (cruise.offered, cruise.hint.raw) if enabled and self.sm.alive['astralpilotCruise'] else NOTHING
    if not enabled:
      self.asked_limit = 0.0
    elif cruise.speedLimit not in (0.0, self.asked_limit):  # one sound for each, also when an answer is followed by a hint
      self.asked_limit, self.asked_t = cruise.speedLimit, 0.0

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
