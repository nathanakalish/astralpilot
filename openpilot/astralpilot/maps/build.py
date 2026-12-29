#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy==2.5.5", "osmium==4.4.0", "shapely==2.2.0"]
# ///
"""Makes the map files: PYTHONPATH=. uv run --script openpilot/astralpilot/maps/build.py <out folder> <extract.osm.pbf, or its URL>...

The extracts are the states of the USA and the provinces of Canada from download.geofabrik.de, the latter in a folder with the name canada, as there. All
extracts that touch a square have to be there for it to be complete. github.com/nathanakalish/astralpilot-maps does it for both countries once a month.
The result is a database derived from OpenStreetMap: © OpenStreetMap contributors, under the Open Database License (openstreetmap.org/copyright), and so are
these files.
"""
import argparse
import contextlib
import datetime
import hashlib
import json
import re
import statistics
import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Generator
from pathlib import Path

import numpy as np
import osmium  # ty: ignore[import-not-found]
import shapely  # ty: ignore[import-not-found]

from openpilot.astralpilot.maps.square import DEGREE, KINDS, KMH, LICENSE, MARGIN, METERS, ONE_WAY, SIDE, VERSION, Square, name_of

KIND = {"motorway": "motorway", "trunk": "trunk", "primary": "primary", "secondary": "secondary", "tertiary": "tertiary", "unclassified": "minor",
        "residential": "minor", "living_street": "minor", "road": "minor", **dict.fromkeys((f"{k}_link" for k in KINDS[:5]), "link")}
PRECISION = 1.5  # m a road may be off after leaving out points
LONGEST = 60_000  # points of a road


def read_limit(tags, ways: tuple[str, ...], canada: bool = False) -> int:
  """As in Square, from the first of these tags, 0 for none. Without a unit it is km/h, which no sign in the USA says: there, mostly somebody forgot the unit"""
  for tag in ways:
    if (value := tags.get(tag)) is not None:
      m = re.fullmatch(r"(\d{1,3}) ?(mph|km/h|kmh|kph|)", value.strip())
      number, unit = (int(m[1]), m[2]) if m else (0, "")
      if unit == "mph":
        return number if 5 <= number <= 85 and number % 5 == 0 else 0
      return KMH + number if canada and 10 <= number <= 120 and (number % 10 == 0 or number in (15, 25)) else 0
  return 0


def read_limits(tags, canada: bool = False) -> tuple[int, int]:
  return read_limit(tags, ("maxspeed:forward", "maxspeed"), canada), read_limit(tags, ("maxspeed:backward", "maxspeed"), canada)


def read_one_way(tags) -> int:
  """1 along the road, -1 against it, 0 for both"""
  value = tags.get("oneway")
  if value in ("yes", "true", "1"):
    return 1
  if value in ("-1", "reverse"):
    return -1
  if value in ("reversible", "alternating"):
    return 0
  return int(value != "no" and (tags.get("highway") in ("motorway", "motorway_link") or tags.get("junction") in ("roundabout", "circular")))


def read_name(tags, kind: str, region: str = "") -> str:
  """What the signs along the road say: a freeway's number, any other road's name"""
  number = " ".join(tags.get("ref", "").split(";")[0].split())
  name = " ".join(tags.get("name", "").split())
  if re.fullmatch(r"I \d+\w?", number):
    number = number.replace(" ", "-")
  elif "@" in number or (name and re.fullmatch(r"(CN|YH) \d+", number)):  # nonsense, and what nobody calls the Crowsnest and Yellowhead Highways
    number = ""
  elif region in ("ontario", "quebec") and re.fullmatch(r"\d+\w?", number):  # the others have letters in front
    number = f"{'Hwy' if region == 'ontario' else 'Autoroute' if kind == 'motorway' else 'Route'} {number}"
  return (number or name) if kind in ("motorway", "trunk") else (name or number)


@contextlib.contextmanager
def on_disk(extract: str, folder: Path) -> Generator[str]:
  """Only while it is read: together they are too large to keep"""
  if not extract.startswith("https://"):
    yield extract
    return
  path = folder / "extract.osm.pbf"
  try:
    # one that breaks off among fifty would cost hours of work
    subprocess.run(["curl", "-fsSL", "--retry", "5", "--retry-delay", "60", "--retry-all-errors", "-o", str(path), extract], check=True)
    yield str(path)
  finally:
    path.unlink(missing_ok=True)


