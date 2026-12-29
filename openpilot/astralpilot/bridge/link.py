"""Hands this device's drives over to the bridge it is paired with, and writes what the screen shows into BridgeState.

A daemon, as athenad: it runs from the moment a code was scanned until the pairing is gone, and openpilot drives on without it.
"""
import contextlib
import hashlib
import mmap
import os
import re
import time
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path

from openpilot.astralpilot.bridge import look
from openpilot.astralpilot.bridge.client import Bridge, Full, NotPaired, Pairing, Unreachable, parse_code
from openpilot.astralpilot.bridge.requests import Requests
from openpilot.astralpilot.metering import Metering
from openpilot.astralpilot.version import VERSION
from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.system.loggerd.uploader import listdir_by_creation
from openpilot.system.loggerd.xattr_cache import getxattr, setxattr

SEGMENT = re.compile(r"([0-9a-f]{8}--[0-9a-f]{10})--\d+")
FILES = ("qlog.zst", "qcamera.ts", "rlog.zst")
VIDEOS = ("fcamera.hevc", "ecamera.hevc")  # the road cameras in full quality, about 40 MB a minute each: only the minutes somebody asks for
HANDED_OVER = "user.bridge"  # on a file: which bridge has it
SYNC = 60  # s
RETRY = (10, 30, 60)  # s
SETTLED = 60  # s: without openpilot running, a file nobody wrote to for this long is finished
REFRESH = 5  # s between two updates of what the screen shows
MODELS = {"mici": "comma 4", "tizi": "comma 3X", "tici": "comma 3"}


def hardware_id(serial: str) -> str:
  """Tells the bridge that it is the same device as before, not which one it is"""
  return hashlib.sha256(f"astralpilot bridge {serial}".encode()).hexdigest()[:32]


def by_drive(videos: Iterable[str]) -> dict[str, dict[str, str]]:
  """In few words, because it goes over the air: {"0000002a--1f3c5e7a9b": {"fcamera.hevc": "0-14,17"}}"""
  minutes: dict[str, dict[str, list[int]]] = {}
  for path in videos:
    folder, _, name = path.partition("/")
    drive, _, minute = folder.rpartition("--")
    minutes.setdefault(drive, {}).setdefault(name, []).append(int(minute))
  return {drive: {name: ranges(sorted(numbers)) for name, numbers in sorted(files.items())} for drive, files in sorted(minutes.items())}


def ranges(numbers: list[int]) -> str:
  """[0, 1, 2, 5] is "0-2,5\""""
  parts: list[list[int]] = []
  for n in numbers:
    if parts and parts[-1][1] == n - 1:
      parts[-1][1] = n
    else:
      parts.append([n, n])
  return ",".join(f"{a}" if a == b else f"{a}-{b}" for a, b in parts)


class Link:
  def __init__(self, params: Params, root: Path, clock: Callable[[], float] = time.monotonic):
    self.params, self.root, self.clock = params, root, clock
    self.bridge: Bridge | None = None
    self.requests: Requests | None = None
    self.told: dict[str, int] | None = None  # the files the bridge knows we have, None if it has to hear all of them
    self.told_videos: dict | None = None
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
    self.bridge, self.requests, self.told, self.told_videos, self.failures = None, None, None, None, 0

  # Drives

  def recorded(self, mark: bytes) -> tuple[dict[str, int], set[str]]:
    """Finished files that the bridge doesn't have, with their sizes, and all full videos that are here"""
    folders = [d for d in listdir_by_creation(str(self.root)) if SEGMENT.fullmatch(d)]
    newest = folders[-1].rpartition("--")[0] if folders else ""
    found, videos = {}, set()
    for folder in folders:
      with contextlib.suppress(OSError):  # the deleter may be faster
        stats = {entry.name: entry.stat() for entry in os.scandir(self.root / folder)}
        if any(name.endswith(".lock") for name in stats) and self.being_written(stats, folder.startswith(newest)):
          continue
        for name in FILES:
          if name in stats and stats[name].st_size > 0 and getxattr(str(self.root / folder / name), HANDED_OVER) != mark:
            found[f"{folder}/{name}"] = stats[name].st_size
        videos |= {f"{folder}/{name}" for name in VIDEOS if name in stats and stats[name].st_size > 0}
    return found, videos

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
      self.told = self.told_videos = None  # who knows whether it heard the last list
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
    files, videos = self.recorded(mark)
    minutes = by_drive(videos)
    have, want = bridge.sync(None if files == self.told else files.items(), self.metered(), None if minutes == self.told_videos else minutes)
    self.next_sync = self.clock() + SYNC
    self.told, self.told_videos = files, minutes
    for name in files.keys() & have:  # only what we asked about: a name is a path here
      self.handed_over(name, mark)
    self.connected(files)

    def keep_going(cellular: bool = False) -> bool:
      return self.clock() < self.next_sync and (cellular or not self.metered()) and self.params.get("BridgeLink") is not None

    sent, last_shown = 0, self.clock()
    for name, offset, cellular in want:
      if not keep_going(cellular):
        break
      if name not in files and name not in videos:
        continue
      try:
        with open(self.root / name, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
          if not bridge.send(name, data, offset, partial(keep_going, cellular)):
            continue
      except (OSError, ValueError):  # the deleter was faster
        continue
      if name in files:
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
  params = Params()
  look.finish(params)
  Link(params, Path(Paths.log_root())).run()
  look.finish(params)
