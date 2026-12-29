"""Keeps map files on the device: the squares around the car, a few megabytes, and those of the states and provinces somebody has chosen.

They come from github.com/nathanakalish/astralpilot-maps, which has new ones about once a month. GitHub sees what squares are asked for, and so roughly in which
region the car is. Nothing else is told.

The list of all squares is a file in that repository. It names the release the squares are in, a new one for each version of the maps: so the list always fits
the files, however far the next version has come. The first versions knew only the USA: its states are where they look for them, Canada has a part of its own.
"""
import contextlib
import dataclasses
import hashlib
import http.client
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Self

from openpilot.astralpilot.maps.square import VERSION, Square, names_around
from openpilot.common.swaglog import cloudlog

INDEX = "https://raw.githubusercontent.com/nathanakalish/astralpilot-maps/main/index.json"
SQUARES = "https://github.com/nathanakalish/astralpilot-maps/releases/download/"
RELEASE = re.compile(r"maps-[0-9-]{10,20}")
REGION = re.compile(r"[a-z-]{2,40}")
NAME = re.compile(r"[NS]\d\d[EW]\d{3}")  # of a square: it becomes a file
USA, CANADA = "usa", "canada"  # each stands for all of its regions
COUNTRIES = (USA, CANADA)
DIR = Path("/data/maps")
REACH = 0.4  # deg of latitude, 44 km: the next square is there before the car is
LOOK = 24 * 60 * 60  # s between two looks for newer files
RETRY = (60, 5 * 60, 30 * 60)  # s after a failure
MOST = 12  # squares that nobody has chosen. The ones that weren't used for longest go
LARGEST = 64 << 20  # bytes
SPARE = 2 << 30  # bytes of the disk that are left alone
TIMEOUT = 20  # s

Place = tuple[float, float] | None  # latitude and longitude


def fetch(url: str) -> bytes:
  with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
    data = r.read(LARGEST + 1)
  if len(data) > LARGEST:
    raise ValueError("too large")
  return data


@dataclasses.dataclass(frozen=True)
class File:
  url: str
  sha256: str
  size: int


@dataclasses.dataclass(frozen=True)
class Index:
  """What there is"""
  squares: dict[str, File] = dataclasses.field(default_factory=dict)
  countries: dict[str, dict[str, tuple[str, ...]]] = dataclasses.field(default_factory=dict)  # their regions, and the squares of each
  date: str = ""  # of the data

  @classmethod
  def read(cls, data: bytes) -> Self:
    """ValueError, KeyError, TypeError or AttributeError if it isn't one"""
    index = json.loads(data)
    if index["version"] != VERSION or not RELEASE.fullmatch(index["release"]):
      raise ValueError("made for another version")
    source = f"{SQUARES}{index['release']}/"
    parts = {USA: index, **({CANADA: index[CANADA]} if CANADA in index else {})}
    squares = {str(name): File(f"{source}{name}.npz", str(s["sha256"]), int(s["size"]))
               for part in parts.values() for name, s in part["squares"].items() if NAME.fullmatch(name)}
    countries = {country: {name: tuple(n for n in names if n in squares) for name, names in part["regions"].items()
                           if REGION.fullmatch(name) and name not in COUNTRIES} for country, part in parts.items()}
    return cls(squares, {country: regions for country, regions in countries.items() if regions}, str(index["date"])[:10])

  def squares_of(self, region: str) -> list[str] | None:
    """None: no such region on the list"""
    if region in self.countries:
      return sorted({n for names in self.countries[region].values() for n in names})
    return next((list(regions[region]) for regions in self.countries.values() if region in regions), None)

  def of(self, regions: Sequence[str]) -> list[str]:
    """Their squares, each once, in this order"""
    return list(dict.fromkeys(n for r in regions for n in self.squares_of(r) or ()))


