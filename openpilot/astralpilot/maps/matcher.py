"""Which road the car is on, and what its limit and name are.

GPS is off by a few meters and roads run next to, above and across each other. So every road near the car has a share of the belief that it is the one, and each
fix moves the shares: toward roads that are close and go where the car goes, and hardly ever to one that doesn't meet the road the car was on. What counts in
the end is the limit, not the road: two halves of the same road with 35 mph are 35 mph. The name goes the same way.
"""
import dataclasses
import math

import numpy as np

from openpilot.astralpilot.maps.square import DEGREE, KINDS, MARGIN, METERS, ONE_WAY, Square

REACH = 60.0  # m: roads further away than this aren't looked at
SEARCH = 500.0  # m around the car that are taken out of the map at a time
# m from a road's line to its edge, by square.KINDS. The line is in the middle of all lanes, and anywhere up to there the car is as likely to be as on it
HALF_WIDTH = np.array([8.0, 8.0, 6.0, 6.0, 4.0, 4.0, 4.0])
OFF_ROAD = 5.0  # m past that edge GPS may well be
TURNED = 12.0  # deg off the road's direction, the same
NO_ROAD = math.exp(-0.5 * 3.0**2)  # how well "none of these" fits: as well as a road three times OFF_ROAD away
MEETS = 40.0  # m around the car in which two roads have to have a common point to get from one to the other
STAY, TURN, JUMP = 1.0, 0.2, 0.001  # how likely a road follows: the same one, one it meets, any other
MIN_SPEED = 2.0  # m/s. Slower the direction is worth nothing, and little changes
SURE = 0.7  # share of the belief a limit needs
KEEP = 0.4  # and to stay
FORGET = 10.0  # s without a fix
GAP = 150.0  # m: a piece of the same road this short without a limit was forgotten by whoever wrote down the others
SAME_WAY = 30.0  # deg


@dataclasses.dataclass(frozen=True)
class Fix:
  t: float  # s
  lat: float  # deg
  lon: float
  bearing: float  # deg
  speed: float  # m/s
  accuracy: float  # m