def read(path: str, region: str = "", canada: bool = False) -> tuple[dict, str]:
  """Roads by OpenStreetMap's number: points (1e-6 deg), numbers of the points, limits, kind, name. And the day the data is from"""
  roads = {}
  ways = osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY).with_locations().with_filter(osmium.filter.EntityFilter(osmium.osm.WAY)) \
                                                                   .with_filter(osmium.filter.KeyFilter("highway"))
  date = ways.header.get("osmosis_replication_timestamp") or datetime.date.today().isoformat()
  for way in ways:
    kind = KIND.get(way.tags["highway"])
    if kind is None or way.tags.get("area") == "yes":
      continue
    # a freeway's reversible lanes are closed, but for the hours in which they are open
    if way.tags.get("access") in ("no", "private") and "yes" not in way.tags.get("access:conditional", ""):
      continue
    nodes = [(n.ref, n.lat, n.lon) for n in way.nodes if n.location.valid()]
    if len(nodes) < 2 or len(nodes) > LONGEST:
      continue
    along = read_one_way(way.tags)
    limits, points = read_limits(way.tags, canada), np.rint(np.array([n[1:] for n in nodes]) * DEGREE).astype(np.int32)
    refs = np.array([n[0] for n in nodes], np.int64)
    if along < 0:
      limits, points, refs = limits[::-1], points[::-1], refs[::-1]
    roads[way.id] = (points, refs, limits, KINDS.index(kind) | (ONE_WAY if along else 0), read_name(way.tags, kind, region))
  return roads, date[:10]


def leave_out_points(roads: dict) -> dict:
  """The ones a road is straight without. Not where another road starts, ends or crosses: there they have to have the same point"""
  points, refs = (np.concatenate([r[i] for r in roads.values()]) for i in (0, 1))
  lengths = np.array([len(r[1]) for r in roads.values()])
  ends = np.cumsum(lengths)
  _, which, counts = np.unique(refs, return_inverse=True, return_counts=True)
  keep = counts[which] > 1
  keep[ends - 1] = keep[ends - lengths] = True

  # each piece from one of those to the next is made simpler by itself. The number of a point goes along as its height
  last = np.zeros(len(points), bool)
  last[ends - 1] = True
  twice = keep & ~last
  twice[ends - lengths] = False  # ends a piece and starts the next one
  number = np.repeat(np.arange(len(points)), 1 + twice)
  starts = np.zeros(len(number), bool)
  starts[1:] = number[1:] == number[:-1]
  first = np.zeros(len(points), bool)
  first[ends - lengths] = True
  piece = np.cumsum(starts | first[number]) - 1
  start = np.repeat(points[ends - lengths], lengths, axis=0)  # of its road
  north, east = ((points - start) / DEGREE * METERS).T
  meters = np.column_stack((east * np.cos(np.radians(start[:, 0] / DEGREE)), north, np.arange(len(points))))
  lines = shapely.simplify(shapely.linestrings(meters[number], indices=piece), PRECISION, preserve_topology=False)
  keep[shapely.get_coordinates(lines, include_z=True)[:, 2].astype(int)] = True

  lengths = np.add.reduceat(keep, ends - lengths, dtype=int)
  parts = np.split(points[keep], np.cumsum(lengths)[:-1])
  return {n: (part, *road[2:]) for (n, road), part in zip(roads.items(), parts, strict=True)}


def squares_of(points: np.ndarray) -> set[tuple[int, int]]:
  """Whose roads these are, by their points and those a bit further"""
  found = set()
  for dy in (-MARGIN, MARGIN):
    for dx in (-MARGIN, MARGIN):
      corners = np.unique(np.floor((points / DEGREE + (dy, dx)) / SIDE).astype(int), axis=0)
      found |= {(int(a) * SIDE, int(b) * SIDE) for a, b in corners}
  return found


def write_part(folder: Path, extract: int, roads: dict, canada: bool = False) -> None:
  """What one extract has of each square, to be put together with the others: all of them at once would be too much to remember"""
  by_square = defaultdict(list)
  for number in sorted(roads):
    for square in squares_of(roads[number][0]):
      by_square[square].append(number)
  for square, numbers in by_square.items():
    points, limits, kinds, names = zip(*(roads[n] for n in numbers), strict=True)
    np.savez(folder / f"{name_of(*square)}-{extract}.npz", square=square, numbers=numbers, lengths=[len(p) for p in points], points=np.concatenate(points),
             limits=limits, kinds=kinds, names=names, canada=canada)