class Files:
  def __init__(self, folder: Path = DIR, fetch: Callable[[str], bytes] = fetch, clock: Callable[[], float] = time.monotonic):
    self.folder, self.fetch, self.clock = folder, fetch, clock
    self.index = Index()
    self.refused: dict[str, tuple[str, float]] = {}  # damaged downloads: which version, and until when it isn't asked for again
    self.next_look = 0.0
    self.next_try = 0.0
    self.failures = 0
    self.chosen: list[str] | None = None  # squares, the last time somebody asked
    self.trouble = ""  # why nothing comes: "", "offline", "failed" or "full"
    with contextlib.suppress(OSError, ValueError, KeyError, AttributeError, TypeError):
      self.index = Index.read((folder / "index.json").read_bytes())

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

  def _needed(self, name: str, metered: bool, cellular: bool) -> bool:
    """cellular: it is worth a metered connection. Newer versions of a file never are"""
    if name not in self.index.squares:
      return False
    there = self.path(name).exists()
    if metered and (there or not cellular):
      return False
    new, have = self.index.squares[name].sha256, None
    if there:
      with contextlib.suppress(OSError):
        have = self._mark(name).read_text().strip()
    refused, until = self.refused.get(name, ("", 0.0))
    return have != new and not (refused == new and self.clock() < until)

  def next_file(self, place: Place, regions: Sequence[str], metered: bool, cellular: bool) -> str | None:
    """What to download now. cellular: also the chosen regions over a metered connection"""
    around = names_around(*place, REACH) if place is not None else []
    return next((n for n in around if self._needed(n, metered, True)), None) or \
           next((n for n in self.index.of(regions) if self._needed(n, metered, cellular)), None)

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

  def step(self, place: Place, regions: Sequence[str], metered: bool, cellular: bool = False) -> bool:
    """Downloads one file, if there is one to download. Whether it came: then there may be more"""
    now = self.clock()
    self.tidy(place, regions)
    if now < self.next_try:
      return False
    try:
      if now >= self.next_look:
        self.folder.mkdir(parents=True, exist_ok=True)
        data = self.fetch(INDEX)
        self.index = Index.read(data)
        self._write(self.folder / "index.json", data)
        self.next_look = now + LOOK
      name = self.next_file(place, regions, metered, cellular)
      if name is None:
        self.failures, self.trouble = 0, ""
        return False
      new = self.index.squares[name]
      if shutil.disk_usage(self.folder).free < SPARE + new.size:
        self.trouble = "full"
        return False
      try:
        data = self.fetch(new.url)
      except urllib.error.HTTPError:
        self.next_look = 0.0  # taken away: there must be another list
        raise
      if len(data) < new.size:
        raise OSError("cut off")
      if hashlib.sha256(data).hexdigest() != new.sha256:
        cloudlog.error(f"maps: {name} came damaged")
        self.refused[name] = (new.sha256, self.clock() + LOOK)
        return True
      self._mark(name).unlink(missing_ok=True)  # without one it would only be fetched once more
      self._write(self.path(name), data)
      self._write(self._mark(name), new.sha256.encode())
      self.failures, self.trouble = 0, ""
      return True
    except urllib.error.URLError as e:
      if isinstance(e, urllib.error.HTTPError):
        return self.failed(e)
      self.next_try, self.trouble = self.clock() + RETRY[0], "offline"  # there is no network. It may be back any minute
      return False
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as e:
      return self.failed(e)  # the connection broke, a login page in between, a full disk

  def failed(self, e: Exception) -> bool:
    cloudlog.warning(f"maps: {type(e).__name__} {e}")
    self.next_try, self.trouble = self.clock() + RETRY[min(self.failures, len(RETRY) - 1)], "failed"
    self.failures += 1
    return False

  def tidy(self, place: Place, regions: Sequence[str]) -> None:
    """Regions somebody took off the list go at once, but for what is around the car. Of the rest that nobody has chosen, the MOST last used ones stay"""
    if any(self.index.squares_of(r) is None for r in regions):
      return  # without a list of what belongs to them nothing goes
    chosen = self.index.of(regions)
    stay = {*chosen, *(names_around(*place, REACH) if place is not None else ())}
    if self.chosen is not None and self.chosen != chosen:
      for name in self.chosen:
        if name not in stay:
          self.remove(name)
      self.next_try = 0.0  # somebody is waiting
    self.chosen = chosen
    others = [p for p in self.folder.glob("*.npz") if p.stem not in stay]
    for path in sorted(others, key=lambda p: p.stat().st_atime, reverse=True)[MOST:]:
      self.remove(path.stem)

  def describe(self, regions: Sequence[str]) -> dict:
    """For whoever chooses: what there is to choose, bytes, and how much of what was chosen is here"""
    def size(names) -> int:
      return sum(self.index.squares[n].size for n in names)
    here = {p.stem for p in self.folder.glob("*.npz")}
    chosen = self.index.of(regions)
    countries = {c: {"size": size(self.index.of([c])), "sizes": {r: size(names) for r, names in sorted(regions.items())}}
                 for c, regions in self.index.countries.items()}
    return {"regions": list(regions), "date": self.index.date, "countries": countries, "size": size(chosen),
            "here": size(n for n in chosen if n in here), "trouble": self.trouble}
