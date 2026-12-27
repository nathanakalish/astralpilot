"""Hands this device's drives over to the bridge it is paired with, and writes what the screen shows into BridgeState.

A daemon, as athenad: it runs from the moment a code was scanned until the pairing is gone, and openpilot drives on without it.
"""
import contextlib
import hashlib
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.astralpilot.bridge.client import Bridge, Full, NotPaired, Pairing, Unreachable, parse_code
from openpilot.astralpilot.bridge.requests import Requests
from openpilot.astralpilot.version import VERSION
from openpilot.cereal import log
from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.loggerd.uploader import listdir_by_creation
from openpilot.system.loggerd.xattr_cache import getxattr, setxattr

SEGMENT = re.compile(r"([0-9a-f]{8}--[0-9a-f]{10})--\d+")
FILES = ("qlog.zst", "qcamera.ts", "rlog.zst")
HANDED_OVER = "user.bridge"  # on a file: which bridge has it
SYNC = 60  # s
RETRY = (10, 30, 60)  # s
SETTLED = 60  # s: without openpilot running, a file nobody wrote to for this long is finished
REFRESH = 5  # s between two updates of what the screen shows
MODELS = {"mici": "comma 4", "tizi": "comma 3X", "tici": "comma 3"}


def hardware_id(serial: str) -> str:
  """Tells the bridge that it is the same device as before, not which one it is"""
  return hashlib.sha256(f"astralpilot bridge {serial}".encode()).hexdigest()[:32]


class Metering:
  """Whether the connection is metered at this moment. NetworkMetered follows a change only after up to 10 s, and until then says no. The network type is quick
  to ask for, the rest isn't: on Wi-Fi it means reading files as root"""
  AGAIN = 10  # s

  def __init__(self, clock: Callable[[], float]):
    self.clock = clock
    self.type: object = None
    self.metered, self.asked = True, 0.0

  def __call__(self) -> bool:
    now, network_type = self.clock(), HARDWARE.get_network_type()
    if network_type == log.DeviceState.NetworkType.none:
      self.type = None
      return True
    if network_type != self.type or now - self.asked > self.AGAIN:
      self.type, self.asked, self.metered = network_type, now, HARDWARE.get_network_metered(network_type)
    return self.metered


