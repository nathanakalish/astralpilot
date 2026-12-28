from types import SimpleNamespace as NS

from openpilot.astralpilot import driving
from openpilot.astralpilot.driving.dash_speed import SHARE, Speedometer
from openpilot.astralpilot.driving.tests.near import approx
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET


class TestSpeedometer(OpenpilotTestCase):
  def state(self, cruise: float):
    return NS(vEgo=30.0, vEgoCluster=30.0, vCruise=cruise, vCruiseCluster=cruise)

  def test_off_unless_switched_on(self):
    dash, params = Speedometer(), Params()
    dash.read_params(params)
    dash.update(CS := self.state(112.0))
    assert CS == self.state(112.0)
    params.put_bool("MatchSpeedometer", True, block=True)
    dash.read_params(params)
    dash.update(CS)
    assert CS != self.state(112.0)

  def test_the_speedometer_stands_at_the_set_speed(self):
    dash = Speedometer()
    dash.on = True
    dash.update(CS := self.state(112.0))
    assert CS.vCruise * SHARE == approx(112.0) and CS.vCruiseCluster == 112.0
    assert CS.vEgo == 30.0 and CS.vEgoCluster == approx(29.7), "the wheels' speed is left alone"

  def test_no_set_speed_stays_none(self):
    dash = Speedometer()
    dash.on = True
    for none in (V_CRUISE_UNSET, -1, 0):
      dash.update(CS := self.state(none))
      assert CS.vCruise == none

  def test_only_with_openpilots_gas_and_brakes(self):
    for alpha in (True, False):
      CP = NS(carFingerprint=driving.FINGERPRINT, passive=False, openpilotLongitudinalControl=alpha)
      assert (driving.speedometer(CP) is not None) is alpha
