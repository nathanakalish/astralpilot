"""Small mistakes in openpilot that this version puts right."""
import os
from unittest import mock

import numpy as np

import openpilot.system.loggerd.deleter as deleter
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd.test import test_locationd_scenarios as scenarios
from openpilot.system.loggerd.tests.loggerd_tests_common import UploaderTestCase


class TestBookmarkedFootage(UploaderTestCase):
  def test_a_bookmark_counts_after_the_first_look(self):
    minutes = [self.make_file_with_data(self.seg_format.format(i), "fcamera.hevc", 0.001) for i in range(5)]
    with mock.patch.object(deleter, "get_available_bytes", return_value=0):
      assert deleter.deleter_step() == (True, str(minutes[0].parent))
      os.setxattr(minutes[2].parent, deleter.PRESERVE_ATTR_NAME, deleter.PRESERVE_ATTR_VALUE)  # as loggerd does, in another process
      gone = [deleter.deleter_step()[1] for _ in range(4)]
    assert gone == [str(minutes[i].parent) for i in (3, 4, 1, 2)], "the bookmarked minute and the one before it go last"

  def test_a_minute_that_disappears(self):
    assert not deleter.has_preserve_xattr("not-there--0")


class TestLocationAfterBadInput(OpenpilotTestCase):
  def test_it_recovers_in_the_same_time(self):
    """However long the gyroscope was wrong"""
    back = []
    for count in (scenarios.CONSISTENT_SPIKES_COUNT, 3 * scenarios.CONSISTENT_SPIKES_COUNT):
      with mock.patch.object(scenarios, "CONSISTENT_SPIKES_COUNT", count):
        _, replayed = scenarios.run_scenarios(scenarios.Scenario.GYRO_CONSISTENT_SPIKES)
      changes = np.diff(replayed["inputs_flag"])
      assert -1.0 in changes and 1.0 in changes, count
      back.append(int(np.flatnonzero(changes == 1.0)[0]))
    assert 0 < back[1] - back[0] < 40, "only as much later as the bad input went on"


class TestChoiceFromAnotherVersion(OpenpilotTestCase):
  def test_the_default_is_shown(self):
    from openpilot.selfdrive.ui.mici.widgets.button import BigMultiParamToggle
    toggle = object.__new__(BigMultiParamToggle)
    toggle._param, toggle._params, toggle._options = "LongitudinalPersonality", Params(), ["aggressive", "standard", "relaxed"]
    default = Params().get_default_value("LongitudinalPersonality")
    with mock.patch.object(BigMultiParamToggle, "set_value") as shown:
      for saved, expected in ((0, 0), (2, 2), (3, default), (-1, default)):
        Params().put("LongitudinalPersonality", saved, block=True)
        toggle._load_value()
        shown.assert_called_with(toggle._options[expected])
      Params().remove("LongitudinalPersonality")
      toggle._load_value()
      shown.assert_called_with(toggle._options[default])
