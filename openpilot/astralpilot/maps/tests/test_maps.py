import hashlib
import http.client
import importlib.util
import io
import itertools
import json
import math
import os
import random
import tempfile
import threading
import time
import urllib.error
from email.message import Message
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

from openpilot.astralpilot.maps import daemon as daemon_py, files as files_py
from openpilot.astralpilot.maps.daemon import Daemon, wanted
from openpilot.astralpilot.maps.files import CANADA, INDEX, MOST, SQUARES, USA, Files, Index
from openpilot.astralpilot.maps.matcher import FORGET, GAP, Fix, Matcher
from openpilot.astralpilot.maps.square import DEGREE, KINDS, KMH, METERS, ONE_WAY, VERSION, Square, corner, name_of, names_around, speed_of
from openpilot.cereal import messaging
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.system.manager.process import DaemonProcess
from openpilot.system.manager.process_config import managed_processes

LAT, LON = 41.0, -101.0  # the middle of a square
NORTH, EAST = 0.0, 90.0
PRIMARY, MINOR, LINK, MOTORWAY = (KINDS.index(k) for k in ("primary", "minor", "link", "motorway"))


def place(north: float, east: float) -> tuple[float, float]:
  """m from the middle of the square"""
  return LAT + north / METERS, LON + east / (METERS * math.cos(math.radians(LAT)))


def make(*roads: tuple) -> Square:
  """Each: points in m north and east, limits along and against it, kind, and maybe a name"""
  points = [np.rint(np.array([place(*p) for p in road[0]]) * DEGREE).astype(np.int32) for road in roads]
  first = np.concatenate(([0], np.cumsum([len(p) for p in points])))
  south, west = corner(LAT, LON)
  names = ["", *sorted({r[3] for r in roads if len(r) > 3})]
  named = np.array([names.index(r[3]) if len(r) > 3 else 0 for r in roads])
  return Square(south, west, np.concatenate(points), first, np.array([r[1] for r in roads]), np.array([r[2] for r in roads], np.uint8), names, named)


class Drive:
  def __init__(self, square: Square):
    self.matcher, self.t = Matcher(), 0.0
    self.matcher.use(square)
    self.random = random.Random(1)

  def go(self, points: list[tuple[float, float]], speed: float = 15.0, off: float = 0.0, noise: float = 0.0, every: float = 0.4) -> list[int]:
    """Along these points, off m to the right of them. The limits on the way"""
    out = []
    for a, b in itertools.pairwise(points):
      d, length = np.subtract(b, a), math.dist(a, b)
      bearing = math.degrees(math.atan2(d[1], d[0]))
      for s in np.arange(0.0, length, speed * every):
        north, east = np.array(a) + d * s / length + np.array([-d[1], d[0]]) / length * off + [self.random.gauss(0, noise), self.random.gauss(0, noise)]
        self.t += every
        out.append(self.matcher.update(Fix(self.t, *place(north, east), bearing % 360, speed, 1.0)))
    return out


class TestSquare(OpenpilotTestCase):
  def test_names(self):
    assert (name_of(40, -102), name_of(-2, 8), name_of(0, 0)) == ("N40W102", "S02E008", "N00E000")
    assert corner(41.6, -100.3) == (40, -102) and corner(-0.1, 0.1) == (-2, 0) and corner(42.0, -100.0) == (42, -100)
    assert names_around(41.0, -101.0, 0.4) == ["N40W102"]
    assert set(names_around(41.9, -100.1, 0.4)) == {"N40W102", "N42W102", "N40W100", "N42W100"}

  def test_there_and_back(self):
    square = make(([(0, 0), (500, 0), (500, 700)], (35, 30), PRIMARY, "Señor Way"), ([(0, 0), (-300, 5)], (0, 0), MINOR | ONE_WAY))
    data = square.save()
    again = Square.load(data)
    for name in ("south", "west", "points", "first", "limits", "kinds", "names", "named", "segments", "road_of_segment"):
      assert np.array_equal(getattr(again, name), getattr(square, name)), name
    assert (again.name(0), again.name(1)) == ("Señor Way", "")
    with np.load(io.BytesIO(data)) as z:
      assert b"OpenStreetMap contributors" in z["license"].tobytes()
    assert again.segments.tolist() == [0, 1, 3] and again.road_of_segment.tolist() == [0, 0, 1]

  def test_kilometers_are_apart(self):
    miles = make(([(0, 0), (500, 0)], (35, 30), PRIMARY)).save()
    square = make(([(0, 0), (500, 0)], (35, 30), PRIMARY), ([(0, 9), (500, 9)], (KMH + 50, KMH + 110), PRIMARY), ([(0, 20), (500, 20)], (0, 0), MINOR))
    data = square.save()
    assert Square.load(data).limits.tolist() == [[35, 30], [KMH + 50, KMH + 110], [0, 0]]
    with np.load(io.BytesIO(data)) as z, np.load(io.BytesIO(miles)) as only_miles:
      assert z["limits"].tolist() == [[35, 30], [0, 0], [0, 0]], "a version that doesn't know them has no limit there, and not 50 mph"
      assert "limits_kmh" not in only_miles.files, "and nothing changes for the others"
    assert [speed_of(limit) for limit in (0, 35, KMH + 50)] == [(0, False), (35, False), (50, True)]

  def test_the_same_roads_make_the_same_file(self):
    roads = (([(0, 0), (500, 0)], (35, 30), PRIMARY, "Main Street"),)
    first = make(*roads).save()
    with mock.patch("time.time", lambda: 2e9), mock.patch("time.localtime", lambda *a: time.gmtime(2_000_000_000)):
      assert make(*roads).save() == first, "or every device would download everything again each month"

  def test_anything_else_is_refused(self):
    good = make(([(0, 0), (500, 0)], (35, 30), PRIMARY)).save()
    for bad in (b"", b"<html>please sign in</html>", good[:100], good[:-40]):
      with self.assertRaises(ValueError):
        Square.load(bad)
    with mock.patch("openpilot.astralpilot.maps.square.VERSION", VERSION + 1), self.assertRaises(ValueError):
      Square.load(good)

  def test_near(self):
    square = make(([(0, 0), (0, 5000)], (35, 35), PRIMARY), ([(900, 0), (900, 100)], (25, 25), MINOR))
    assert square.near(*place(50, 2500), 100).tolist() == [0], "between its points, too"
    assert square.near(*place(450, 50), 100).tolist() == []
    assert square.near(*place(450, 50), 460).tolist() == [0, 1]


