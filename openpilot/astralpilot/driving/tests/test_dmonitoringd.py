from types import SimpleNamespace as NS
from unittest import mock

from openpilot.astralpilot.driving import dmonitoringd
from openpilot.cereal import log, messaging
from opendbc.car.structs import car
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.monitoring import dmonitoringd as commas
from openpilot.selfdrive.monitoring.policy import DriverMonitoring
from openpilot.selfdrive.monitoring.test_monitoring import msg_NO_FACE_DETECTED


class TestDriverMonitoring(OpenpilotTestCase):
  def sm(self, enabled, alone=None):
    pm = messaging.PubMaster(['selfdriveState', 'astralpilotState'])
    sm = dmonitoringd.SubMaster(['selfdriveState', 'carState'], poll='selfdriveState')
    if alone is not None:
      msg = messaging.new_message('astralpilotState', valid=True)
      msg.astralpilotState.steeringAlone = alone
      pm.send('astralpilotState', msg)
    msg = messaging.new_message('selfdriveState', valid=True)
    msg.selfdriveState.enabled = enabled
    pm.send('selfdriveState', msg)
    sm.update(1000)
    return sm

  def test_engaged_while_it_only_steers(self):
    for enabled, alone in ((False, None), (True, None), (False, False), (False, True), (True, False), (True, True)):
      sm = self.sm(enabled, alone)
      assert sm['selfdriveState'].enabled is (enabled or bool(alone)), (enabled, alone)

  def test_never_waited_for(self):
    sm = self.sm(True)
    assert sm.all_checks(['astralpilotState']) and not sm.seen['astralpilotState']

  def test_an_old_word_does_not_count(self):
    sm = self.sm(False, True)
    sm.alive['astralpilotState'] = False
    assert not sm['selfdriveState'].enabled

  def test_the_gas_is_no_sign_of_attention_then(self):
    for enabled, alone in ((False, None), (True, False), (False, False), (False, True)):
      sm = self.sm(enabled, alone)
      sm.data['carState'] = car.CarState.new_message(gasPressed=True, steeringPressed=True, vEgo=20.0).as_reader()
      CS = sm['carState']
      assert CS.gasPressed is not bool(alone) and CS.steeringPressed and CS.vEgo == 20.0, (enabled, alone)

  def test_nobody_to_see_and_a_foot_on_the_gas(self):
    """comma's own policy, two minutes of it: without a face it asks for a hand on the wheel, and has to go on asking"""
    worst = {}
    for alone in (False, True):
      sm = self.sm(not alone, alone)  # the first with cruise on
      sm.data['driverStateV2'] = msg_NO_FACE_DETECTED
      sm.data['extrinsicsCalibration'] = log.ExtrinsicsCalibration.new_message(rpyCalib=[0., 0., 0.]).as_reader()
      model = log.ModelDataV2.new_message()
      model.meta.disengagePredictions.brakeDisengageProbs = [0.0]
      sm.data['modelV2'] = model.as_reader()
      sm.data['carState'] = car.CarState.new_message(gasPressed=True, vEgo=25.0, gearShifter='drive').as_reader()
      policy, levels = DriverMonitoring(), []
      with mock.patch.object(dmonitoringd.SubMaster, 'steers_alone', lambda _, alone=alone: alone):
        for _ in range(round(120 / 0.05)):
          policy.run_step(sm)
          levels.append(policy.get_state_packet().driverMonitoringState.alertLevel.raw)
      worst[alone] = max(levels)
    assert worst == {False: 0, True: 3}, worst

  def test_commas_own_loop_runs_with_it(self):
    seen = NS()
    with mock.patch.object(commas, "dmonitoringd_thread", side_effect=lambda: setattr(seen, "messaging", commas.messaging)), \
         mock.patch.object(commas, "messaging", commas.messaging):
      dmonitoringd.main()
    assert seen.messaging.SubMaster is dmonitoringd.SubMaster and seen.messaging.PubMaster is messaging.PubMaster