class Link:
  def __init__(self, params: Params, root: Path, clock: Callable[[], float] = time.monotonic):
    self.params, self.root, self.clock = params, root, clock
    self.bridge: Bridge | None = None
    self.requests: Requests | None = None
    self.told: dict[str, int] | None = None  # the files the bridge knows we have, None if it has to hear all of them
    self.metered = Metering(clock)
    saved = params.get("BridgeState")
    self.shown: dict | None = saved if isinstance(saved, dict) else None  # when it was last heard from is still true after a restart
    self.next_sync = 0.0
    self.failures = 0

  # Pairing

  def wanted(self) -> bool:
    return self.params.get("BridgeLink") is not None or self.params.get("BridgeCode") is not None

  def show(self, state: str, **more) -> None:
    new = {"state": state, **more}
    if new != self.shown:
      self.shown = new
      self.params.put("BridgeState", new, block=True)

  def software(self) -> dict[str, str]:
    return {"name": "Astralpilot", "version": VERSION, "branch": self.params.get("GitBranch") or ""}

  def pair(self, text: str) -> None:
    self.show("pairing")
    try:
      pairing, code = parse_code(text)
      device_type = HARDWARE.get_device_type()
      Bridge(pairing, self.software()).pair(code, hardware_id(self.params.get("HardwareSerial") or HARDWARE.get_serial()), MODELS.get(device_type, device_type))
      self.params.put("BridgeLink", {"addresses": pairing.addresses, "fingerprint": pairing.fingerprint, "token": pairing.token}, block=True)
      self.next_sync = 0.0
    except (ValueError, NotPaired):
      self.show("refused")
    except Unreachable:
      cloudlog.exception("bridge: pairing failed")
      self.show("not_found")
    finally:
      if self.params.get("BridgeCode") == text:  # used up, whatever came of it
        self.params.remove("BridgeCode")

  def current(self) -> Bridge | None:
    """The bridge we are paired with now. The screen may have changed that a moment ago"""
    pairing = Pairing.load(self.params.get("BridgeLink"))
    if pairing is None:
      self.forget()
    elif self.bridge is None or self.bridge.pairing != pairing:
      self.forget()
      self.bridge = Bridge(pairing, self.software())
      self.requests = Requests(self.params, pairing, self.software())
      self.requests.start()
    return self.bridge

  def forget(self) -> None:
    if self.bridge is not None:
      self.bridge.close()
    if self.requests is not None:
      self.requests.stop()
    self.bridge, self.requests, self.told, self.failures = None, None, None, 0

  # Drives

  def recorded(self, mark: bytes) -> dict[str, int]:
    """Finished files that the bridge doesn't have, with their sizes"""
    folders = [d for d in listdir_by_creation(str(self.root)) if SEGMENT.fullmatch(d)]
    newest = folders[-1].rpartition("--")[0] if folders else ""
    found = {}
    for folder in folders:
      with contextlib.suppress(OSError):  # the deleter may be faster
        stats = {entry.name: entry.stat() for entry in os.scandir(self.root / folder)}
        if any(name.endswith(".lock") for name in stats) and self.being_written(stats, folder.startswith(newest)):
          continue
        for name in FILES:
          if name in stats and stats[name].st_size > 0 and getxattr(str(self.root / folder / name), HANDED_OVER) != mark:
            found[f"{folder}/{name}"] = stats[name].st_size
    return found

  def being_written(self, stats: dict[str, os.stat_result], in_newest_drive: bool) -> bool:
    """A lock stands next to files loggerd writes. When the power goes it stays behind"""
    quiet = time.time_ns() / 1e9 - max(s.st_mtime for s in stats.values())
    return quiet < SETTLED or (in_newest_drive and not self.params.get_bool("IsOffroad"))

  def handed_over(self, name: str, mark: bytes) -> None:
    if self.told is not None:
      self.told.pop(name, None)
    with contextlib.suppress(OSError):  # deleted in the meantime
      setxattr(str(self.root / name), HANDED_OVER, mark)

  def step(self) -> None:
    if text := self.params.get("BridgeCode"):
      self.pair(text)
    bridge = self.current()
    if bridge is None or self.clock() < self.next_sync:
      return
    try:
      self.sync(bridge)
      self.failures = 0
    except Unreachable as e:
      cloudlog.warning(f"bridge: {e or type(e).__name__}")
      self.next_sync = self.clock() + RETRY[min(self.failures, len(RETRY) - 1)]
      self.failures += 1
      self.told = None  # who knows whether it heard the last list
      full = isinstance(e, Full)
      if full or self.failures > 1:  # not for a hiccup
        self.show("full" if full else "unreachable", **{k: v for k, v in (self.shown or {}).items() if k in ("files", "bytes", "seen")})
    except NotPaired:
      cloudlog.event("bridge: removed there")
      self.params.remove("BridgeLink")
      self.forget()
      self.show("removed")

  def sync(self, bridge: Bridge) -> None:
    mark = bridge.pairing.fingerprint[:16].encode()
    files = self.recorded(mark)
    have, want = bridge.sync(None if files == self.told else files.items(), self.metered())
    self.next_sync = self.clock() + SYNC
    self.told = files
    for name in files.keys() & have:  # only what we asked about: a name is a path here
      self.handed_over(name, mark)
    self.connected(files)

    def keep_going() -> bool:
      return self.clock() < self.next_sync and not self.metered() and self.params.get("BridgeLink") is not None

    sent, last_shown = 0, self.clock()
    for name, offset in want:
      if not keep_going():
        break
      if name not in files:
        continue
      try:
        data = (self.root / name).read_bytes()
      except OSError:  # the deleter was faster
        continue
      if not bridge.send(name, data, offset, keep_going):
        continue
      self.handed_over(name, mark)
      sent += 1
      if self.clock() - last_shown > REFRESH:
        last_shown = self.clock()
        self.connected(files)
    self.connected(files)
    if want and sent == len(want):
      self.next_sync = self.clock()  # there may be more

  def connected(self, files: dict[str, int]) -> None:
    self.show("on", files=len(files), bytes=sum(files.values()), seen=time.time_ns() // 60_000_000_000 * 60)

  def run(self) -> None:
    while self.wanted():
      try:
        self.step()
      except Exception:
        cloudlog.exception("bridge: unexpected error")
        self.next_sync = self.clock() + SYNC
      time.sleep(1)
    self.forget()


def main() -> None:
  Link(Params(), Path(Paths.log_root())).run()