class TestMatcher(OpenpilotTestCase):
  def test_a_road_with_a_limit(self):
    drive = Drive(make(([(0, 0), (2000, 0)], (35, 45), PRIMARY)))
    assert drive.go([(0, 0), (1000, 0)], off=3)[3:] == [35] * (len(drive.go([(0, 0), (1000, 0)], off=3)) - 3)
    drive = Drive(make(([(0, 0), (2000, 0)], (35, 45), PRIMARY)))
    assert set(drive.go([(1000, 0), (0, 0)], off=3)[3:]) == {45}, "the other way"

  def test_names(self):
    square = make(([(0, 0), (1000, 0)], (35, 35), PRIMARY, "Main Street"), ([(1000, 0), (2000, 0)], (45, 45), PRIMARY, "Main Street"),
                  ([(500, -900), (500, 900)], (25, 25), MINOR, "1st Avenue"), ([(2000, 0), (2000, 900)], (25, 25), MINOR, "2nd Avenue"),
                  ([(2000, 900), (2900, 900)], (25, 25), MINOR))
    drive, seen = Drive(square), []
    for a, b in itertools.pairwise([(0, 0), (2000, 0), (2000, 900), (2900, 900)]):
      for p in np.linspace(0, 1, 40):
        drive.go([tuple(np.add(a, np.subtract(b, a) * p)), tuple(np.add(a, np.subtract(b, a) * (p + 0.001)))], speed=8.0, off=2)
        if not seen or seen[-1] != drive.matcher.name:
          seen.append(drive.matcher.name)
    assert seen == ["Main Street", "2nd Avenue", ""], "not the ones it crosses, and none for a road without a name"
    drive.matcher.use(None)
    assert drive.matcher.name == ""

  def test_over_the_border(self):
    square = make(([(0, 0), (1000, 0)], (50, 50), PRIMARY), ([(1000, 0), (2000, 0)], (KMH + 50, KMH + 50), PRIMARY))
    limits = Drive(square).go([(0, 0), (2000, 0)], off=3)[3:]
    assert limits[0] == 50 and limits[-1] == KMH + 50 and np.count_nonzero(np.diff(limits)) == 1, "the same number, but not the same limit"

  def test_no_road_and_no_limit(self):
    assert not any(Drive(make(([(0, 500), (2000, 500)], (35, 35), PRIMARY))).go([(0, 0), (1000, 0)]))
    assert not any(Drive(make(([(0, 0), (2000, 0)], (0, 0), MINOR))).go([(0, 0), (1000, 0)]))
    drive = Drive(make(([(0, 500), (2000, 500)], (35, 35), PRIMARY)))
    drive.go([(0, 0), (1000, 0)])
    assert drive.matcher.off_the_map

  def test_roads_that_cross(self):
    square = make(([(0, 0), (1000, 0), (2000, 0)], (35, 35), PRIMARY), ([(1000, -900), (1000, 0), (1000, 900)], (25, 25), MINOR),
                  ([(1500, -900), (1500, 900)], (60, 60), MOTORWAY))  # a bridge: no common point
    assert set(Drive(square).go([(0, 0), (2000, 0)], off=3, noise=2)[3:]) == {35}

  def test_a_turn(self):
    square = make(([(0, 0), (1000, 0), (2000, 0)], (35, 35), PRIMARY), ([(1000, 0), (1000, 900)], (25, 25), MINOR))
    limits = Drive(square).go([(0, 0), (1000, 0), (1000, 500)], speed=6.0, off=3)
    turned = round(1000 / 6.0 / 0.4)
    assert set(limits[3:turned]) == {35} and set(limits[turned + 6:]) == {25}, "within two and a half seconds"
    assert 0 not in limits[3:], "and nothing in between"

  def test_a_road_beside_the_freeway(self):
    square = make(([(0, 0), (4000, 0)], (60, 0), MOTORWAY | ONE_WAY), ([(0, 24), (4000, 24)], (35, 35), MINOR))
    assert set(Drive(square).go([(0, 0), (4000, 0)], speed=28, off=4, noise=2)[3:]) == {60}
    assert set(Drive(square).go([(0, 24), (4000, 24)], speed=15, off=-2, noise=2)[3:]) == {35}

  def test_an_exit(self):
    square = make(([(0, 0), (1000, 0), (3000, 0)], (60, 0), MOTORWAY | ONE_WAY), ([(1000, 0), (1200, 12), (1500, 60), (1700, 160)], (0, 0), LINK | ONE_WAY))
    drive = Drive(square)
    assert set(drive.go([(0, 0), (1000, 0)], speed=25, off=2)[3:]) == {60}
    limits = drive.go([(1000, 0), (1200, 12), (1500, 60), (1700, 160)], speed=20, off=1)
    assert limits[0] == 60 and limits[-1] == 0 and np.count_nonzero(np.diff(limits)) == 1
    drive = Drive(square)
    assert set(drive.go([(0, 0), (3000, 0)], speed=25, off=2, noise=1.5)[3:]) == {60}, "driving past it"

  def test_on_a_freeway(self):
    for kind, freeway in (("motorway", True), ("trunk", True), ("primary", False), ("minor", False), ("link", False)):
      drive = Drive(make(([(0, 0), (2000, 0)], (50, 50), KINDS.index(kind)), ([(2000, 0), (4000, 0)], (0, 0), MINOR)))
      assert not drive.matcher.on_freeway
      drive.go([(0, 0), (1000, 0)])
      assert drive.matcher.on_freeway == freeway, kind
      drive.go([(1000, 0), (3000, 0)])
      assert not drive.matcher.on_freeway, "no limit, no road it is from"

  def test_against_a_one_way_road_is_another_road(self):
    square = make(([(0, 0), (2000, 0)], (60, 0), MOTORWAY | ONE_WAY), ([(2000, -14), (0, -14)], (55, 0), MOTORWAY | ONE_WAY))
    assert set(Drive(square).go([(2000, -7), (0, -7)], speed=28)[3:]) == {55}

  def test_a_piece_without_a_limit(self):
    def road(gap: float, kind: int = PRIMARY) -> list[int]:
      square = make(([(0, 0), (1000, 0)], (50, 50), PRIMARY), ([(1000, 0), (1000 + gap, 0)], (0, 0), kind), ([(1000 + gap, 0), (3000, 0)], (50, 50), PRIMARY))
      return Drive(square).go([(0, 0), (3000, 0)], speed=20, off=3)[3:]
    assert set(road(GAP * 0.6)) == {50}, "forgotten on the map"
    assert road(600).count(0) > 40
    assert 0 in road(GAP * 0.6, kind=LINK)

  def test_a_street_without_a_limit_after_a_turn(self):
    square = make(([(0, 0), (1000, 0)], (25, 25), MINOR), ([(500, 0), (500, 900)], (0, 0), MINOR))
    limits = Drive(square).go([(0, 0), (500, 0), (500, 300)], speed=6.0, off=2)
    assert limits[round(500 / 6.0 / 0.4) - 3] == 25 and set(limits[round(500 / 6.0 / 0.4) + 8:]) == {0}, "not the last street's"

  def test_standing(self):
    drive = Drive(make(([(0, 0), (2000, 0)], (35, 35), PRIMARY), ([(280, 0), (280, 900)], (25, 25), MINOR)))
    drive.go([(0, 0), (300, 0)], off=3)
    for bearing in range(0, 360, 10):  # GPS has no direction then
      drive.t += 0.4
      assert drive.matcher.update(Fix(drive.t, *place(300, 3), float(bearing), 0.1, 1.0)) == 35
    for north in range(300, 270, -1):  # and it drifts: here to a street that crosses
      drive.t += 0.4
      assert drive.matcher.update(Fix(drive.t, *place(north, 18), 90.0, 0.1, 1.0)) == 35

  def test_without_gps_for_a_while(self):
    drive = Drive(make(([(0, 0), (2000, 0)], (35, 35), PRIMARY), ([(0, 400), (2000, 400)], (25, 25), MINOR)))
    drive.go([(0, 0), (500, 0)])
    drive.t += FORGET + 1
    assert set(drive.go([(500, 400), (900, 400)])[3:]) == {25}, "wherever it is then"

  def test_out_of_a_tunnel_onto_the_road_beside(self):
    drive = Drive(make(([(0, 0), (4000, 0)], (60, 60), PRIMARY), ([(2000, 20), (4000, 20)], (30, 30), MINOR)))
    drive.go([(0, 0), (1500, 0)])
    drive.t += FORGET + 1
    assert set(drive.go([(2500, 19), (3000, 19)])) == {30}, "what was before the gap counts no more"

  def test_a_street_under_the_freeway(self):
    square = make(([(0, 0), (6000, 0)], (60, 60), MOTORWAY), ([(1000, 9), (6000, 9)], (25, 25), PRIMARY))
    for off, length in ((4, 4000), (9, 2000)):  # in the outer lane it is right above the street
      assert set(Drive(square).go([(0, 0), (length, 0)], speed=25, off=off, noise=1)[3:]) == {60}, "no way down there"

  def test_between_two_roads(self):
    square = make(([(0, 0), (2000, 0)], (45, 45), PRIMARY), ([(0, 14), (2000, 14)], (25, 25), MINOR))
    drive = Drive(square)
    assert set(drive.go([(0, 8), (200, 8)])) == {0}, "it could be either"

  def test_the_name_where_a_road_forks(self):
    square = make(([(0, 0), (1000, 0), (2000, -10)], (35, 35), PRIMARY, "Main Street"), ([(1000, 0), (2000, 10)], (35, 35), PRIMARY, "Side Street"))
    drive = Drive(square)
    drive.go([(0, 0), (900, 0)])
    for north in range(900, 1300, 20):
      drive.go([(north, 0), (north + 20, 0)])
      assert drive.matcher.name == "Main Street", "as long as it could be either"
    drive = Drive(square)
    drive.go([(1100, 0), (1300, 0)])
    assert drive.matcher.name == "", "and none if it could be from the start"

  def test_outside_of_the_map(self):
    matcher = Matcher()
    assert matcher.update(Fix(0.0, LAT, LON, 0.0, 10.0, 1.0)) == 0
    matcher.use(make(([(0, 0), (2000, 0)], (35, 35), PRIMARY)))
    assert matcher.update(Fix(0.0, LAT + 3, LON, 0.0, 10.0, 1.0)) == 0

  def test_another_file(self):
    drive = Drive(make(([(0, 0), (2000, 0)], (35, 35), PRIMARY)))
    drive.go([(0, 0), (500, 0)])
    drive.matcher.use(make(([(500, 900), (900, 900)], (25, 25), MINOR), ([(0, 0), (2000, 0)], (40, 40), PRIMARY)))
    assert drive.go([(500, 0), (600, 0)])[-1] == 40


