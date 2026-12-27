import hashlib
import http.server
import io
import json
import os
import re
import socketserver
import subprocess
import tarfile
import tempfile
import threading
import urllib.error
from pathlib import Path
from unittest import mock

from openpilot.astralpilot.tailscale import client, daemon
from openpilot.astralpilot.tailscale.client import MACHINE, SHA256, VERSION, Finder, Tailscale
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.system.manager.process import DaemonProcess
from openpilot.system.manager.process_config import managed_processes


def package(version: str = VERSION, programs=("tailscale", "tailscaled"), content: bytes = b"program") -> bytes:
  data = io.BytesIO()
  with tarfile.open(fileobj=data, mode="w:gz") as tar:
    for name in programs:
      info = tarfile.TarInfo(f"tailscale_{version}_{MACHINE}/{name}")
      info.size = len(content)
      tar.addfile(info, io.BytesIO(content))
  return data.getvalue()


class Response(io.BytesIO):
  def __init__(self, data: bytes):
    super().__init__(data)
    self.headers = {"Content-Length": str(len(data))}


class TestClient(OpenpilotTestCase):
  def setup_method(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.dir = Path(tmp.name) / "tailscale"
    self.running: str | None = None
    self.tailscale = Tailscale(self.dir, sudo=(), find=lambda: self.running)

  def install(self, data: bytes, checksum: str | None = None, **kwargs):
    with mock.patch.object(client.urllib.request, "urlopen", return_value=Response(data)) as urlopen, \
         mock.patch.dict(SHA256, {MACHINE: checksum or hashlib.sha256(data).hexdigest()}):
      result = self.tailscale.install(**kwargs)
    assert urlopen.call_args.args[0] == f"https://pkgs.tailscale.com/stable/tailscale_{VERSION}_{MACHINE}.tgz"
    return result

  def test_install(self):
    assert not self.tailscale.ours()
    percent: list[int] = []
    assert self.install(package(content=os.urandom(1 << 20)), progress=percent.append)
    assert self.tailscale.ours() and percent[-1] == 100 and percent == sorted(percent)
    assert sorted(p.name for p in self.dir.iterdir()) == ["ours", "tailscale", "tailscaled"]
    assert os.access(self.dir / "tailscaled", os.X_OK) and self.dir.stat().st_mode & 0o077 == 0

  def test_a_wrong_download_changes_nothing(self):
    assert self.install(package(content=b"good"))
    for data, checksum in ((package(content=b"bad"), "0" * 64), (b"not a package", None), (package(programs=("tailscale",)), None)):
      with self.assertRaises((ValueError, KeyError, tarfile.TarError)):
        self.install(data, checksum)
      assert (self.dir / "tailscaled").read_bytes() == b"good" and self.tailscale.ours()
      assert sorted(p.name for p in self.dir.iterdir()) == ["ours", "tailscale", "tailscaled"]
    assert not self.install(package(content=b"new"), keep_going=lambda: False)
    assert (self.dir / "tailscaled").read_bytes() == b"good"

  def test_checksums_are_pinned(self):
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION) and set(SHA256) == {"arm64", "amd64"}
    assert all(re.fullmatch(r"[0-9a-f]{64}", s) for s in SHA256.values())

  def test_status_over_the_socket(self):
    class Handler(http.server.BaseHTTPRequestHandler):
      def log_request(self, code="-", size="-"):
        pass

      def do_GET(self):
        assert self.path.startswith("/localapi/v0/status") and self.headers["Host"] == "local-tailscaled.sock"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"BackendState": "Running"}).encode())

    assert self.tailscale.status() is None
    self.dir.mkdir()
    self.running = str(self.dir / "s")
    assert self.tailscale.status() is None  # nobody answers
    server = socketserver.UnixStreamServer(self.running, Handler)
    self.addCleanup(server.server_close)
    threading.Thread(target=server.handle_request, daemon=True).start()
    assert self.tailscale.status() == {"BackendState": "Running"}

  def test_finds_a_running_one(self):
    def process(pid: int, name: str, *args: str):
      (self.dir / str(pid)).mkdir(parents=True)
      (self.dir / str(pid) / "comm").write_text(name + "\n")
      (self.dir / str(pid) / "cmdline").write_bytes("\0".join((name, *args)).encode() + b"\0")
    process(1, "init")
    process(20, "sh", "-c", "tailscaled --socket=/no")
    find = Finder(self.dir)
    assert find() is None
    process(300, "tailscaled", "--state=/x", "--socket=/a b/s.sock", "--port=1")
    assert find() == "/a b/s.sock"
    with mock.patch.object(Path, "glob", side_effect=AssertionError("looked at every process again")):
      assert find() == "/a b/s.sock"
    (self.dir / "300/comm").write_text("something else\n")
    assert find() is None
    for args, expected in ((b"tailscaled\0-socket\0/c.sock\0", "/c.sock"), (b"tailscaled\0", "/var/run/tailscale/tailscaled.sock")):
      (self.dir / "300/comm").write_text("tailscaled\n")
      (self.dir / "300/cmdline").write_bytes(args)
      assert Finder(self.dir)() == expected

  def test_stop_leaves_the_owners_own_alone(self):
    ours = str(self.dir / "tailscaled.sock")
    self.dir.mkdir()
    for name in ("tailscale", "tailscaled"):
      (self.dir / name).touch()
    other = "/data/mine/s.sock"
    for is_ours, running, systemd, stopped in ((False, other, False, False), (False, ours, False, False), (True, other, False, False),
                                               (True, ours, True, False), (True, ours, False, True)):
      (self.dir / "ours").touch() if is_ours else (self.dir / "ours").unlink(missing_ok=True)
      self.running = running
      with mock.patch.object(client.subprocess, "run") as run, mock.patch.object(client, "SYSTEMD", self.dir if systemd else self.dir / "none"):
        self.tailscale.stop()
      commands = [c.args[0] for c in run.call_args_list]
      assert commands[0] == ["systemctl", "stop", client.UNIT] and (["pkill", "-x", "tailscaled"] in commands) == stopped

  def test_the_updater_is_tailscales_own(self):
    self.install(package(content=b"""#!/bin/sh
[ "$*" = "update --yes" ] && [ ! -e "$XDG_CACHE_HOME" ] || exit 1
mkdir "$XDG_CACHE_HOME" && echo new > "$XDG_CACHE_HOME/x" && mv "$XDG_CACHE_HOME/x" "${0}d"
"""))
    before = self.tailscale.build()
    assert self.tailscale.build() == before and self.tailscale.update().wait(10) == 0
    assert self.tailscale.build() != before and (self.dir / "tailscaled").read_bytes() == b"new\n" and self.tailscale.ours()
    assert self.tailscale.update().wait(10) == 0  # what an earlier one left behind is gone

  def test_signing_in_keeps_the_owners_settings(self):
    self.running = "/s"
    ok = mock.Mock(returncode=0)
    with mock.patch.object(client.subprocess, "run", return_value=ok) as run:
      self.tailscale.sign_in()  # the owner's own Tailscale: only a link
      commands = [c.args[0] for c in run.call_args_list]
      assert commands == [["tailscale", "--socket=/s", "debug", "localapi", "PATCH", "prefs", '{"WantRunning":true,"WantRunningSet":true}'],
                          ["tailscale", "--socket=/s", "debug", "localapi", "POST", "login-interactive"]]
    self.install(package())
    for times in (1, 1):  # ours is set up once
      with mock.patch.object(client.subprocess, "run", return_value=ok) as run:
        self.tailscale.sign_in()
        self.tailscale.sign_in()
      commands = [c.args[0][2:] for c in run.call_args_list]
      assert commands.count(["set", "--accept-dns=false", "--accept-routes=false", "--hostname=comma"]) == times
      assert not any("login" in c or any("ssh" in a for a in c) for c in commands)
      (self.dir / "configured").unlink()
    with mock.patch.object(client.subprocess, "run", return_value=mock.Mock(returncode=1)) as run:
      assert not self.tailscale.sign_out() and run.call_args.args[0][-1] == "logout"