def at_the_border(limit: int) -> int:
  """Extracts reach a bit into the next country. What Canada's say of a road there is right for both, but for a unit that was forgotten in the USA. In Canada
  nearly all limits are tens, there half of them"""
  return 0 if limit > KMH and (limit - KMH) % 10 else limit


def put_together(parts: list[Path]) -> Square:
  roads: dict = {}
  for part in parts:
    with np.load(part) as z:
      (south, west), canada = z["square"].tolist(), bool(z["canada"])
      for number, points, limits, kind, name in zip(z["numbers"].tolist(), np.split(z["points"], np.cumsum(z["lengths"])[:-1]), z["limits"].tolist(),
                                                    z["kinds"], z["names"].tolist(), strict=True):
        # a road on a border is in both extracts, and in one of them maybe only in part
        key = (number, canada)
        if key not in roads or len(points) > len(roads[key][0]):
          roads[key] = (points, limits, kind, name)
  for number in {n for n, canada in roads if canada and (n, False) in roads}:
    in_usa, (points, limits, kind, name) = roads.pop((number, False)), roads[number, True]
    roads[number, True] = (max(in_usa[0], points, key=len), [at_the_border(limit) for limit in limits], kind, name)
  points, limits, kinds, names = zip(*(roads[n] for n in sorted(roads)), strict=True)
  first = np.concatenate(([0], np.cumsum([len(p) for p in points])))
  different = ["", *sorted(set(names) - {""})]
  number_of = {name: i for i, name in enumerate(different)}
  return Square(south, west, np.concatenate(points), first, np.array(limits), np.array(kinds), different, np.array([number_of[n] for n in names]))


def region_of(path: str) -> tuple[str, bool]:
  """washington, for .../us/washington-latest.osm.pbf, and whether it is in Canada"""
  *folders, name = path.split("/")
  return re.sub(r"(-latest)?\.osm(\.pbf)?$", "", name), folders[-1:] == ["canada"]


def main() -> None:
  parser = argparse.ArgumentParser()
  parser.add_argument("out", type=Path)
  parser.add_argument("extracts", nargs="+")
  args = parser.parse_args()
  args.out.mkdir(parents=True, exist_ok=True)

  index: dict[str, dict] = {}
  regions: tuple[dict[str, list[str]], dict[str, list[str]]] = {}, {}  # of the USA, of Canada
  with tempfile.TemporaryDirectory(dir=args.out) as folder:
    parts, dates = Path(folder), []
    for i, path in enumerate(args.extracts):
      region, canada = region_of(path)
      with on_disk(path, parts) as extract:
        roads, date = read(extract, region, canada)
      print(path, len(roads), "roads", flush=True)
      if roads:
        write_part(parts, i, leave_out_points(roads), canada)
        dates.append(date)
        regions[canada][region] = sorted(p.name.split("-")[0] for p in parts.glob(f"*-{i}.npz"))
    for name in sorted({n for country in regions for names in country.values() for n in names}):
      square = put_together(sorted(parts.glob(f"{name}-*.npz")))
      data = square.save()
      assert name == name_of(square.south, square.west) and Square.load(data).names == square.names
      (args.out / f"{name}.npz").write_bytes(data)
      index[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
      print(name, len(square.kinds), "roads", len(square.points), "points", len(square.names), "names", round(len(data) / 1e6, 2), "MB", flush=True)
  release = datetime.datetime.now(datetime.UTC).strftime("maps-%Y-%m-%d-%H%M")  # where the squares go: see files.py
  in_usa = {n for names in regions[0].values() for n in names}
  about = {"license": LICENSE, "version": VERSION, "release": release,
           "date": statistics.mode(dates),  # there may be an extract that nobody has made anew for weeks
           "regions": regions[0], "squares": {n: file for n, file in index.items() if n in in_usa}}
  if regions[1]:  # apart, with the squares that aren't there yet. Versions that only know the USA look no further
    about["canada"] = {"regions": regions[1], "squares": {n: file for n, file in index.items() if n not in in_usa}}
  (args.out / "index.json").write_text(json.dumps(about, indent=1, ensure_ascii=False))


if __name__ == "__main__":
  main()