class Server:
  """GitHub's releases"""

  def __init__(self, names: tuple[str, ...]):
    self.asked: list[str] = []
    self.fail: Exception | None = None
    self.files: dict[str, bytes] = {}
    self.publish(names, "maps-2027-01-03-0917")

  def publish(self, names: tuple[str, ...], release: str, canada: tuple[str, ...] = (), shared: tuple[str, ...] = ()) -> None:
    """canada: the ones among them with its roads. shared: and those of the USA"""
    self.release = release
    self.files |= {f"{SQUARES}{release}/{n}.npz": f"{n} {release}".encode() for n in names}
    squares = {n: {"size": len(d := self.files[f"{SQUARES}{release}/{n}.npz"]), "sha256": hashlib.sha256(d).hexdigest()} for n in names}
    regions = {"south": [n for n in names if n[1:3] < "40"], "north": [n for n in names if n[1:3] >= "40"], "empty": []}
    self.index: dict = {"version": VERSION, "release": release, "date": "2027-01-02", "regions": regions, "squares": squares}
    if canada:
      in_canada = {n: squares.pop(n) for n in canada if n not in shared}
      self.index[CANADA] = {"regions": {"east": list(canada)}, "squares": in_canada}
      self.index["regions"] = {r: [n for n in names if n in squares] for r, names in regions.items()}
    self.files[INDEX] = json.dumps(self.index).encode()

  def __call__(self, name: str) -> bytes:
    self.asked.append(name)
    if self.fail:
      raise self.fail
    if name not in self.files:
      raise urllib.error.HTTPError(name, 404, "Not Found", Message(), None)
    return self.files[name]


def enough_space():
  """Wherever the tests run"""
  return mock.patch.object(files_py.shutil, "disk_usage", lambda p: NS(free=1 << 40))