class FakeTailscale:
  def __init__(self):
    self.ours_there = False
    self.running = False
    self.state: dict = {"BackendState": "NeedsLogin"}
    self.calls: list[str] = []
    self.broken: Exception | None = None
    self.owners = False  # the programs are there, but not from us
    self.updates: list[mock.Mock] = []  # what the updater came to
    self.build_number = 1

  def find(self):
    return "/s" if self.running else None

  def installed(self):
    return self.ours_there or self.owners

  def ours(self):
    return self.ours_there

  def build(self):
    return self.build_number, 0

  def update(self):
    self.calls.append("update")
    return self.updates.pop(0)

  def connect(self):
    self.calls.append("connect")

  def install(self, progress=lambda percent: None, keep_going=lambda: True):
    self.calls.append("install")
    if self.broken:
      raise self.broken
    progress(50)
    if keep_going():
      self.ours_there = True
      return True
    return False

  def start(self):
    self.calls.append("start")
    self.running = True

  def stop(self):
    self.calls.append("stop")
    self.running = False

  def status(self):
    return self.state

  def sign_in(self):
    self.calls.append("sign_in")
    self.state = {"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/x"}

  def sign_out(self):
    self.calls.append("sign_out")
    if self.broken:
      self.state = {"BackendState": "Stopped"}
      return False
    self.state = {"BackendState": "NeedsLogin"}
    return True


