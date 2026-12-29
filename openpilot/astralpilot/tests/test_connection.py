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
from openpilot.astralpilot.quiet import Quiet
from openpilot.cereal import log
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.events import EVENTS, Alert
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
    assert athenad.listDataDirectory() == [], "comma can't ask for them either"
    asked = athenad.uploadFilesToUrls([{"fn": f"{drive.name}/{name}", "url": "http://localhost/x", "headers": {}} for name in ("qlog.zst", "qcamera.ts")])
    assert asked == {"enqueued": 0, "items": [], "failed": [f"{drive.name}/qlog.zst", f"{drive.name}/qcamera.ts"]}
    newer = drive.with_name("00000002--0123456789--0")
    newer.mkdir()
    (newer / "qlog.zst").write_bytes(b"x")
    connection.switch(self.params, True)  # it is on already
    assert [fn for _, _, fn in up.list_upload_files(False)] == [str(newer / "qlog.zst")]
    assert athenad.listDataDirectory() == [f"{newer.name}/qlog.zst"]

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
  def setup_method(self):
    self.params, self.now = Params(), 0.0
    self.quiet = Quiet(self.params, lambda: self.now)

  def hear(self, *alerts: tuple[str, int], brake: float | None = None, main_off: float = 99.0, seconds: float = 1.0) -> list[tuple[float, int]]:
    """Each alert for 0.2 s, as openpilot gives them, one after the other. What is played, and from when. brake, main_off: from then on"""
    heard: list[tuple[float, int]] = []
    for step in range(round(seconds / 0.05)):
      at = self.now = round(step * 0.05, 2)
      name, sound = alerts[step // 4] if step // 4 < len(alerts) else ("", AudibleAlert.none)
      CS = NS(brakePressed=brake is not None and at >= brake - 1e-6, cruiseState=NS(available=at < main_off - 1e-6))
      played = self.quiet.sound({"selfdriveState": NS(alertType=name, alertSound=NS(raw=sound)), "carState": CS})
      if played != (heard[-1][1] if heard else AudibleAlert.none):
        heard.append((round(at, 2), played))
    return heard

  def test_only_the_chimes_of_what_the_driver_does(self):
    names = {number: name for name, number in log.OnroadEvent.EventName.schema.enumerants.items()}
    alerts = [(f"{names[event]}/{kind}", alert.audible_alert) for event, by_type in EVENTS.items() for kind, alert in by_type.items()
              if isinstance(alert, Alert) and alert.audible_alert != AudibleAlert.none]
    assert all(self.hear(alert, seconds=0.2)[0] == (0.0, alert[1]) for alert in alerts), "it is off"
    self.params.put_bool("QuietMode", True, block=True)
    heard = {name: self.hear((name, sound)) for name, sound in alerts}
    assert {name for name, h in heard.items() if not h} == {"pcmEnable/enable", "buttonEnable/enable", "buttonCancel/userDisable", "parkBrake/userDisable",
                                                            "pedalPressed/userDisable", "steerDisengage/userDisable"}
    late = {name for name, h in heard.items() if h and h[0] == (quiet.WAIT, AudibleAlert.disengage)}
    assert late == {"pcmDisable/userDisable", "wrongCruiseMode/userDisable"}
    assert all(heard[name][0] == (0.0, sound) for name, sound in alerts if heard[name] and name not in late), "warnings, and what doesn't work"

  def test_ours(self):
    self.params.put_bool("QuietMode", True, block=True)
    for name, heard in (("SteeringStarts", []), ("SteeringEnds", []), ("SteeringOff", [0.0]), ("SteeringEndsWithMain", [0.0])):
      assert [at for at, sound in self.hear((f"astralpilot{name}", AudibleAlert.disengage)) if sound] == heard, name

  def test_the_car_ends_it(self):
    """A moment before the brake shows, if it was the driver's"""
    self.params.put_bool("QuietMode", True, block=True)
    ends = ("pcmDisable/userDisable", AudibleAlert.disengage)
    assert self.hear(ends) == [(0.4, AudibleAlert.disengage), (0.65, AudibleAlert.none)]
    for brake in (0.0, 0.05, 0.2, 0.35):
      assert self.hear(ends, brake=brake) == [], brake
    assert self.hear(ends, brake=0.5)[0] == (0.4, AudibleAlert.disengage)
    assert self.hear(ends, brake=0.05, main_off=0.0)[0] == (0.0, AudibleAlert.disengage), "the steering ends as well"
    prompt = ("driverDistracted2/permanent", AudibleAlert.promptDistracted)
    assert self.hear(ends, prompt) == [(0.2, AudibleAlert.promptDistracted), (0.4, AudibleAlert.none), (0.75, AudibleAlert.disengage)]
    assert self.hear(ends, prompt, brake=0.3) == [(0.2, AudibleAlert.promptDistracted), (0.4, AudibleAlert.none)]
    main = ("astralpilotSteeringEndsWithMain", AudibleAlert.disengage)
    assert self.hear(("", AudibleAlert.none), main, brake=0.0) == [(0.2, AudibleAlert.disengage), (0.4, AudibleAlert.none)]
    assert self.hear(ends, ("buttonEnable/enable", AudibleAlert.engage)) == [], "on again"
    assert self.hear(ends, ("fcw/permanent", AudibleAlert.warningSoft)) == [(0.2, AudibleAlert.warningSoft), (0.4, AudibleAlert.none)]