class TestFiles(OpenpilotTestCase):
  FIRST, SECOND = "maps-2027-01-03-0917", "maps-2027-02-03-0917"

  def setUp(self):
    self.enterContext(enough_space())
    folder = tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.folder, self.now = Path(folder.name) / "maps", 1000.0
    self.server = Server(("N40W102", "N42W102", "N30W090"))
    self.files = self.open()

  def open(self) -> Files:
    return Files(self.folder, self.server, lambda: self.now)

  def load(self, lat: float, lon: float, metered: bool, regions: tuple[str, ...] = (), cellular: bool = False) -> bool:
    """Until nothing more comes. Whether anything did"""
    came = False
    while self.files.step((lat, lon), regions, metered, cellular):
      came = True
    return came

  def wait(self, t: float) -> None:
    self.now += t + 1

  def test_what_is_around_and_nothing_else(self):
    assert self.load(41.9, -101.0, metered=True)
    assert self.server.asked == [INDEX, f"{SQUARES}{self.FIRST}/N40W102.npz", f"{SQUARES}{self.FIRST}/N42W102.npz"]
    assert self.files.path("N40W102").read_bytes() == f"N40W102 {self.FIRST}".encode() and not list(self.folder.glob("*.new"))
    assert not self.load(41.9, -101.0, metered=False) and len(self.server.asked) == 3
    assert not self.load(10.0, 10.0, metered=False) and len(self.server.asked) == 3, "no map of that: nobody is asked"
    self.files = self.open()
    assert self.files.index.squares and not self.load(41.9, -101.0, metered=False) and self.server.asked[3:] == [INDEX]

  def test_newer_ones_wait_for_wifi(self):
    self.load(41.0, -101.0, metered=True)
    self.server.publish(("N40W102",), self.SECOND)
    assert not self.load(41.0, -101.0, metered=False), "it looks once a day"
    self.wait(files_py.LOOK)
    assert not self.load(41.0, -101.0, metered=True)
    assert self.load(41.0, -101.0, metered=False) and self.files.path("N40W102").read_bytes() == f"N40W102 {self.SECOND}".encode()

  def test_trouble(self):
    for i, error in enumerate((TimeoutError(), ValueError(), http.client.IncompleteRead(b""), urllib.error.HTTPError("", 503, "", Message(), None))):
      self.server.fail = error
      asked = len(self.server.asked)
      assert not self.load(41.0, -101.0, metered=False) and len(self.server.asked) == asked + 1
      self.wait(files_py.RETRY[max(min(i, len(files_py.RETRY) - 1) - 1, 0)] - 2 if i else 0)
      assert not self.load(41.0, -101.0, metered=False) and len(self.server.asked) == asked + 1, "longer each time"
      self.wait(files_py.RETRY[-1])
    self.server.fail = None
    assert self.load(41.0, -101.0, metered=False)

  def test_without_network_it_tries_again_every_minute(self):
    self.server.fail = urllib.error.URLError("no address")
    for _ in range(300):
      assert not self.load(41.0, -101.0, metered=True)
      self.wait(60)
    self.server.fail = None
    assert self.load(41.0, -101.0, metered=True), "there at once, however long that was"

  def test_nothing_there_yet(self):
    self.server.files = {}
    assert not self.load(41.0, -101.0, metered=False)
    for page in (b"<html>please sign in</html>", b"[]", b"{}", b'{"version": 99, "squares": {}}', b'{"version": 1, "release": "maps-2027-01-03", "squares": 5}',
                 b'{"version": 1, "release": "../../../elsewhere/x", "squares": {}, "regions": {}, "date": ""}',
                 b'{"version": 1, "release": 7, "squares": {}}',
                 b'{"version": 1, "release": "maps-2027-01-03", "squares": {}, "regions": [], "date": ""}'):
      self.server.files[INDEX] = page
      self.wait(files_py.RETRY[-1])
      asked = len(self.server.asked)
      assert not self.load(41.0, -101.0, metered=False) and self.files.index == Index() and len(self.server.asked) == asked + 1

  def test_a_damaged_file_does_not_cost_more_than_once_a_day(self):
    good = self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"]
    self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"] = b"x" * len(good)
    for _ in range(24 * 60 - 5):
      self.load(41.9, -101.0, metered=True)
      self.wait(59)
    assert self.server.asked.count(f"{SQUARES}{self.FIRST}/N40W102.npz") == 1 and not self.files.path("N40W102").exists()
    assert self.files.path("N42W102").exists(), "and doesn't hold up the next one"
    self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"] = good
    self.wait(files_py.LOOK)
    assert self.load(41.9, -101.0, metered=True)

  def test_cut_off(self):
    good = self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"]
    self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"] = good[:5]
    assert not self.load(41.0, -101.0, metered=True) and not self.files.path("N40W102").exists()
    self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"] = good
    self.wait(files_py.RETRY[0])
    assert self.load(41.0, -101.0, metered=True), "soon again: that was the connection"

  def test_the_release_is_gone(self):
    self.load(41.0, -101.0, metered=True)
    self.server.files.clear()
    self.server.publish(("N40W102", "N30W090"), self.SECOND)
    assert not self.load(31.0, -89.0, metered=True)
    self.wait(files_py.RETRY[0])
    assert self.load(31.0, -89.0, metered=True) and self.server.asked[-2:] == [INDEX, f"{SQUARES}{self.SECOND}/N30W090.npz"]

  def test_the_power_goes_between_the_file_and_its_mark(self):
    self.load(41.0, -101.0, metered=False)
    (self.folder / "N40W102.sha256").unlink()
    assert self.load(41.0, -101.0, metered=False), "again, to be sure"

  def test_damaged_on_the_disk(self):
    data = make(([(0, 0), (500, 0), (900, 300)], (35, 30), PRIMARY)).save()
    self.server.files[f"{SQUARES}{self.FIRST}/N40W102.npz"] = data
    index = json.loads(self.server.files[INDEX])
    index["squares"]["N40W102"] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    self.server.files[INDEX] = json.dumps(index).encode()
    self.load(41.0, -101.0, metered=True)
    assert self.files.load("N40W102") is not None and self.files.load("N42W102") is None
    r, broken = random.Random(3), 0
    for _ in range(60):
      worse = bytearray(data)
      worse[r.randrange(len(data))] ^= 1 << r.randrange(8)
      self.files.path("N40W102").write_bytes(worse)
      if self.files.load("N40W102") is None:
        broken += 1
        assert not self.files.path("N40W102").exists() and self.files.next_file((41.0, -101.0), (), True, False) == "N40W102", "it comes again"
        assert self.load(41.0, -101.0, metered=True)
    assert broken > 10

  def test_makes_room(self):
    names = tuple(name_of(30, west) for west in range(-120, -120 + 2 * (MOST + 3), 2))
    self.server.publish(names, self.SECOND)
    for i, name in enumerate(names):
      self.load(31.0, -119.0 + 2 * i, metered=False)
      os.utime(self.files.path(name), (i, 1000 - i))  # used, and made
    assert sorted(p.stem for p in self.folder.glob("*.npz")) == sorted(names[-MOST - 1:]), "and the one the car is in"
    assert len(list(self.folder.glob("*.sha256"))) == MOST + 1

  def test_what_is_in_use_stays(self):
    self.load(41.0, -101.0, metered=False)
    path = self.files.path("N40W102")
    path.write_bytes(make(([(0, 0), (500, 0)], (35, 30), PRIMARY)).save())
    os.utime(path, (1, 1))
    before = self.files.version("N40W102")
    with mock.patch.object(files_py.os, "utime", wraps=os.utime) as utime:  # reading alone doesn't count on every disk
      assert self.files.load("N40W102") is not None and utime.called
    assert path.stat().st_atime > 1000 and self.files.version("N40W102") == before is not None

  def test_only_names_of_squares_reach_the_disk(self):
    index = json.loads(self.server.files[INDEX])
    index["squares"]["../outside"] = index["squares"]["N40W102"]
    self.server.files[INDEX] = json.dumps(index).encode()
    self.load(41.0, -101.0, metered=False)
    assert "../outside" not in self.files.index.squares and "../outside" not in self.files.index.of([USA])
    assert {p.name for p in self.folder.iterdir()} == {"index.json", "N40W102.npz", "N40W102.sha256"}

  def test_fetch(self):
    with mock.patch.object(files_py.urllib.request, "urlopen") as urlopen:
      urlopen.return_value.__enter__.return_value.read.side_effect = lambda n: b"x" * min(n, 10)
      assert files_py.fetch(INDEX) == b"x" * 10
      assert urlopen.call_args.args == (INDEX,)
      urlopen.return_value.__enter__.return_value.read.side_effect = lambda n: b"x" * n
      with mock.patch.object(files_py, "LARGEST", 100), self.assertRaises(ValueError):
        files_py.fetch(INDEX)

  def test_regions(self):
    self.server.publish(("N40W102", "N42W102", "N30W090", "N32W090"), self.SECOND)
    assert self.load(41.0, -101.0, metered=False, regions=("south",))
    assert self.server.asked[1:] == [f"{SQUARES}{self.SECOND}/{n}.npz" for n in ("N40W102", "N30W090", "N32W090")], "around the car first"
    d = self.files.describe(["south"])
    usa = d["countries"][USA]
    assert d["here"] == d["size"] == usa["sizes"]["south"] > 0 and usa["size"] == sum(usa["sizes"].values()) and d["date"] == "2027-01-02"
    assert d["trouble"] == "" and list(d["countries"]) == [USA]
    assert d["regions"] == ["south"], "whoever reads it can tell whether that is still what was chosen"
    assert self.load(41.0, -101.0, metered=False, regions=("south", USA)), "all of it, and nothing twice"
    assert len(self.server.asked) == 5
    assert not self.load(41.0, -101.0, metered=False, regions=("empty",))
    assert sorted(p.stem for p in self.folder.glob("*.npz")) == ["N40W102"], "taken off the list: gone, but for what is around the car"

  def test_two_countries(self):
    self.server.publish(("N30W090", "N40W102", "N42W102", "N44W102"), self.SECOND, canada=("N42W102", "N44W102"), shared=("N42W102",))
    assert self.load(31.0, -89.0, metered=False, regions=(CANADA,)) and self.files.index.of([USA]) == ["N30W090", "N40W102", "N42W102"]
    assert sorted(p.stem for p in self.folder.glob("*.npz")) == ["N30W090", "N42W102", "N44W102"], "around the car, and all of Canada"
    d = self.files.describe([CANADA])
    assert list(d["countries"]) == [USA, CANADA] and d["here"] == d["size"] == d["countries"][CANADA]["size"] == d["countries"][CANADA]["sizes"]["east"]
    assert self.load(31.0, -89.0, metered=False, regions=(CANADA, USA)) and self.server.asked[-1].endswith("/N40W102.npz"), "what both have comes once"
    assert len(self.server.asked) == 5 and self.files.describe([CANADA, USA])["size"] == sum(f.size for f in self.files.index.squares.values())
    self.load(31.0, -89.0, metered=False, regions=(USA,))
    assert sorted(p.stem for p in self.folder.glob("*.npz")) == ["N30W090", "N40W102", "N42W102"], "what both have stays for the other one"

  def test_a_list_from_before_canada(self):
    self.load(41.0, -101.0, metered=False, regions=("south",))
    self.files.tidy((41.0, -101.0), ("south", CANADA))
    self.files.tidy((41.0, -101.0), (CANADA,))
    assert self.files.path("N30W090").exists(), "it doesn't say what belongs to it: nothing goes"

  def test_nothing_goes_without_a_list(self):
    self.load(41.0, -101.0, metered=False, regions=("south", "north"))
    there = sorted(p.stem for p in self.folder.glob("*.npz"))
    index = self.files.index
    self.files.index = Index(index.squares, {USA: {"south": index.countries[USA]["south"]}}, index.date)
    self.files.tidy((41.0, -101.0), ("south", "north"))
    self.files.index = Index()
    self.files.tidy((41.0, -101.0), (USA,))
    assert sorted(p.stem for p in self.folder.glob("*.npz")) == there

  def test_what_is_around_the_car_never_goes(self):
    names = tuple(name_of(30, west) for west in range(-120, -120 + 2 * (MOST + 3), 2))
    self.server.publish((*names, "N40W102"), self.SECOND)
    self.load(41.0, -101.0, metered=False, regions=("south",))
    for name in names:  # used at a time that has yet to come: the clock was wrong
      os.utime(self.files.path(name), (4e9, 4e9))
    assert self.load(41.0, -101.0, metered=False) is False and self.files.path("N40W102").exists()

  def test_regions_over_cellular_only_if_somebody_says_so(self):
    assert self.load(41.0, -101.0, metered=True, regions=("south",)) and not self.files.path("N30W090").exists()
    assert self.files.describe(["south"])["here"] == 0
    assert self.load(41.0, -101.0, metered=True, regions=("south",), cellular=True) and self.files.path("N30W090").exists()
    self.server.publish(("N40W102", "N30W090"), self.SECOND)
    self.wait(files_py.LOOK)
    assert not self.load(41.0, -101.0, metered=True, regions=("south",), cellular=True), "newer versions wait"
    assert self.load(41.0, -101.0, metered=False, regions=("south",))

  def test_regions_without_a_position(self):
    while self.files.step(None, ("north",), metered=False):
      pass
    assert sorted(p.stem for p in self.folder.glob("*.npz")) == ["N40W102", "N42W102"]

  def test_chosen_ones_do_not_count_for_the_most_it_keeps(self):
    names = tuple(name_of(30, west) for west in range(-120, -120 + 2 * (MOST + 3), 2))
    self.server.publish(names, self.SECOND)
    assert self.load(41.0, -101.0, metered=False, regions=("south",)) and len(list(self.folder.glob("*.npz"))) == MOST + 3

  def test_a_choice_is_followed_at_once(self):
    self.server.fail = TimeoutError()
    self.load(41.0, -101.0, metered=False)
    self.server.fail = None
    asked = len(self.server.asked)
    assert not self.load(41.0, -101.0, metered=False) and len(self.server.asked) == asked, "it waits after a failure"
    self.files.index = Index.read(self.server.files[INDEX])
    assert self.load(41.0, -101.0, metered=False, regions=("south",)), "but not when somebody has just asked for something"

  def test_a_full_disk(self):
    with mock.patch.object(files_py.shutil, "disk_usage", lambda p: NS(free=files_py.SPARE)):
      assert not self.load(41.0, -101.0, metered=False) and self.files.trouble == "full"
      assert self.server.asked == [INDEX]
    assert self.load(41.0, -101.0, metered=False) and self.files.trouble == ""

  def test_trouble_has_a_name(self):
    self.server.fail = urllib.error.URLError("no address")
    self.load(41.0, -101.0, metered=False)
    assert self.files.describe([])["trouble"] == "offline"
    self.wait(files_py.RETRY[-1])
    self.server.fail = TimeoutError()
    self.load(41.0, -101.0, metered=False)
    assert self.files.describe([])["trouble"] == "failed"


