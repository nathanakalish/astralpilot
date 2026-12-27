"""What selfdrived does more for this car: the steering's own state (steering.py) and the warnings about tight turns (turn_limit.py)."""
import openpilot.cereal.messaging as messaging
from openpilot.astralpilot.driving import is_ours
from openpilot.astralpilot.driving.steering import Steering, commas_alert
from openpilot.astralpilot.driving.turn_limit import TurnLimit, is_short_of_the_turn
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import ET, EVENT_NAME, Alert, AudibleAlert, EventName, Priority


def turn_limit_notice() -> Alert:
  """comma's alert for it, without the sound and below it"""
  alert = commas_alert(EventName.steerSaturated, ET.WARNING, "TurnLimit")
  alert.priority, alert.audible_alert, alert.duration = Priority.LOWER, AudibleAlert.none, int(1. / DT_CTRL)
  return alert


class CommasSelfdrive:
  """For any other car: nothing."""

  steers_alone = False  # with cruise off
  switched_on = False  # the steering, in this frame

  def add_alerts(self, CS, alerts: list[Alert]) -> list[Alert]:
    """alerts: comma's, of this frame"""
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
    self.sm = messaging.SubMaster(['astralpilotPandaState', 'astralpilotCommand'])
    self.pm = messaging.PubMaster(['astralpilotState'])
    self.lane_centering = False
    self.ready = False  # selfdrived has started and asks update() now

  @property
  def steers_alone(self) -> bool:
    return self.steering.can_be_alone and self.steering.running and not self.steering.enabled

  @property
  def switched_on(self) -> bool:
    return self.steering.switched_on

  def add_alerts(self, CS, alerts: list[Alert]) -> list[Alert]:
    if self.steering.refused:
      # not the ones that don't count for the steering: a foot on the brake would be named as the reason
      names = {EVENT_NAME[e] for e in self.steering.not_ours(CS)}
      alerts = [a for a in alerts if a.event_type != ET.NO_ENTRY or a.alert_type.split('/')[0] not in names]
    return alerts + self.steering.alerts + ([turn_limit_notice()] if self.turn_limit.notice else [])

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
