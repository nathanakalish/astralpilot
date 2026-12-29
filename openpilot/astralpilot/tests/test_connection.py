"""The switch for the connection to comma, and quiet mode"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from opendbc.car.structs import car
from openpilot.astralpilot import connection, quiet
from openpilot.cereal import log
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.events import EVENTS, ET, Alert
from openpilot.selfdrive.ui.lib import notifications, prime_state
from openpilot.selfdrive.ui.mici.layouts.settings import firehose
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.athena import athenad
from openpilot.system.loggerd import uploader
from openpilot.system.manager.process import DaemonProcess
from openpilot.system.manager.process_config import managed_processes

AudibleAlert = log.SelfdriveState.AudibleAlert


class TestConnection(OpenpilotTestCase):
  def setup_method(self):
    self.params = Params()
    self.CP = car.CarParams.new_message().as_reader()

  def test_on_as_openpilot_has_it(self):
    assert connection.is_on(self.params)
    assert set(connection.PROCESSES) <= set(managed_processes)

  def test_what_runs(self):
    with mock.patch.object(connection, "end") as end:
      for on in (True, False, True):
        connection.switch(self.params, on)
        assert connection.is_on(self.params) == on
        end.reset_mock()
        for name in connection.PROCESSES:
          assert [bool(managed_processes[name].should_run(started, self.params, self.CP)) for started in (False, True)] == [on, on], name
        assert end.called != on

  def test_the_words_are_commas(self):
    assert (connection.SENT, connection.FILE_SENT) == (uploader.UPLOAD_ATTR_NAME, uploader.UPLOAD_ATTR_VALUE)
    assert (connection.SENT, connection.LOG_SENT) == (athenad.LOG_ATTR_NAME, athenad.LOG_ATTR_VALUE_MAX_UNIX_TIME)

  def test_older_drives_stay_here(self):
    """comma gets what is recorded after it was switched on again"""
    drive, logs = Path(Paths.log_root()) / "00000001--0123456789--0", Path(Paths.swaglog_root())
    drive.mkdir(parents=True)
    logs.mkdir(parents=True, exist_ok=True)
    for file in (drive / "qlog.zst", drive / "qcamera.ts", logs / "swaglog.0000000001"):
      file.write_bytes(b"x")
    waiting = [str(p) for p in (drive / "qlog.zst", drive / "qcamera.ts")]
    up = uploader.Uploader("0" * 16, Paths.log_root())
    assert sorted(fn for _, _, fn in up.list_upload_files(False)) == sorted(waiting)
    connection.switch(self.params, False)
    self.params.put("AthenadUploadQueue", [{"path": "x"}], block=True)
    connection.switch(self.params, True)
    uploader.getxattr.__globals__["_cached_attributes"].clear()
    assert list(up.list_upload_files(False)) == [] and self.params.get("AthenadUploadQueue") is None
    assert os.getxattr(logs / "swaglog.0000000001", athenad.LOG_ATTR_NAME) == athenad.LOG_ATTR_VALUE_MAX_UNIX_TIME
    newer = drive.with_name("00000002--0123456789--0")
    newer.mkdir()
    (newer / "qlog.zst").write_bytes(b"x")
    connection.switch(self.params, True)  # it is on already
    assert [fn for _, _, fn in up.list_upload_files(False)] == [str(newer / "qlog.zst")]

  def test_athenad_ends(self):
    daemon = managed_processes["manage_athenad"]
    assert isinstance(daemon, DaemonProcess)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", daemon.module], start_new_session=True)
    self.addCleanup(proc.kill)
    end = time.monotonic() + 10
    while daemon.module not in Path(f"/proc/{proc.pid}/cmdline").read_text() and time.monotonic() < end:
      time.sleep(0.01)
    self.params.put(daemon.param_name, proc.pid, block=True)
    assert daemon.should_run(False, self.params, self.CP) and proc.poll() is None
    connection.switch(self.params, False)
    assert not daemon.should_run(False, self.params, self.CP)
    assert proc.wait(10) == -signal.SIGTERM and self.params.get(daemon.param_name) is None

  def test_somebody_elses_process(self):
    """The number of an athenad from before a restart, which another has now"""
    daemon = managed_processes["manage_athenad"]
    assert isinstance(daemon, DaemonProcess)
    connection.switch(self.params, False)
    self.params.put(daemon.param_name, os.getpid(), block=True)
    with mock.patch.object(connection.os, "killpg") as kill:
      daemon.should_run(False, self.params, self.CP)
      daemon.should_run(False, self.params, self.CP)
    assert not kill.called and self.params.get(daemon.param_name) is None

  def test_no_word_about_an_account(self):
    self.params.put("Offroad_UploadsIgnored", {"text": "x"}, block=True)
    for prime, on, told in ((None, True, True), (-1, False, False), (-1, True, True), (0, True, False), (-1, False, False)):
      if prime is not None:
        self.params.put("PrimeType", prime, block=True)
      connection.switch(self.params, on)
      assert (self.params.get("Offroad_Pairing") is not None) == told, (prime, on)
      prime_state.PrimeState()
      assert (self.params.get("Offroad_Pairing") is not None) == told, (prime, on)
    assert self.params.get("Offroad_UploadsIgnored") is None

  def test_the_screen_does_not_ask(self):
    self.params.put("DongleId", "0" * 16, block=True)
    page = firehose.FirehoseLayout.__new__(firehose.FirehoseLayout)
    page._params, page._running = self.params, True
    asks = prime_state.PrimeState()
    asks._running = True
    messages = notifications.Notifications.__new__(notifications.Notifications)
    messages._params = self.params

    class Enough(Exception):
      pass
    loops = ((firehose, page, "_fetch_firehose_stats", page._update_loop), (prime_state, asks, "_fetch_prime_status", asks._worker_thread),
             (notifications, messages, "_fetch_notifications", messages._worker_thread))
    for module, owner, fetch, loop in loops:
      for on in (True, False):
        self.params.put_bool(connection.KEY, on, block=True)
        with mock.patch.object(owner, fetch, create=True) as fetched, mock.patch.object(module, "drop_realtime"), \
             mock.patch.object(asks, "_fetch_pairing_provider"), mock.patch.object(ui_state, "started", False), mock.patch.object(device, "_awake", True), \
             mock.patch.object(module.time, "sleep", side_effect=Enough), self.assertRaises(Enough):
          loop()
        assert fetched.called == on, module.__name__


class TestQuietMode(OpenpilotTestCase):
  def test_only_the_chimes_of_the_everyday(self):
    params = Params()
    names = {number: name for name, number in log.OnroadEvent.EventName.schema.enumerants.items()}
    states = [NS(alertType=f"{names[event]}/{kind}", alertSound=NS(raw=alert.audible_alert))
              for event, by_type in EVENTS.items() for kind, alert in by_type.items() if isinstance(alert, Alert)]
    assert all(quiet.sound(s, params) == s.alertSound.raw for s in states), "it is off"
    params.put_bool("QuietMode", True, block=True)
    silent = {s.alertType for s in states if quiet.sound(s, params) != s.alertSound.raw}
    assert silent and all(kind in (ET.ENABLE, ET.USER_DISABLE) for kind in (s.partition("/")[2] for s in silent))
    assert "buttonEnable/enable" in silent and "buttonCancel/userDisable" in silent
    assert {s.alertType for s in states if s.alertSound.raw in quiet.CHIMES} - silent == {"startupCruiseCanceled/permanent", "speedTooLow/immediateDisable"}

  def test_ours(self):
    params = Params()
    params.put_bool("QuietMode", True, block=True)
    for name, silent in (("astralpilotSteeringStarts", True), ("astralpilotSteeringEnds", True), ("astralpilotSteeringOff", False)):
      state = NS(alertType=name, alertSound=NS(raw=AudibleAlert.disengage))
      assert (quiet.sound(state, params) == AudibleAlert.none) == silent, name
    state = NS(alertType="buttonEnable/enable", alertSound=NS(raw=AudibleAlert.warningImmediateSystem))
    assert quiet.sound(state, params) == AudibleAlert.warningImmediateSystem, "whatever it is about"