class TestDaemon(OpenpilotTestCase):
  def setUp(self):
    self.enterContext(enough_space())
    folder = tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.folder, self.params, self.now = Path(folder.name), Params(), 100.0
    self.gps = messaging.PubMaster(["gpsLocationExternal"])
    self.daemon = Daemon(self.params, self.folder, clock=lambda: self.now)
    self.out = messaging.SubMaster(["astralpilotMap"])

  def put_map(self, limit: int) -> None:
    south, west = corner(LAT, LON)
    path = self.folder / f"{name_of(south, west)}.npz"
    path.write_bytes(make(([(0, 0), (5000, 0)], (limit, limit), PRIMARY, "Main Street")).save())

  def drive(self, north: float, east: float = 2.0, fix: bool = True, speed: float = 15.0, accuracy: float = 1.0):
    msg = messaging.new_message("gpsLocationExternal", valid=True)
    g = msg.gpsLocationExternal
    g.latitude, g.longitude = place(north, east)
    g.hasFix, g.bearingDeg, g.speed, g.horizontalAccuracy = fix, 0.0, speed, accuracy
    msg.logMonoTime = int(self.now * 1e9)
    self.now += 0.4
    self.gps.send("gpsLocationExternal", msg)
    self.daemon.sm.recv_time["gpsLocationExternal"] = self.now
    with mock.patch.object(messaging.time, "monotonic", lambda: self.now):
      self.daemon.step()
    self.out.update(200)
    return self.out["astralpilotMap"]

  def test_from_gps_to_the_message(self):
    assert str(self.drive(0).state) == "noMap"
    self.put_map(35)
    for i in range(1, 40):
      m = self.drive(6.0 * i)
    assert str(m.state) == "road" and abs(m.speedLimit - 35 * CV.MPH_TO_MS) < 1e-3, "it looks for the file again after a while"
    self.put_map(45)  # a newer file, with the number of the last one, as it happens on some disks
    for i in range(40, 80):
      m = self.drive(6.0 * i)
    assert abs(m.speedLimit - 45 * CV.MPH_TO_MS) < 1e-3 and m.roadName == "Main Street" and not m.speedLimitIsKmh
    self.put_map(KMH + 50)
    for i in range(80, 120):
      m = self.drive(6.0 * i)
    assert abs(m.speedLimit - 50 * CV.KPH_TO_MS) < 1e-3 and m.speedLimitIsKmh
    m = self.drive(500, fix=False)
    assert str(m.state) == "noPosition" and m.speedLimit == 0.0

  def test_the_first_position_of_a_drive_is_far_off(self):
    self.put_map(35)
    assert str(self.drive(300, 20, speed=0.0, accuracy=50.0).state) == "noPosition"
    for _ in range(10):
      m = self.drive(300, 59, speed=0.0)
      assert m.speedLimit == 0.0 and str(m.state) == "noRoad", "it stands beside the road, 59 m from it"

  def test_the_better_gps_goes_first(self):
    self.put_map(35)
    worse = messaging.PubMaster(["gpsLocation"])
    daemon, self.now = self.daemon, self.now + 1.0

    def step(better: bool):
      for service, east in (("gpsLocation", 900.0), ("gpsLocationExternal", 2.0))[:1 + better]:
        msg = messaging.new_message(service, valid=True)
        g = getattr(msg, service)
        (g.latitude, g.longitude), g.hasFix, g.speed, msg.logMonoTime = place(500, east), True, 15.0, int(self.now * 1e9)
        (self.gps if service != "gpsLocation" else worse).send(service, msg)
      self.now += 0.4
      with mock.patch.object(messaging.time, "monotonic", lambda: self.now):
        daemon.sm.update(200)
        with mock.patch.object(daemon.sm, "update"):
          daemon.step()
      self.out.update(200)
      return self.out["astralpilotMap"]
    step(better=True)  # the first message of a new publisher is lost
    assert step(better=True).speedLimit > 0.0
    self.now += 10.0
    assert step(better=False).speedLimit == 0.0 and str(self.out["astralpilotMap"].state) == "noRoad", "the other one when that is gone"

  def test_downloads(self):
    calls, done = [], threading.Event()
    def step(place, regions, metered, cellular):
      calls.append((place, regions, metered, cellular))
      if len(calls) == 3:
        done.set()
      return len(calls) == 1
    files = NS(step=step, describe=lambda regions: {"here": 0, "size": 1}, tidy=lambda *a: None)
    daemon = Daemon(self.params, files=files)  # ty: ignore[invalid-argument-type]
    self.params.put("MapRegions", ["washington", 5, "../x", "usa"], block=True)
    self.params.put_bool("MapsOverCellular", True, block=True)
    for metered in (True, False):
      with mock.patch.object(daemon_py, "Metering", lambda clock, m=metered: lambda: m), mock.patch.object(daemon_py, "CHECK", 0.01), \
           mock.patch.object(daemon_py, "SOON", 0.01):
        daemon.place, done = place(0, 0), threading.Event()
        calls.clear()
        thread = threading.Thread(target=daemon.download, args=(done,))
        thread.start()
        thread.join(5.0)
        assert calls[:3] == [(place(0, 0), ["washington", "usa"], metered, True)] * 3 and not thread.is_alive()
        assert self.params.get("MapState")["metered"] == metered

  def test_it_notices_a_choice_soon(self):
    calls, done = [], threading.Event()
    files = NS(step=lambda *a: calls.append(a) or False, describe=lambda regions: {"here": 0, "size": 1}, tidy=lambda *a: None)
    daemon = Daemon(self.params, files=files)  # ty: ignore[invalid-argument-type]
    with mock.patch.object(daemon_py, "Metering", lambda clock: lambda: True), mock.patch.object(daemon_py, "SOON", 0.01):
      thread = threading.Thread(target=daemon.download, args=(done,))
      thread.start()
      time.sleep(0.2)
      before = len(calls)
      self.params.put("MapRegions", ["washington"], block=True)
      time.sleep(0.2)
      done.set()
      thread.join(5.0)
    assert (before, len(calls)) == (1, 2) and calls[1][1] == ["washington"], "and otherwise looks only now and then"

  def test_cellular_is_for_what_was_chosen_then(self):
    state = {"here": 1, "size": 2}
    during: list = []
    daemon = Daemon(self.params, files=NS(step=lambda *a: [f() for f in during] and False, describe=lambda regions: state))  # ty: ignore[invalid-argument-type]
    self.params.put("MapRegions", ["washington"], block=True)
    self.params.put_bool("MapsOverCellular", True, block=True)
    daemon.download_step(True)
    assert self.params.get_bool("MapsOverCellular") and self.params.get("MapState")["here"] == 1
    state["here"] = 2
    during.append(lambda: self.params.put("MapRegions", ["washington", "oregon"], block=True))
    daemon.download_step(True)
    assert self.params.get_bool("MapsOverCellular"), "somebody has chosen one more, with leave, while the last file came"
    during.clear()
    daemon.download_step(True)
    assert not self.params.get_bool("MapsOverCellular")

  def test_whoever_only_looks_at_the_list_gets_no_squares(self):
    places = []
    daemon = Daemon(self.params, files=NS(step=lambda place, *a: places.append(place) or False, describe=lambda regions: {"here": 0, "size": 0}))  # ty: ignore
    daemon.place = place(0, 0)
    daemon.download_step(True)
    self.params.put_bool("AlphaLongitudinalEnabled", True, block=True)
    for key, value in (("SpeedLimitSign", 1), ("SpeedLimitCruise", 1), ("StreetName", True), ("MapRegions", ["iowa"])):
      self.params.put(key, value, block=True)
      daemon.download_step(True)
      self.params.remove(key)
    assert places == [None, *[place(0, 0)] * 4]

  def test_the_last_region_goes_with_its_files(self):
    server = Server(("N40W102", "N42W102"))
    files = Files(self.folder, server)
    while files.step(None, ("north",), metered=False):
      pass
    self.params.put("MapRegions", ["north"], block=True)
    daemon = Daemon(self.params, files=files)
    thread = threading.Thread(target=daemon.run)
    with mock.patch.object(daemon_py, "Metering", lambda clock: lambda: False), mock.patch.object(daemon_py, "SOON", 30.0):
      thread.start()
      time.sleep(0.2)
      assert len(list(self.folder.glob("*.npz"))) == 2
      self.params.put("MapRegions", [], block=True)
      thread.join(5.0)
    assert not thread.is_alive() and not list(self.folder.glob("*.npz")), "though nobody needs the daemon any more"

  def test_a_broken_file(self):
    self.put_map(35)
    next(self.folder.glob("*.npz")).write_bytes(b"broken")
    assert str(self.drive(0).state) == "noMap"

  def test_where_the_last_drive_ended(self):
    assert self.daemon.last_place() is None
    msg = messaging.new_message("gpsLocationExternal", valid=True)
    msg.gpsLocationExternal.latitude, msg.gpsLocationExternal.longitude, msg.gpsLocationExternal.hasFix = 41.5, -100.5, True
    self.params.put("LastGPSPosition", msg.to_bytes(), block=True)
    assert self.daemon.last_place() == (41.5, -100.5)
    self.params.put("LastGPSPosition", b"nonsense", block=True)
    assert self.daemon.last_place() is None

  def test_it_ends_with_the_setting(self):
    process = managed_processes["maps"]
    assert isinstance(process, DaemonProcess) and process.module == "openpilot.astralpilot.maps", "openpilot doesn't wait for it"
    CP = NS()
    assert not wanted(self.params) and not process.should_run(True, self.params, CP), "off unless switched on"
    self.params.put("SpeedLimitSign", 1, block=True)
    assert wanted(self.params) and process.should_run(True, self.params, CP) and process.should_run(False, self.params, CP)
    self.params.put("SpeedLimitSign", 0, block=True)
    self.params.put("SpeedLimitCruise", 2, block=True)
    assert not wanted(self.params), "nothing without openpilot's gas and brakes"
    self.params.put_bool("AlphaLongitudinalEnabled", True, block=True)
    self.params.put_bool("IsMetric", True, block=True)
    assert not wanted(self.params), "nor in km/h"
    self.params.put_bool("IsMetric", False, block=True)
    self.params.put("SpeedLimitCruise", 0, block=True)
    for key, on, off in (("StreetName", True, False), ("SpeedLimitCruise", 1, 0), ("SpeedLimitCruise", 2, 0), ("MapList", True, False),
                         ("MapRegions", ["iowa"], [])):
      self.params.put(key, on, block=True)
      assert wanted(self.params) and process.should_run(False, self.params, CP), key
      self.params.put(key, off, block=True)
      assert not wanted(self.params) and not process.should_run(False, self.params, CP), key
    self.params.put("SpeedLimitSign", 1, block=True)
    self.now += 10.0
    daemon = Daemon(self.params, self.folder)
    with mock.patch.object(Daemon, "download", lambda *a: None):
      thread = threading.Thread(target=daemon.run)
      thread.start()
      self.params.put("SpeedLimitSign", 0, block=True)
      thread.join(5.0)
    assert not thread.is_alive()


