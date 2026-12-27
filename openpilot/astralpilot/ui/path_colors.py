"""The path in the color of what openpilot does with the gas and brakes.

  the usual color   it holds its speed or speeds up
  amber             where along the road it means to slow down, and right ahead while it does so now
  red, in bands     it is braking for a stop, or hard. The bands lie on the road, so they come toward the car
  white             the driver has the gas: it does nothing with them

A stop that is only planned isn't red yet: neither is its bar, which is white until the car brakes for it.
"""
import numpy as np
import raylib_nb as rl

from openpilot.astralpilot.ui.theme import Theme, path_gradient
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.ui.mici.onroad.model_renderer import STOP_SPEED, StopPoint
from openpilot.selfdrive.ui.onroad.model_renderer import STOCK_PATH_GRADIENT
from openpilot.system.ui.lib.polygon import Gradient

WHITE, AMBER, RED = (255, 255, 255), (255, 170, 0), (255, 40, 32)
SLOWING = (0.3, 0.8)  # m/s^2 of planned braking: none, all of the amber
SLOWING_NOW = (0.3, 0.5)  # m/s^2 of braking in this moment, the same. For a lower set speed it is 0.5, which the model's plan knows nothing of
STOPPING = (0.5, 0.7)  # braking, as a share of what it takes to stop where that is planned: none, all of the red
STOPPING_MIN = 0.3  # m/s^2. A car that rolls to a stop by itself doesn't brake for it
MISSING = 10  # model frames: the planned stop comes and goes, so a red path keeps the last one this long
HARD = (2.2, 3.0)  # m/s^2 of braking, for whatever reason: the same
MOVING = 0.5  # m/s
CHANGE_RC = 0.2  # s
BRIGHTER = 1.6  # times as opaque in red
BAND, GAP = 3.0, 2.0  # m. On the comma 4's small screen both can still be told apart 25 m ahead
IN_GAP = 0.3  # how opaque a gap is, of the rest
BANDS_FADE = (30.0, 50.0)  # m ahead: from there on they are too thin to see
FURTHEST = 100.0  # m


def share(x, limits: tuple[float, float]):
  return np.interp(x, limits, (0.0, 1.0))


