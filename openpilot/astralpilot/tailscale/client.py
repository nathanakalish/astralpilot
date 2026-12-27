"""Tailscale on the comma: its official build, kept in /data/tailscale, so updates of openpilot and of the OS don't touch it. It brings its own updater.

A Tailscale that already runs on the device is used as it is.
"""
import hashlib
import http.client
import json
import os
import socket
import subprocess
import tarfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

VERSION = "1.106.6"  # the one to start with
SHA256 = {  # from pkgs.tailscale.com/stable/tailscale_<version>_<machine>.tgz.sha256
  "arm64": "76acc25127c51ea02241030e996e986144d8b9e1097140bba84bd37853ed0c28",
  "amd64": "c5913f5e0ffe507759df6bdc318c6668b808dd798dd48ccdb085403c3b702eb7",
}
URL = "https://pkgs.tailscale.com/stable/tailscale_{version}_{machine}.tgz"
MACHINE = {"aarch64": "arm64", "x86_64": "amd64"}.get(os.uname().machine, "arm64")

DIR = Path("/data/tailscale")
PROGRAMS = ("tailscale", "tailscaled")
START = Path(__file__).with_name("start.sh")
UNIT = "astralpilot-tailscale"  # as in start.sh
SYSTEMD = Path("/run/systemd/system")
NAME = "comma"  # on the tailnet; it can be renamed there


class UnixConnection(http.client.HTTPConnection):
  def __init__(self, path: str, timeout: float):
    super().__init__("local-tailscaled.sock", timeout=timeout)
    self._path = path

  def connect(self):
    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    self.sock.settimeout(self.timeout)
    self.sock.connect(self._path)


class Finder:
  """The control socket of the Tailscale that runs on this device, whoever started it. None without one."""
  def __init__(self, proc: Path = Path("/proc")):
    self._proc = proc
    self._process: Path | None = None  # looking at every process each time would be expensive
    self._socket = ""

  def __call__(self) -> str | None:
    if self._process is None or not self._is_tailscaled(self._process):
      self._process = next((p for p in self._proc.glob("[0-9]*") if self._is_tailscaled(p)), None)
      self._socket = self._socket_of(self._process) if self._process else ""
    return self._socket or None

  @staticmethod
  def _is_tailscaled(process: Path) -> bool:
    try:
      return (process / "comm").read_text().strip() == "tailscaled"
    except OSError:
      return False

  @staticmethod
  def _socket_of(process: Path) -> str:
    try:
      args = (process / "cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
      return ""
    for i, arg in enumerate(args):
      if arg.lstrip("-").startswith("socket="):
        return arg.split("=", 1)[1]
      if arg.lstrip("-") == "socket" and i + 1 < len(args):
        return args[i + 1]
    return "/var/run/tailscale/tailscaled.sock"


class Tailscale:
  def __init__(self, directory: Path = DIR, sudo: tuple[str, ...] = ("sudo", "-n"), find: Callable[[], str | None] | None = None):
    self.dir, self.sudo, self.find = directory, sudo, find or Finder()

  # ***** the programs *****

  def installed(self) -> bool:
    return all((self.dir / program).is_file() for program in PROGRAMS)

  def ours(self) -> bool:
    """Whether we installed them. The owner's own are used, but never replaced or stopped."""
    return self.installed() and (self.dir / "ours").exists()

  def build(self) -> tuple[int, int]:
    """Changes when the program is replaced"""
    stat = (self.dir / "tailscaled").stat()
    return stat.st_ino, stat.st_mtime_ns

  def install(self, progress: Callable[[int], None] = lambda percent: None, keep_going: Callable[[], bool] = lambda: True) -> bool:
    """Downloads and checks the first version, and puts it in place. False when told to stop."""
    self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    package = self.dir / "download.tgz"
    new = {program: self.dir / f"{program}.new" for program in PROGRAMS}
    try:
      digest, done = hashlib.sha256(), 0
      with urllib.request.urlopen(URL.format(version=VERSION, machine=MACHINE), timeout=20) as r, open(package, "wb") as f:
        size = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 18):
          if not keep_going():
            return False
          f.write(chunk)
          digest.update(chunk)
          done += len(chunk)
          progress(100 * done // size if size else 0)
      if digest.hexdigest() != SHA256[MACHINE]:
        raise ValueError("the download is damaged")

      with tarfile.open(package) as tar:
        for program, path in new.items():
          source = tar.extractfile(f"tailscale_{VERSION}_{MACHINE}/{program}")
          assert source is not None
          with open(path, "wb") as f:
            while chunk := source.read(1 << 20):
              f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
          path.chmod(0o755)
      for program, path in new.items():
        os.replace(path, self.dir / program)
      (self.dir / "ours").touch()
      return True
    finally:
      for path in (package, *new.values()):
        path.unlink(missing_ok=True)

  def update(self) -> subprocess.Popen:
    """Starts Tailscale's own updater: it looks for a newer version, checks who signed it, and puts it in place. Tailscale's auto-update setting would run it
    as well, but only finds programs in /usr, which can't be written to here."""
    cache = self.dir / "cache"  # the usual place can't be written to either
    subprocess.run([*self.sudo, "rm", "-rf", str(cache)], check=False, timeout=30, capture_output=True)  # left behind when the power went
    gently = ("env", f"XDG_CACHE_HOME={cache}", "nice", "-n", "15", "timeout", "1800")
    return subprocess.Popen([*self.sudo, *gently, str(self.dir / "tailscale"), "update", "--yes"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

  # ***** running *****

  def start(self) -> None:
    subprocess.run([str(START)], check=True, timeout=30, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env={**os.environ, "TAILSCALE_DIR": str(self.dir)})

  def stop(self) -> None:
    """Only the one start.sh started"""
    subprocess.run([*self.sudo, "systemctl", "stop", UNIT], check=False, timeout=30, capture_output=True)
    if not SYSTEMD.is_dir() and self.ours() and self.find() == str(self.dir / "tailscaled.sock"):
      subprocess.run([*self.sudo, "pkill", "-x", "tailscaled"], check=False, timeout=30, capture_output=True)

  def status(self) -> dict | None:
    """What tailscaled says about itself, None if it doesn't answer"""
    if (path := self.find()) is None:
      return None
    connection = UnixConnection(path, timeout=3)
    try:
      connection.request("GET", "/localapi/v0/status?peers=false")
      response = connection.getresponse()
      return json.loads(response.read()) if response.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
      return None
    finally:
      connection.close()

  def _command(self, *args: str) -> bool:
    if (path := self.find()) is None:
      return False
    program = self.dir / "tailscale"
    command = [*self.sudo, str(program) if program.is_file() else "tailscale", f"--socket={path}", *args]
    try:
      return subprocess.run(command, check=False, timeout=20, capture_output=True).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
      return False

  def connect(self) -> bool:
    return self._command("debug", "localapi", "PATCH", "prefs", '{"WantRunning":true,"WantRunningSet":true}')

  def sign_in(self) -> None:
    """Asks for a sign-in link, which status() then has as AuthURL. Not with `tailscale login`: that starts over with empty settings, and an expired sign-in
    could no longer be extended in the admin console."""
    if self.ours() and not (configured := self.dir / "configured").exists():
      # the device's own DNS stays as it is, and it takes no routes from others. The owner can change these later
      if self._command("set", "--accept-dns=false", "--accept-routes=false", f"--hostname={NAME}"):
        configured.touch()
    self.connect()
    self._command("debug", "localapi", "POST", "login-interactive")

  def sign_out(self) -> bool:
    return self._command("logout")
