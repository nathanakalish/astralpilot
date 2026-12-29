"""Every other car drives as comma ships it."""
import ast
import inspect
import os
import re
import subprocess
from types import SimpleNamespace as NS

from openpilot.cereal import log, messaging
from opendbc.car import gen_empty_fingerprint
from opendbc.car.car_helpers import interfaces
from opendbc.car.structs import car
from opendbc.car.subaru.values import CAR as SUBARU, SubaruSafetyFlags
from opendbc.car.values import PLATFORMS
from openpilot.astralpilot import driving
from openpilot.astralpilot.driving import lane_center, lane_change, longcontrol, planner, steer_control
from openpilot.astralpilot.driving.selfdrive import CommasSelfdrive, Selfdrive, selfdrive
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib import desire_helper as commas_desire, longcontrol as commas_long, longitudinal_planner as commas_planner
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.selfdrive.selfdrived.events import EmptyAlert

OTHERS = [p for p in PLATFORMS if p != SUBARU.SUBARU_IMPREZA_2020]


def params_for(fingerprint, **kw):
  CP = car.CarParams.new_message(**({"carFingerprint": fingerprint, "openpilotLongitudinalControl": True} | kw))
  CP.safetyConfigs = [car.CarParams.SafetyConfig.new_message()]
  CP.longitudinalTuning.kiBP, CP.longitudinalTuning.kiV = [0.], [0.]
  return CP


class TestOtherCars(OpenpilotTestCase):
  def test_the_fingerprint(self):
    assert driving.FINGERPRINT == SUBARU.SUBARU_IMPREZA_2020 and len(OTHERS) > 200

  def test_commas_classes(self):
    Params().put_bool("SteeringWithoutCruise", True, block=True)
    for fingerprint in OTHERS:
      CP = params_for(fingerprint)
      assert not driving.is_ours(CP)
      assert type(driving.long_control(CP)) is commas_long.LongControl
      assert type(driving.desire_helper(CP)) is commas_desire.DesireHelper
      assert type(selfdrive(CP)) is CommasSelfdrive and driving.lane_centering(CP) is None and driving.speedometer(CP) is None
      assert driving.limit_follower(CP, None) is None
      driving.set_safety_param(CP, Params())
      assert CP.safetyConfigs[0].safetyParam == 0
    for fingerprint in OTHERS[::40]:
      assert type(driving.longitudinal_planner(params_for(fingerprint))) is commas_planner.LongitudinalPlanner

  def test_the_torque_on_the_wheel(self):
    for fingerprint, theirs in (("TOYOTA_RAV4_TSS2", LatControlTorque), ("HYUNDAI_IONIQ_5", LatControlTorque),
                                (SUBARU.SUBARU_IMPREZA_2020, steer_control.SteerControl)):
      interface = interfaces[fingerprint]
      CP = interface.get_params(fingerprint, gen_empty_fingerprint(), [], alpha_long=False, is_release=False, docs=False)
      assert CP.lateralTuning.which() == "torque" and type(driving.torque_control(CP.as_reader(), interface(CP), 0.01)) is theirs

  def test_ours(self):
    CP = params_for(SUBARU.SUBARU_IMPREZA_2020)
    assert type(driving.longitudinal_planner(CP)) is planner.LongitudinalPlanner and type(driving.long_control(CP)) is longcontrol.LongControl
    assert type(driving.desire_helper(CP)) is lane_change.DesireHelper and type(selfdrive(CP)) is Selfdrive
    assert type(driving.lane_centering(CP)) is lane_center.LaneCenter
    params = Params()
    driving.set_safety_param(CP, params)
    assert CP.safetyConfigs[0].safetyParam == 0, "off unless switched on"
    params.put_bool("SteeringWithoutCruise", True, block=True)
    driving.set_safety_param(CP, params)
    assert CP.safetyConfigs[0].safetyParam == SubaruSafetyFlags.STEERING_ALONE

  def test_ours_with_the_cars_own_cruise(self):
    CP = params_for(SUBARU.SUBARU_IMPREZA_2020, openpilotLongitudinalControl=False)
    assert type(driving.longitudinal_planner(CP)) is commas_planner.LongitudinalPlanner and type(driving.long_control(CP)) is commas_long.LongControl

  def test_ours_as_a_dashcam(self):
    CP = params_for(SUBARU.SUBARU_IMPREZA_2020, passive=True)
    assert not driving.is_ours(CP)

  def test_nothing_happens_in_selfdrived(self):
    nothing = selfdrive(params_for(OTHERS[0]))
    nothing.read_params(None)
    nothing.update_events(None, None, None)
    nothing.update(None, None, True, True, None, None)
    nothing.publish()
    assert nothing.choose_personality(None, 1) == 1
    alerts: list = [object()]
    assert nothing.add_alerts(None, alerts, EmptyAlert) is alerts and vars(nothing) == {} and not nothing.steers_alone and not nothing.switched_on

  def test_who_steers(self):
    for active, enabled, own, alive in ((a, e, o, v) for a in (False, True) for e in (False, True) for o in (False, True) for v in (False, True)):
      sm = messaging.SubMaster(['selfdriveState', 'astralpilotState'])
      sm.data['selfdriveState'], sm.data['astralpilotState'] = NS(active=active, enabled=enabled), NS(steering=own)
      sm.alive['astralpilotState'] = alive
      assert driving.is_steering(params_for(OTHERS[0]), sm) is active
      assert driving.is_steering(params_for(SUBARU.SUBARU_IMPREZA_2020), sm) is (own and (enabled or alive))