class PathColors:
  def __init__(self):
    self.active, self.stopping, self.hard, self.slowing = (FirstOrderFilter(0.0, CHANGE_RC, DT_MDL) for _ in range(4))  # 0-1
    self.stop: float | None = None  # m ahead, where a stop is planned
    self.missing = 0  # model frames since that was last in the plan
    self.v_ego = 0.0
    self.driven = 0.0  # m, of one band and the gap after it
    self.ahead = np.empty(0)  # m
    self.braking = np.empty(0)  # m/s^2, planned at these places

  @property
  def red(self) -> float:
    return max(self.stopping.x, self.hard.x) * self.active.x

  @property
  def red_stop(self) -> float:
    return self.stopping.x * self.active.x

  def _find_stop(self, model, v_ego: float) -> None:
    planned = StopPoint._get_planned_stop(model)
    if planned is not None and np.isfinite(planned):
      self.stop, self.missing = planned, 0
    elif self.stop is not None and self.missing < MISSING and self.stopping.x > 0.5:
      self.stop, self.missing = max(self.stop - v_ego * DT_MDL, 0.0), self.missing + 1
    else:
      self.stop = None

  def update(self, model, a_target: float, v_ego: float, active: bool) -> None:
    """Once per model frame. active: openpilot has the gas and brakes, and the driver isn't on the gas"""
    stopping, hard, slowing = 0.0, 0.0, 0.0
    if np.isfinite([a_target, v_ego]).all():
      self.v_ego = max(v_ego, 0.0)
      self.driven = (self.driven + self.v_ego * DT_MDL) % (BAND + GAP)
      self._find_stop(model, self.v_ego)
      if v_ego > MOVING:
        slowing, hard = float(share(-a_target, SLOWING_NOW)), float(share(-a_target, HARD))
        if self.stop is not None and -a_target > STOPPING_MIN:
          needed = (v_ego**2 - STOP_SPEED**2) / (2 * max(self.stop, 1.0))  # the plan's stop is where it gets that slow
          stopping = float(share(-a_target / max(needed, STOPPING_MIN), STOPPING))
    self.active.update(float(active))
    self.stopping.update(stopping)
    self.hard.update(hard)
    self.slowing.update(slowing)

    ahead, braking = np.array(model.position.x), -np.array(model.acceleration.x)
    fine = len(ahead) == len(braking) and len(ahead) > 1 and np.isfinite(ahead).all() and np.isfinite(braking).all()
    if not fine:
      self.ahead, self.braking = np.empty(0), np.empty(0)
      return
    self.ahead = np.maximum.accumulate(ahead)  # the plan may end with standing still, or roll back a little
    if len(self.braking) == len(braking):  # each point is a fixed time ahead. From one frame to the next they jump about as much as SLOWING is wide
      braking = self.braking + (braking - self.braking) * DT_MDL / (CHANGE_RC + DT_MDL)
    self.braking = braking

  def places(self) -> np.ndarray:
    """m ahead at which the color is worked out: enough of them, and both sides of each edge of a band"""
    places = np.linspace(0.0, 1.0, 40)**2 * FURTHEST
    if self.red > 0.01:
      starts = np.arange(-self.driven, BANDS_FADE[1], BAND + GAP)  # of the bands
      edges = np.concatenate((starts, starts + BAND))
      places = np.concatenate((places, edges - 0.01, edges + 0.01))
    return np.sort(places[places >= 0.0])

  def gradient(self, places: np.ndarray, heights: np.ndarray, theme: Theme | None) -> Gradient:
    """heights: of these places on the screen, 0 at the bottom and 1 at the top, going up"""
    usual = STOCK_PATH_GRADIENT if theme is None else path_gradient(theme)
    colors = np.array([(c.r, c.g, c.b, c.a) for c in usual.colors], float)
    color = np.column_stack([np.interp(heights, usual.stops, colors[:, i]) for i in range(3)])
    alpha = np.interp(heights, usual.stops, colors[:, 3])

    def toward(other: tuple[int, int, int], f) -> None:
      color[:] += (np.array(other) - color) * np.broadcast_to(np.asarray(f), heights.shape)[:, None]

    second = max(self.v_ego, 5.0)  # m driven in one, and enough to be seen when slow
    slowing = self.slowing.x * share(-places, (-2 * second, -second))
    if len(self.ahead):
      slowing = np.maximum(slowing, share(np.interp(places, self.ahead, self.braking), SLOWING))
    # from blue straight to amber is gray and green
    toward(WHITE, np.minimum(slowing / 0.3, 1.0))
    toward(AMBER, np.maximum((slowing - 0.3) / 0.7, 0.0))
    toward(WHITE, 1.0 - self.active.x)
    red = self.red
    toward(RED, red)
    in_gap = (places + self.driven) % (BAND + GAP) >= BAND
    alpha = alpha * (1.0 + (BRIGHTER - 1.0) * red) * np.where(in_gap, 1.0 - (1.0 - IN_GAP) * red * share(-places, (-BANDS_FADE[1], -BANDS_FADE[0])), 1.0)
    rgba = np.rint(np.clip(np.column_stack((color, alpha)), 0, 255)).astype(int).tolist()
    return Gradient(start=(0.0, 1.0), end=(0.0, 0.0), colors=[rl.Color(*c) for c in rgba], stops=heights.tolist())


def heights_on_screen(places: np.ndarray, path: np.ndarray, to_screen: np.ndarray, z_offset: float, height: float) -> tuple[np.ndarray, np.ndarray]:
  """Of the places along the path (points of x, y, z) the ones that can be seen, and how far up they are: 0 at the bottom of the screen, 1 at the top"""
  if len(path) < 2 or not np.isfinite(path).all():
    return np.empty(0), np.empty(0)
  x = np.maximum.accumulate(path[:, 0])
  places = places[places <= x[-1]]
  points = to_screen @ np.stack([places, np.interp(places, x, path[:, 1]), np.interp(places, x, path[:, 2]) + z_offset])
  ahead = points[2] > 0.1
  places, up = places[ahead], 1.0 - points[1, ahead] / points[2, ahead] / height
  # what lies behind the top of a hill can't be seen
  seen = up >= np.maximum.accumulate(up) if len(up) else np.empty(0, bool)
  return places[seen], up[seen]
