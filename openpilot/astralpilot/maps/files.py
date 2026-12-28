"""Keeps the map files of the squares around the car on the device: a few megabytes, about once a month.

They come from github.com/nathanakalish/astralpilot-maps. GitHub sees what squares are asked for, and so roughly in which region the car is. Nothing else is
told.

The list of all squares is a file in that repository. It names the release the squares are in, a new one for each version of the maps: so the list always fits
the files, however far the next version has come.
"""
import contextlib
import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from openpilot.astralpilot.maps.square import VERSION, Square, names_around
from openpilot.common.swaglog import cloudlog

INDEX = "https://raw.githubusercontent.com/nathanakalish/astralpilot-maps/main/index.json"
SQUARES = "https://github.com/nathanakalish/astralpilot-maps/releases/download/"
RELEASE = re.compile(r"maps-[0-9-]{10,20}")
DIR = Path("/data/maps")
REACH = 0.4  # deg of latitude, 44 km: the next square is there before the car is
LOOK = 24 * 60 * 60  # s between two looks for newer files
RETRY = (60, 5 * 60, 30 * 60)  # s after a failure
MOST = 12  # squares. The ones that weren't used for longest go
LARGEST = 64 << 20  # bytes
TIMEOUT = 20  # s


def fetch(url: str) -> bytes:
  with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
    data = r.read(LARGEST + 1)
  if len(data) > LARGEST:
    raise ValueError("too large")
  return data


class Files:
  def __init__(self, folder: Path = DIR, fetch: Callable[[str], bytes] = fetch, clock: Callable[[], float] = time.monotonic):
    self.folder, self.fetch, self.clock = folder, fetch, clock
    self.index: dict[str, dict] = {}
    self.refused: dict[str, tuple[str, float]] = {}  # damaged downloads: which version, and until when it isn't asked for again
    self.next_look = 0.0
    self.next_try = 0.0
    self.failures = 0
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
      self.index = self._read((folder / "index.json").read_bytes())

  @staticmethod
  def _read(data: bytes) -> dict[str, dict]:
    """The squares there are: where each one is, its size and sha256"""
    index = json.loads(data)
    if index["version"] != VERSION or not RELEASE.fullmatch(index["release"]):
      raise ValueError("made for another version")
    source = f"{SQUARES}{index['release']}/"
    return {str(name): {"from": f"{source}{name}.npz", "sha256": str(s["sha256"]), "size": int(s["size"])} for name, s in index["squares"].items()}

  def path(self, name: str) -> Path:
    return self.folder / f"{name}.npz"

  def _write(self, path: Path, data: bytes) -> None:
    """All of it or nothing, also when the power goes"""
    new = path.with_suffix(".new")
    try:
      with open(new, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
      os.replace(new, path)
    finally:
      new.unlink(missing_ok=True)

  def _mark(self, name: str) -> Path:
    """Next to each file: the sha256 it was downloaded with. Reading all of it again to know would be expensive"""
    return self.folder / f"{name}.sha256"

  def missing(self, lat: float, lon: float, metered: bool) -> list[str]:
    """What to download now, the most important one first. Newer versions of a file wait for a connection that isn't metered"""
    out = []
    for name in names_around(lat, lon, REACH):
      if name not in self.index:
        continue
      have = None
      if self.path(name).exists():
        with contextlib.suppress(OSError):
          have = self._mark(name).read_text().strip()
        if metered:
          continue
      new = self.index[name]["sha256"]
      refused, until = self.refused.get(name, ("", 0.0))
      if have != new and not (refused == new and self.clock() < until):
        out.append(name)
    return out

  def version(self, name: str) -> tuple[int, int] | None:
    """Changes with the file, None without one. The number alone may be that of a file that was just deleted"""
    try:
      stat = self.path(name).stat()
    except OSError:
      return None
    return stat.st_ino, stat.st_mtime_ns

  def load(self, name: str) -> Square | None:
    try:
      data = self.path(name).read_bytes()
      try:
        square = Square.load(data)
      except ValueError:
        # damaged since it came: away with it, so that it comes again
        if hashlib.sha256(data).hexdigest() != self._mark(name).read_text().strip():
          self.remove(name)
        raise
      os.utime(self.path(name), ns=(time.time_ns(), self.path(name).stat().st_mtime_ns))  # used now, still the same version
      return square
    except (OSError, ValueError) as e:
      cloudlog.error(f"maps: {name}: {type(e).__name__} {e}")
      return None

  def remove(self, name: str) -> None:
    self._mark(name).unlink(missing_ok=True)
    self.path(name).unlink(missing_ok=True)

  def step(self, lat: float, lon: float, metered: bool) -> bool:
    """Whether something came. Call it every now and then with a connection"""
    now = self.clock()
    if now < self.next_try:
      return False
    try:
      if now >= self.next_look:
        self.folder.mkdir(parents=True, exist_ok=True)
        data = self.fetch(INDEX)
        self.index = self._read(data)
        self._write(self.folder / "index.json", data)
        self.next_look = now + LOOK
      came = False
      for name in self.missing(lat, lon, metered):
        new = self.index[name]
        try:
          data = self.fetch(new["from"])
        except urllib.error.HTTPError:
          self.next_look = 0.0  # taken away: there must be another list
          raise
        if len(data) < new["size"]:
          raise OSError("cut off")
        if hashlib.sha256(data).hexdigest() != new["sha256"]:
          cloudlog.error(f"maps: {name} came damaged")
          self.refused[name] = (new["sha256"], self.clock() + LOOK)
          continue
        self._mark(name).unlink(missing_ok=True)  # without one it would only be fetched once more
        self._write(self.path(name), data)
        self._write(self._mark(name), self.index[name]["sha256"].encode())
        came = True
      self.failures = 0
      if came:
        self.make_room()
      return came
    except urllib.error.URLError as e:
      if isinstance(e, urllib.error.HTTPError):
        return self.failed(e)
      self.next_try = self.clock() + RETRY[0]  # there is no network. It may be back any minute
      return False
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as e:
      return self.failed(e)  # the connection broke, a login page in between, a full disk

  def failed(self, e: Exception) -> bool:
    cloudlog.warning(f"maps: {type(e).__name__} {e}")
    self.next_try = self.clock() + RETRY[min(self.failures, len(RETRY) - 1)]
    self.failures += 1
    return False

  def make_room(self) -> None:
    files = sorted(self.folder.glob("*.npz"), key=lambda p: p.stat().st_atime, reverse=True)
    for path in files[MOST:]:
      self.remove(path.stem)