class TestHooks(OpenpilotTestCase):
  """An update from comma could take one out without an error"""

  def test_all_there(self):
    for path, line in (("selfdrive/controls/plannerd.py", "driving.longitudinal_planner(CP)"),
                       ("selfdrive/controls/controlsd.py", "driving.long_control(self.CP)"),
                       ("selfdrive/car/card.py", "self.speedometer = driving.speedometer(self.CP)"), ("selfdrive/car/card.py", "self.speedometer.update(CS)"),
                       ("selfdrive/car/card.py", "self.speedometer.read_params(self.params)"),
                       ("selfdrive/car/card.py", "self.limit_cruise = driving.limit_follower(self.CP, self.CI)"),
                       ("selfdrive/car/card.py", "self.limit_cruise.update(CS)\n    if self.speedometer is not None:\n"),
                       ("selfdrive/car/card.py", "self.limit_cruise.read_params(self.params)"),
                       ("selfdrive/controls/controlsd.py", "self.LaC = driving.torque_control(self.CP, self.CI, DT_CTRL)"),
                       ("selfdrive/controls/controlsd.py", "CC.latActive = driving.is_steering(self.CP, self.sm) and"),
                       ("selfdrive/controls/controlsd.py", "new_desired_curvature += self.lane_center.follow(self.sm, CC.latActive, self.curvature)"),
                       ("selfdrive/controls/controlsd.py", "'astralpilotState'], poll='selfdriveState')"),
                       ("selfdrive/modeld/modeld.py", "driving.desire_helper(CP)"), ("selfdrive/car/card.py", "driving.set_safety_param(self.CP, self.params)"),
                       ("selfdrive/controls/lib/longitudinal_planner.py", "plan_send.valid = self.is_valid(sm)"),
                       ("system/manager/process_config.py", '"openpilot.astralpilot.driving.dmonitoringd"'),
                       ("selfdrive/pandad/pandad.cc", "getSteeringWanted()"), ("selfdrive/pandad/pandad.cc", "HEALTH_FLAG_STEERING_ALONE_ALLOWED"),
                       ("selfdrive/pandad/panda.cc", "control_write(0xf3, engaged, steering)"),
                       ("selfdrive/pandad/pandad.cc", "if (is_onroad && !engaged && !steering_alone) {"),
                       ("selfdrive/ui/soundd.py", "if is_engaged(sm) and"), ("selfdrive/ui/onroad/alert_renderer.py", "if is_engaged(sm) and"),
                       ("selfdrive/ui/soundd.py", "selfdrive_timeout(sm, SELFDRIVE_STATE_TIMEOUT)"),
                       ("selfdrive/ui/onroad/alert_renderer.py", "selfdrive_timeout(sm, SELFDRIVE_STATE_TIMEOUT)")):
      with open(os.path.join(BASEDIR, "openpilot", path)) as f:
        assert line in f.read(), f"{path} lost {line}"

  def test_selfdrived(self):
    from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
    for method, line in ((SelfdriveD.update_alerts, "if self.enabled or self.astralpilot.switched_on:"),
                         (SelfdriveD.update_events, "if not (self.enabled or self.astralpilot.steers_alone) and"),
                         (SelfdriveD.__init__, "self.astralpilot = selfdrive(self.CP)"), (SelfdriveD.update_events, "self.astralpilot.update_events(CS, "),
                         (SelfdriveD.update_events, "personality = self.astralpilot.choose_personality(CS, self.personality)\n"),
                         (SelfdriveD.update_alerts, "self.astralpilot.add_alerts(CS, alerts, self.AM.current_alert)"),
                         (SelfdriveD.params_thread, "self.astralpilot.read_params("),
                         (SelfdriveD.step, "self.astralpilot.publish()\n    self.publish_selfdriveState(CS)"),
                         (SelfdriveD.step, "self.astralpilot.update(CS, ")):
      assert line in inspect.getsource(method), line

  def test_the_messages(self):
    assert {'astralpilotState', 'astralpilotPandaState', 'astralpilotCommand', 'astralpilotMap', 'astralpilotCruise'} <= set(messaging.SERVICE_LIST)
    for name, number in (("astralpilotState", 137), ("astralpilotPandaState", 138), ("astralpilotCommand", 139), ("astralpilotMap", 140),
                         ("astralpilotCruise", 141)):
      field = log.Event.schema.fields[name]
      assert field.proto.ordinal.explicit == number, "one of the numbers comma keeps free for forks"


class TestNothingElse(OpenpilotTestCase):
  def test_only_through_the_gate(self):
    """comma's files import our driving from one of these places, and nothing past them"""
    allowed = {"openpilot.astralpilot": {"connection", "driving", "updates"},
               "openpilot.astralpilot.driving": {"is_engaged", "is_partly_engaged", "selfdrive_timeout"},
               "openpilot.astralpilot.driving.selfdrive": {"selfdrive"}}
    files = subprocess.run(["git", "grep", "-l", "astralpilot", "--", "openpilot/*.py"], cwd=BASEDIR, capture_output=True, text=True).stdout.split()
    if not files:
      self.skipTest("not a git checkout")
    for path in files:
      if path.startswith("openpilot/astralpilot/"):
        continue
      with open(os.path.join(BASEDIR, path)) as f:
        tree = ast.parse(f.read())
      for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and re.match(r"openpilot\.astralpilot(\.driving.*)?$", node.module or ""):
          assert {a.name for a in node.names} <= allowed.get(node.module or "", set()), (path, node.module)