class TestDaemon(OpenpilotTestCase):
  def setup_method(self):
    self.now = 0.0
    self.params, self.tailscale = Params(), FakeTailscale()
    self.daemon = daemon.Daemon(self.params, self.tailscale, clock=lambda: self.now)  # ty: ignore[invalid-argument-type]
    self.params.put_bool("TailscaleEnabled", True, block=True)

  def steps(self, count: int = 1, seconds: float = 3.0) -> dict:
    for _ in range(count):
      self.now += seconds
      self.daemon.step()
    return self.daemon.shown or {}

  def test_from_nothing_to_connected(self):
    self.steps()
    assert self.tailscale.calls == ["install"]
    self.steps()
    assert self.tailscale.calls == ["install", "start"]
    assert self.steps(2) == {"state": "sign_in", "url": "https://login.tailscale.com/a/x"}
    self.tailscale.state = {"BackendState": "Running", "TailscaleIPs": ["100.64.0.1", "fd7a::1"],
                            "Self": {"DNSName": "comma.example.ts.net.", "KeyExpiry": "2027-06-24T18:00:00Z", "Online": True}}
    connected = {"state": "on", "name": "comma.example.ts.net", "ip": "100.64.0.1", "expires": "2027-06-24", "online": True}
    assert self.steps(5) == connected and self.params.get("TailscaleState") == connected
    assert self.tailscale.calls == ["install", "start", "sign_in"]

  def test_a_link_is_renewed_and_a_failed_request_repeated(self):
    self.tailscale.ours_there = self.tailscale.running = True
    self.steps()
    self.steps(1, daemon.NEW_LINK + 1)
    assert self.tailscale.calls == ["sign_in", "sign_in"]
    self.tailscale.sign_in = lambda: self.tailscale.calls.append("no link")
    self.tailscale.state = {"BackendState": "NeedsLogin"}
    assert self.steps(3, 31) == {"state": "sign_in", "url": ""}
    assert self.tailscale.calls.count("no link") == 3

  def test_every_answer_is_shown(self):
    self.tailscale.ours_there = self.tailscale.running = True
    for state, shown in (({}, "starting"), ({"BackendState": "NoState"}, "starting"), ({"BackendState": "NeedsMachineAuth"}, "approval"),
                         ({"BackendState": "Stopped"}, "stopped"), ({"BackendState": "Running"}, "on"), ({"BackendState": "Running", "Self": None}, "on"),
                         ({"BackendState": "NeedsLogin", "AuthURL": "https://x"}, "sign_in")):
      self.tailscale.state = state
      assert self.steps()["state"] == shown, state

  def test_failures_wait_longer_and_longer(self):
    self.tailscale.broken = ValueError("the download is damaged")
    assert self.steps()["state"] == "error"
    self.steps(200, 1)
    assert 3 <= self.tailscale.calls.count("install") <= 5
    self.tailscale.broken = None
    self.steps(2, 400)
    assert self.tailscale.running

  def test_without_internet_it_waits_and_goes_on_soon(self):
    for error in (urllib.error.URLError("no route"), TimeoutError(), ConnectionResetError()):
      self.tailscale.broken = error
      assert self.steps(1, 11) == {"state": "waiting"}
    self.steps(300, 1)
    self.tailscale.broken = None
    self.steps(1, 11)
    assert self.tailscale.ours()

  def test_offline_is_shown_and_a_sign_out_waits_for_internet(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running", "Self": {"Online": False}}
    self.params.put_bool("TailscaleSignOut", True, block=True)
    assert self.steps(5)["online"] is False and self.tailscale.calls == []
    self.tailscale.state = {"BackendState": "Running", "Self": {"Online": True}}
    self.steps(2)
    assert self.tailscale.calls == ["sign_out", "sign_in"] and not self.params.get_bool("TailscaleSignOut")

  def test_a_failed_sign_out_does_not_leave_it_stopped(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running"}
    self.tailscale.broken = ConnectionResetError()
    self.params.put_bool("TailscaleSignOut", True, block=True)
    self.steps(2)
    assert self.tailscale.calls == ["sign_out", "connect", "stop", "start"]

  def test_the_owners_own_is_used_and_never_replaced(self):
    self.tailscale.owners = True
    self.steps()
    assert self.tailscale.calls == ["start"]
    self.tailscale.state = {"BackendState": "Running"}
    self.params.put_bool("IsOffroad", True, block=True)
    self.steps(3, daemon.UPDATE)
    assert self.tailscale.calls == ["start"]

  def test_a_restarting_one_is_not_replaced_at_once(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running"}
    self.steps()
    self.tailscale.running = False
    self.steps(4, 3)
    assert self.tailscale.calls == []
    self.steps(3, 3)
    assert self.tailscale.calls == ["start"]

  def test_connects_once_when_it_was_told_to_disconnect(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Stopped"}
    assert self.steps(4) == {"state": "stopped"} and self.tailscale.calls == ["connect"]

  def test_no_download_before_the_clock_is_right(self):
    with mock.patch.object(daemon, "system_time_valid", return_value=False):
      assert self.steps()["state"] == "waiting" and self.tailscale.calls == []

  def test_sign_out(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running"}
    self.steps()
    self.params.put_bool("TailscaleSignOut", True, block=True)
    assert self.steps(2)["state"] == "sign_in"
    assert self.tailscale.calls == ["sign_out", "sign_in"] and not self.params.get_bool("TailscaleSignOut")

  def updater(self, returncode: int | None) -> mock.Mock:
    process = mock.Mock(returncode=returncode)
    process.poll = lambda: process.returncode
    self.tailscale.updates.append(process)
    return process

  def test_it_updates_itself_and_is_restarted(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running"}
    self.params.put_bool("IsOffroad", False, block=True)
    process = self.updater(None)
    self.steps(3, daemon.FIRST_UPDATE)
    assert self.tailscale.calls == []  # not while driving
    self.params.put_bool("IsOffroad", True, block=True)
    self.steps(5)
    assert self.tailscale.calls == ["update"]  # it takes its time, and nothing else waits for it
    self.tailscale.build_number, process.returncode = 2, 0
    self.steps(2)
    assert self.tailscale.calls == ["update", "stop", "start"]
    self.updater(0)  # a day later there is nothing new
    self.steps(1, daemon.UPDATE)
    assert self.steps(5)["state"] == "on" and self.tailscale.calls == ["update", "stop", "start", "update"]

  def test_a_failed_update_disturbs_nothing(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running"}
    self.params.put_bool("IsOffroad", True, block=True)
    self.updater(1), self.updater(None)
    self.steps(1, daemon.FIRST_UPDATE)
    assert self.steps(20)["state"] == "on" and self.tailscale.calls == ["update"]
    self.steps(1, daemon.UPDATE_RETRY)
    assert self.tailscale.calls == ["update"] * 2
    self.params.put_bool("TailscaleSignOut", True, block=True)
    self.steps()
    assert self.tailscale.calls[:3] == ["update", "update", "sign_out"]

  def test_switching_off_ends_the_updater(self):
    self.tailscale.ours_there, self.tailscale.running, self.tailscale.state = True, True, {"BackendState": "Running"}
    self.params.put_bool("IsOffroad", True, block=True)
    process = self.updater(None)
    self.steps(1, daemon.FIRST_UPDATE)
    self.params.put_bool("TailscaleEnabled", False, block=True)
    self.daemon.run()
    assert process.terminate.called and self.tailscale.calls == ["update", "stop"]

  def test_switching_off(self):
    self.tailscale.ours_there = self.tailscale.running = True
    self.steps()
    self.params.put_bool("TailscaleEnabled", False, block=True)
    self.daemon.run()
    assert self.tailscale.calls[-1] == "stop" and self.params.get("TailscaleState") is None


class TestInOpenpilot(OpenpilotTestCase):
  def test_openpilot_does_not_wait_for_it(self):
    # a process in managerState that should run and doesn't keeps openpilot from engaging
    process = managed_processes["tailscale"]
    assert isinstance(process, DaemonProcess) and not process.get_process_state_msg().shouldBeRunning
    params = Params()
    assert not process.should_run(False, params, None)
    params.put_bool("TailscaleEnabled", True, block=True)
    assert process.should_run(True, params, None)

  def test_the_state_is_not_logged(self):
    with open(os.path.join(BASEDIR, "openpilot/astralpilot/params_keys.inc")) as f:
      assert re.search(r'"TailscaleState", \{[^}]*DONT_LOG', f.read())  # it holds the sign-in link

  def test_start_script(self):
    with tempfile.TemporaryDirectory() as d:
      root = Path(d)
      for sub in ("bin", "ts", "params/d"):
        (root / sub).mkdir(parents=True)
      log = root / "log"
      for name, body in (("sudo", f'echo "$@" >> {log}'), ("pgrep", f"[ -e {root}/running ]")):
        (root / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (root / "bin" / name).chmod(0o755)
      env = {**os.environ, "PATH": f"{root}/bin:{os.environ['PATH']}", "TAILSCALE_DIR": str(root / "ts"), "PARAMS_ROOT": str(root / "params")}

      def run() -> str:
        log.unlink(missing_ok=True)
        subprocess.run([str(client.START)], env=env, check=True, timeout=10)
        for _ in range(20):  # without systemd it runs in the background
          if log.exists() and "tailscaled" in log.read_text():
            break
          threading.Event().wait(0.05)
        return log.read_text() if log.exists() else ""

      (root / "ts/tailscaled").write_text("")
      (root / "ts/tailscaled").chmod(0o755)
      assert run() == ""  # switched off
      (root / "params/d/TailscaleEnabled").write_text("1")
      command = run()
      assert f"{root}/ts/tailscaled --state={root}/ts/tailscaled.state" in command and "--no-logs-no-support" in command
      if "systemd-run" in command:
        assert f"--unit={client.UNIT}" in command and "ExecCondition=" in command
        # the journal goes into the driving logs, and Tailscale prints the sign-in link and the account
        assert "--property=StandardOutput=null --property=StandardError=null" in command
      (root / "running").touch()
      assert run() == ""  # one is enough
      (root / "running").unlink()
      (root / "ts/tailscaled").unlink()
      assert run() == ""  # not installed yet

  def test_it_starts_before_the_build(self):
    with open(os.path.join(BASEDIR, "launch_chffrplus.sh")) as f:
      launch = f.read()
    assert launch.index("tailscale/start.sh") < launch.index("./build.py")
