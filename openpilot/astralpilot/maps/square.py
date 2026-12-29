"""A map file: the roads of a square of 2 by 2 degrees, with their speed limits and names. A zip of numpy arrays, a few megabytes at most.

  license  whose data this is, and under which license
  about    version, the southwest corner
  points   latitude and longitude of every road's points, 1e-6 deg, each less the one before it
  lengths  points per road
  limits   mph along the road and against it, 0: not known
  limits_kmh  the same for roads whose signs say km/h. They have 0 in limits. Only there if the square has such roads
  kinds    KINDS, and ONE_WAY for the ones that are
  names    all different ones, a line for each. The first is empty
  named    which of them each road has

The same roads always make the same file, to the last bit: a device only downloads what has changed.
"""
import dataclasses
import io
import math
import zipfile
from typing import Self

import numpy as np

VERSION = 1
SIDE = 2  # deg
MARGIN = 0.02  # deg of the neighbors' roads in every file: whoever drives along an edge doesn't change files all the time
DEGREE = 1_000_000
METERS = 111_320.0  # per degree of latitude

LICENSE = "© OpenStreetMap contributors, under the Open Database License (ODbL) 1.0: https://www.openstreetmap.org/copyright"
KINDS = ("motorway", "trunk", "primary", "secondary", "tertiary", "minor", "link")
ONE_WAY = 128
KMH = 256  # added to a limit in km/h: 50 is 50 mph, KMH + 50 is 50 km/h


def corner(lat: float, lon: float) -> tuple[int, int]:
  """The southwest one of the square this is in"""
  return math.floor(lat / SIDE) * SIDE, math.floor(lon / SIDE) * SIDE


def speed_of(limit: int) -> tuple[int, bool]:
  """The number on the sign, and whether it is km/h"""
  return (limit - KMH, True) if limit > KMH else (limit, False)


def name_of(south: int, west: int) -> str:
  return f"{'N' if south >= 0 else 'S'}{abs(south):02d}{'E' if west >= 0 else 'W'}{abs(west):03d}"


def names_around(lat: float, lon: float, reach: float) -> list[str]:
  """The square of a place first, then the others within reach, in degrees of latitude"""
  wide = reach / max(math.cos(math.radians(lat)), 0.1)
  names = [name_of(*corner(lat + dy * reach, lon + dx * wide)) for dy in (0, -1, 1) for dx in (0, -1, 1)]
  return list(dict.fromkeys(names))


@dataclasses.dataclass(frozen=True)
class Square:
  south: int
  west: int
  points: np.ndarray  # n x 2, 1e-6 deg
  first: np.ndarray  # of each road's points, and the end of the last
  limits: np.ndarray  # roads x 2, mph, or KMH + km/h
  kinds: np.ndarray
  names: list[str]
  named: np.ndarray

  def __post_init__(self):
    # a segment goes from its point to the next one of the same road
    road_of_point = np.repeat(np.arange(len(self.kinds), dtype=np.int32), np.diff(self.first))
    starts = np.flatnonzero(road_of_point[1:] == road_of_point[:-1]).astype(np.int32)
    object.__setattr__(self, "segments", starts)
    object.__setattr__(self, "road_of_segment", road_of_point[starts])

  segments: np.ndarray = dataclasses.field(init=False)
  road_of_segment: np.ndarray = dataclasses.field(init=False)

  def has(self, lat: float, lon: float, more: float = 0.0) -> bool:
    return self.south - more <= lat < self.south + SIDE + more and self.west - more <= lon < self.west + SIDE + more

  def near(self, lat: float, lon: float, reach: float) -> np.ndarray:
    """Which segments may come within reach meters of a place. It goes over all of them: a few milliseconds"""
    dy, dx = reach / METERS * DEGREE, reach / (METERS * math.cos(math.radians(lat))) * DEGREE
    found = np.ones(len(self.segments), dtype=bool)
    for axis, (at, d) in enumerate(((lat * DEGREE, dy), (lon * DEGREE, dx))):
      a, b = self.points[self.segments, axis], self.points[self.segments + 1, axis]
      found &= (np.maximum(a, b) >= at - d) & (np.minimum(a, b) <= at + d)
    return np.flatnonzero(found)

  def name(self, road: int) -> str:
    return self.names[self.named[road]]

  def save(self) -> bytes:
    def text(s: str) -> np.ndarray:
      return np.frombuffer(s.encode(), np.uint8)
    arrays = {"license": text(LICENSE), "about": np.array([VERSION, self.south, self.west], np.int32),
              "points": np.diff(self.points, axis=0, prepend=np.zeros((1, 2), np.int32)).astype(np.int32),
              "lengths": np.diff(self.first).astype(np.uint16), "limits": self.limits.astype(np.uint8), "kinds": self.kinds.astype(np.uint8),
              "names": text("\n".join(self.names)), "named": self.named.astype(np.uint32)}
    kmh = self.limits > KMH
    if kmh.any():  # apart from the others: a version that doesn't know them must not take them for mph
      arrays |= {"limits": np.where(kmh, 0, self.limits).astype(np.uint8), "limits_kmh": np.where(kmh, self.limits - KMH, 0).astype(np.uint8)}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
      for key, array in arrays.items():
        data = io.BytesIO()
        np.lib.format.write_array(data, array, allow_pickle=False)
        z.writestr(zipfile.ZipInfo(f"{key}.npy"), data.getvalue(), zipfile.ZIP_DEFLATED, 9)  # numpy's own savez writes the time into it
    return out.getvalue()

  @classmethod
  def load(cls, data: bytes) -> Self:
    """ValueError if it isn't one"""
    try:
      with np.load(io.BytesIO(data), allow_pickle=False) as z:
        version, south, west = z["about"].tolist()
        if version != VERSION:
          raise ValueError(f"version {version}")
        names, named = z["names"].tobytes().decode().split("\n"), z["named"]
        points, lengths, limits, kinds = np.cumsum(z["points"], axis=0, dtype=np.int32), z["lengths"].astype(np.int32), z["limits"].astype(np.int32), z["kinds"]
        if "limits_kmh" in z.files:
          kmh = z["limits_kmh"].astype(np.int32)
          limits = np.where(kmh > 0, KMH + kmh, limits)
    except Exception as e:  # numpy, zipfile and zlib each have some of their own
      raise ValueError("not a map file") from e
    first = np.concatenate(([0], np.cumsum(lengths))).astype(np.int32)
    if points.shape != (first[-1], 2) or limits.shape != (len(lengths), 2) or kinds.shape != lengths.shape or (lengths < 2).any() or \
       named.shape != lengths.shape or named.max(initial=0) >= len(names):
      raise ValueError("a broken map file")
    return cls(south, west, points, first, limits, kinds, names, named)
