"""planner.py, mpc.py, longcontrol.py and lane_change.py stand in for some of comma's functions. When comma changes one of those, this fails: look at what
changed, take over what belongs in ours, then put the new number here."""
import hashlib
import inspect

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.lib import desire_helper, longcontrol, longitudinal_planner
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib import long_mpc
from openpilot.selfdrive.monitoring import dmonitoringd

SEEN = {
  "longitudinal_planner.get_cruise_accel": "51523bb77a7a",
  "longitudinal_planner.LongitudinalPlanner": "f7831523abf2",
  "long_mpc.LongitudinalMpc": "18a6bfd0378b",
  "long_mpc.get_T_FOLLOW": "85cda95889f8",
  "long_mpc.get_safe_obstacle_distance": "2c3e4cbfeeb8",
  "longcontrol.LongControl": "3ab831e90012",
  "longcontrol.long_control_state_trans": "6b51254b4899",
  "desire_helper.DesireHelper": "709e343ef092",
  "dmonitoringd.dmonitoringd_thread": "4e14793debc0",
}


def fingerprint(thing) -> str:
  return hashlib.sha256(inspect.getsource(thing).encode()).hexdigest()[:12]


class TestCommasCode(OpenpilotTestCase):
  def test_nothing_changed(self):
    things = (longitudinal_planner.get_cruise_accel, longitudinal_planner.LongitudinalPlanner, long_mpc.LongitudinalMpc, long_mpc.get_T_FOLLOW,
              long_mpc.get_safe_obstacle_distance, longcontrol.LongControl, longcontrol.long_control_state_trans, desire_helper.DesireHelper,
              dmonitoringd.dmonitoringd_thread)
    now = {f"{t.__module__.rsplit('.', 1)[1]}.{t.__qualname__}": fingerprint(t) for t in things}
    assert now == SEEN, {k: v for k, v in now.items() if SEEN.get(k) != v}