class TestBuild(OpenpilotTestCase):
  """Only where the libraries for it are: they aren't part of openpilot's environment"""

  def setUp(self):
    if importlib.util.find_spec("osmium") is None or importlib.util.find_spec("shapely") is None:
      self.skipTest("no osmium and shapely")

  def test_limits(self):
    from openpilot.astralpilot.maps.build import read_limits, read_one_way
    for tags, expected in (({"maxspeed": "35 mph"}, (35, 35)), ({"maxspeed": "35mph"}, (35, 35)), ({"maxspeed": "50"}, (0, 0)),
                           ({"maxspeed": "33 mph"}, (0, 0)),
                           ({"maxspeed": "signals"}, (0, 0)), ({}, (0, 0)), ({"maxspeed": "25 mph", "maxspeed:backward": "35 mph"}, (25, 35)),
                           ({"maxspeed:forward": "40 mph"}, (40, 0)), ({"maxspeed": "95 mph"}, (0, 0))):
      assert read_limits(tags) == expected, tags
    for value, expected in (("50", KMH + 50), ("110 km/h", KMH + 110), ("25", KMH + 25), ("35", 0), ("130", 0), ("5", 0), ("35 mph", 35), ("CA:ON:urban", 0),
                            ("50;30", 0), ("90-110", 0), ("", 0)):
      assert read_limits({"maxspeed": value}, canada=True) == (expected, expected), value
    assert read_limits({"maxspeed": "50 km/h"}) == (0, 0)
    for tags, expected in (({"oneway": "yes"}, 1), ({"oneway": "-1"}, -1), ({"highway": "motorway"}, 1), ({"highway": "motorway", "oneway": "no"}, 0),
                           ({"junction": "roundabout"}, 1), ({"highway": "primary"}, 0),
                           ({"highway": "motorway", "oneway": "reversible"}, 0)):
      assert read_one_way(tags) == expected, tags

  def test_road_names(self):
    from openpilot.astralpilot.maps.build import read_name, region_of
    for tags, kind, expected in (({"name": "Main  Street", "ref": "US 6"}, "primary", "Main Street"), ({"ref": "US 6"}, "primary", "US 6"),
                                 ({"name": "Some Freeway", "ref": "I 80;US 6"}, "motorway", "I-80"), ({"name": "Some Freeway"}, "motorway", "Some Freeway"),
                                 ({"ref": "NE 92"}, "trunk", "NE 92"), ({"ref": "CR 5\nCR 6"}, "minor", "CR 5 CR 6"),
                                 ({}, "minor", ""), ({"name": "Ramp"}, "link", "Ramp")):
      assert read_name(tags, kind) == expected, tags
    for tags, kind, region, expected in (({"ref": "401", "name": "Some Freeway"}, "motorway", "ontario", "Hwy 401"),
                                         ({"ref": "7"}, "primary", "ontario", "Hwy 7"),
                                         ({"ref": "20;55"}, "motorway", "quebec", "Autoroute 20"), ({"ref": "138"}, "trunk", "quebec", "Route 138"),
                                         ({"ref": "138", "name": "Rue Principale"}, "primary", "quebec", "Rue Principale"),
                                         ({"ref": "QEW", "name": "Queen Elizabeth Way"}, "motorway", "ontario", "QEW"),
                                         ({"ref": "CN 3", "name": "Crowsnest Highway"}, "trunk", "british-columbia", "Crowsnest Highway"),
                                         ({"ref": "YH 16"}, "trunk", "alberta", "YH 16"), ({"ref": "somebody@example.com"}, "secondary", "quebec", "")):
      assert read_name(tags, kind, region) == expected, tags
    assert region_of("https://example.com/us/new-york-latest.osm.pbf") == ("new-york", False) == region_of("new-york.osm.pbf")
    assert region_of("https://example.com/canada/nova-scotia-latest.osm.pbf") == ("nova-scotia", True) == region_of("/maps/canada/nova-scotia.osm.pbf")

  def test_leaves_out_only_what_is_straight(self):
    from openpilot.astralpilot.maps.build import PRECISION, leave_out_points
    r = random.Random(2)
    roads, at = {}, {}
    for number in range(60):
      points, refs, north, east, bearing = [], [], r.uniform(0, 2000), r.uniform(0, 2000), r.uniform(0, 6.28)
      for i in range(r.randint(2, 60)):
        points.append(place(north, east))
        refs.append(number * 1000 + i)
        bearing += r.gauss(0, 0.05)
        north, east = north + 15 * math.cos(bearing), east + 15 * math.sin(bearing)
      roads[number] = [np.rint(np.array(points) * DEGREE).astype(np.int32), np.array(refs), (35, 35), PRIMARY, "x"]
    for number in range(0, 58, 2):  # every other one starts on a point of the next
      other = r.randrange(len(roads[number + 1][1]))
      roads[number][0][0], roads[number][1][0] = roads[number + 1][0][other], roads[number + 1][1][other]
      at[number] = tuple(roads[number][0][0])
    small = leave_out_points({n: tuple(road) for n, road in roads.items()})
    assert sum(len(s[0]) for s in small.values()) < 0.6 * sum(len(road[0]) for road in roads.values())
    scale = np.array([METERS, METERS * math.cos(math.radians(LAT))]) / DEGREE
    for number, (points, limits, kind, _) in small.items():
      whole = roads[number][0]
      assert limits == (35, 35) and kind == PRIMARY and (points[0] == whole[0]).all() and (points[-1] == whole[-1]).all()
      a, b = points[:-1] * scale, points[1:] * scale
      for p in whole * scale:
        along = np.clip(((p - a) * (b - a)).sum(1) / np.maximum(((b - a)**2).sum(1), 1e-9), 0, 1)
        assert np.hypot(*(a + along[:, None] * (b - a) - p).T).min() < PRECISION + 0.3
    for number, point in at.items():
      assert point in set(map(tuple, small[number + 1][0].tolist())), "where two roads meet both keep the point"

  def test_all_of_it(self):
    from openpilot.astralpilot.maps import build
    nodes = {1: place(0, 0), 2: place(0, 500), 3: place(0, 1000), 4: place(400, 500), 5: (41.99, -100.0), 6: (42.01, -100.0)}
    ways = {10: ((1, 2, 3), {"highway": "primary", "maxspeed": "35 mph", "name": "Main Street"}),
            11: ((2, 4), {"highway": "residential", "oneway": "-1", "maxspeed:forward": "20 mph"}),
            12: ((1, 4), {"highway": "footway"}), 13: ((1, 4), {"highway": "service"}), 14: ((3, 4), {"highway": "tertiary", "access": "private"}),
            15: ((5, 6), {"highway": "motorway", "maxspeed": "70 mph"}),
            16: ((1, 4), {"highway": "motorway", "maxspeed": "60 mph", "access": "no", "access:conditional": "yes @ (05:00-11:00)", "oneway": "reversible"})}
    text = "<osm version='0.6'>" + "".join(f"<node id='{n}' lat='{lat:.7f}' lon='{lon:.7f}'/>" for n, (lat, lon) in nodes.items()) + \
           "".join(f"<way id='{w}'>" + "".join(f"<nd ref='{n}'/>" for n in refs) + "".join(f"<tag k='{k}' v='{v}'/>" for k, v in tags.items()) + "</way>"
                   for w, (refs, tags) in ways.items()) + "</osm>"
    with tempfile.TemporaryDirectory() as folder:
      out = Path(folder) / "out"
      (Path(folder) / "made-up.osm").write_text(text)
      # the neighbor has one of the roads as well, but only a piece of it
      (Path(folder) / "neighbor.osm").write_text(text.replace("<way id='10'><nd ref='1'/>", "<way id='10'>").replace("<way id='11'>", "<way id='21'>"))
      with mock.patch("sys.argv", ["build", str(out), str(Path(folder) / "neighbor.osm"), str(Path(folder) / "made-up.osm")]):
        build.main()
      names = {p.stem for p in out.glob("*.npz")}
      assert {p.name for p in out.iterdir()} == {f"{n}.npz" for n in names} | {"index.json"}
      assert names == {"N40W102", "N42W102", "N40W100", "N42W100"}, "the one on the corner is in all four"
      square = Square.load((out / "N40W102.npz").read_bytes())
      assert square.limits.tolist() == [[35, 35], [0, 20], [70, 70], [60, 60], [0, 20]]
      assert square.kinds.tolist() == [PRIMARY, MINOR | ONE_WAY, MOTORWAY | ONE_WAY, MOTORWAY, MINOR | ONE_WAY]
      assert np.diff(square.first).tolist() == [3, 2, 2, 2, 2]
      assert square.points[square.first[1]].tolist() == [round(x * DEGREE) for x in nodes[4]], "turned around, the way cars go"
      assert [square.name(i) for i in range(5)] == ["Main Street", "", "", "", ""]
      whole = json.loads((out / "index.json").read_text())
      assert "OpenStreetMap" in whole["license"] and whole["regions"] == {"made-up": sorted(names), "neighbor": sorted(names)}
      index = Index.read((out / "index.json").read_bytes())
      assert set(index.squares) == names == set(index.of(["neighbor"])) and list(index.countries) == [USA] and "canada" not in whole
      assert all(index.squares[n].sha256 == hashlib.sha256((out / f"{n}.npz").read_bytes()).hexdigest() for n in names)

  def test_both_countries(self):
    from openpilot.astralpilot.maps import build
    nodes = {1: place(0, 0), 2: place(0, 500), 3: place(500, 0), 4: place(500, 500), 5: (43.0, -101.0), 6: (43.001, -101.0), 7: (39.0, -101.0),
             8: (39.001, -101.0)}

    def extract(ways: dict) -> str:
      return "<osm version='0.6'>" + "".join(f"<node id='{n}' lat='{lat:.7f}' lon='{lon:.7f}'/>" for n, (lat, lon) in nodes.items()) + \
             "".join(f"<way id='{w}'>" + "".join(f"<nd ref='{n}'/>" for n in refs) + "<tag k='highway' v='trunk'/>" +
                     "".join(f"<tag k='{k}' v='{v}'/>" for k, v in tags.items()) + "</way>" for w, (refs, tags) in ways.items()) + "</osm>"
    # along the border both extracts have what is on the other side
    border = {10: ((1, 2), {"maxspeed": "50", "ref": "3"}), 11: ((3, 4), {"maxspeed": "35 mph", "ref": "US 6"}), 12: ((1, 3), {"maxspeed": "25"})}
    with tempfile.TemporaryDirectory() as folder:
      out = Path(folder) / "out"
      for path, ways in (("us/ohio.osm", {**border, 20: ((7, 8), {"maxspeed": "50"})}),
                         ("canada/ontario.osm", {**border, 30: ((5, 6), {"maxspeed": "25"}), 31: ((1, 4), {"maxspeed": "80"})})):
        (Path(folder) / path).parent.mkdir()
        (Path(folder) / path).write_text(extract(ways))
      dates, read = iter(("2026-12-01", "2027-01-02", "2027-01-02")), build.read
      with mock.patch("sys.argv", ["build", str(out), *(str(Path(folder) / p) for p in ("canada/ontario.osm", "us/ohio.osm", "us/ohio.osm"))]), \
           mock.patch.object(build, "read", lambda *a: (read(*a)[0], next(dates))):
        build.main()
      squares = {p.stem: Square.load(p.read_bytes()) for p in out.glob("*.npz")}
      assert set(squares) == {"N38W102", "N40W102", "N42W102"}
      assert squares["N40W102"].limits.tolist() == [[KMH + 50] * 2, [35] * 2, [0] * 2, [KMH + 80] * 2], "in order of their numbers, each once"
      assert [squares["N40W102"].name(i) for i in range(4)] == ["Hwy 3", "US 6", "", ""]
      assert squares["N42W102"].limits.tolist() == [[KMH + 25] * 2] and squares["N38W102"].limits.tolist() == [[0, 0]]
      whole = json.loads((out / "index.json").read_text())
      assert whole["regions"] == {"ohio": ["N38W102", "N40W102"]} and set(whole["squares"]) == {"N38W102", "N40W102"}, "for versions that only know the USA"
      assert whole["date"] == "2027-01-02", "that of most of them, not of the one that is old"
      assert whole["canada"]["regions"] == {"ontario": ["N40W102", "N42W102"]} and set(whole["canada"]["squares"]) == {"N42W102"}
      index = Index.read((out / "index.json").read_bytes())
      assert set(index.squares) == set(squares) and index.of([CANADA]) == ["N40W102", "N42W102"] and index.of([USA]) == ["N38W102", "N40W102"]