class Matcher:
  def __init__(self):
    self.square: Square | None = None
    self.reset()

  def reset(self) -> None:
    self.belief: dict[int, float] = {}  # by road, -1 for none
    self.limit = 0  # as in Square: mph, or KMH + km/h. 0: not known
    self.name = ""  # of the road, "" if it has none or it isn't sure which one it is
    self.last_t: float | None = None
    self._known = (0, 0.0)  # kind of the road the limit is from, and the direction there
    self._gap = 0.0  # m since then
    self._around: tuple[float, float] | None = None
    self._segments = np.empty(0, int)

  @property
  def off_the_map(self) -> bool:
    """More likely none of its roads than any"""
    return max(self.belief, key=lambda r: self.belief[r], default=-1) < 0

  @property
  def on_freeway(self) -> bool:
    """Or on a road much like one: the one the limit is from"""
    return self.limit > 0 and 0 <= self._known[0] <= KINDS.index("trunk")

  def use(self, square: Square | None) -> None:
    """Another map file. Its roads have other numbers"""
    if square is not self.square:
      self.square = square
      self.reset()

  def _candidates(self, fix: Fix) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Roads near the car, once each: which, how far from its edge, degrees off its direction, and whether the car goes along it"""
    square = self.square
    assert square is not None
    scale = np.array([METERS, METERS * math.cos(math.radians(fix.lat))]) / DEGREE
    here = np.array([fix.lat, fix.lon]) * DEGREE
    if self._around is None or np.hypot(*((np.array(self._around) - here) * scale)) > SEARCH - REACH:
      self._segments = square.near(fix.lat, fix.lon, SEARCH)
      self._around = (here[0], here[1])
    segments = self._segments
    a, b = ((square.points[square.segments[segments] + i] - here) * scale for i in (0, 1))  # m north and east of the car
    d = b - a
    along = np.clip(-(a * d).sum(axis=1) / np.maximum((d * d).sum(axis=1), 1e-6), 0.0, 1.0)
    distance = np.hypot(*(a + along[:, None] * d).T)
    close = distance < REACH
    segments, d, distance = segments[close], d[close], distance[close]
    roads = square.road_of_segment[segments]

    off = (np.degrees(np.arctan2(d[:, 1], d[:, 0])) - fix.bearing + 180.0) % 360.0 - 180.0
    forward = np.abs(off) <= 90.0
    one_way = (square.kinds[roads] & ONE_WAY) > 0
    off = np.where(forward | one_way, np.abs(off), 180.0 - np.abs(off))
    # of each road the piece that fits best
    distance = np.maximum(distance - HALF_WIDTH[square.kinds[roads] & (ONE_WAY - 1)], 0.0)
    order = np.lexsort(((distance / OFF_ROAD)**2 + (off / TURNED)**2, roads))
    roads, first = np.unique(roads[order], return_index=True)
    best = order[first]
    return roads, distance[best], off[best], forward[best]

  def _meeting_points(self, road: int, fix: Fix) -> set[tuple[int, int]]:
    square = self.square
    assert square is not None
    points = square.points[square.first[road]:square.first[road + 1]]
    scale = np.array([METERS, METERS * math.cos(math.radians(fix.lat))]) / DEGREE
    near = np.hypot(*((points - np.array([fix.lat, fix.lon]) * DEGREE) * scale).T) < MEETS + fix.speed
    return {(lat, lon) for lat, lon in points[near].tolist()}

  def update(self, fix: Fix) -> int:
    """The limit, as in Square, 0 if it isn't known"""
    if self.last_t is not None and not 0.0 <= fix.t - self.last_t < FORGET:
      self.reset()
    if self.square is None or not self.square.has(fix.lat, fix.lon, more=MARGIN):
      self.reset()
      return 0
    self._gap += fix.speed * (fix.t - self.last_t if self.last_t is not None else 0.0)
    self.last_t = fix.t
    if fix.speed < MIN_SPEED and self.belief:
      return self.limit  # standing: GPS drifts, the car doesn't

    roads, distance, off, forward = self._candidates(fix)
    spread = math.hypot(OFF_ROAD, max(fix.accuracy - 3.0, 0.0))
    fits = np.exp(-0.5 * (distance / spread)**2)
    if fix.speed >= MIN_SPEED:
      fits = fits * np.exp(-0.5 * (off / TURNED)**2)
    fits_by_road = dict(zip(roads.tolist(), fits.tolist(), strict=True))
    fits_by_road[-1] = NO_ROAD

    if self.belief:
      meets = {r: self._meeting_points(r, fix) for r in {*fits_by_road, *self.belief} if r >= 0}
      new = {}
      for road, fit in fits_by_road.items():
        came = 0.0
        for old, share in self.belief.items():
          if old == road:
            way = STAY
          elif -1 in (old, road):
            way = TURN * TURN  # off the road, or onto one: a parking lot, or a road that isn't on the map
          else:
            way = TURN if meets[old] & meets[road] else JUMP
          came = max(came, share * way)
        new[road] = came * fit
    else:
      new = fits_by_road
    total = sum(new.values())
    self.belief = {r: s / total for r, s in new.items() if s / total > 1e-6}

    names: dict[str, float] = {}
    for road, share in self.belief.items():
      name = "" if road < 0 else self.square.name(road)
      names[name] = names.get(name, 0.0) + share
    likely = max(names, key=lambda n: names[n])
    self.name = likely if names[likely] > SURE else ""

    shares: dict[int, float] = {}
    along = dict(zip(roads.tolist(), forward.tolist(), strict=True))
    for road, share in self.belief.items():
      limit = 0 if road < 0 else int(self.square.limits[road, 0 if along[road] else 1])
      shares[limit] = shares.get(limit, 0.0) + share
    best = max(shares, key=lambda k: shares[k])
    if shares[best] <= SURE and shares.get(self.limit, 0.0) >= KEEP:
      return self.limit

    road = max(self.belief, key=lambda r: self.belief[r])
    kind = -1 if road < 0 else int(self.square.kinds[road]) & (ONE_WAY - 1)
    if best and shares[best] > SURE:
      self.limit, self._known, self._gap = best, (kind, fix.bearing), 0.0
    elif not (self._gap < GAP and kind == self._known[0] and abs((fix.bearing - self._known[1] + 180.0) % 360.0 - 180.0) < SAME_WAY):
      self.limit = 0
    return self.limit
