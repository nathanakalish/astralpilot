"""What the path's colors say, and that a bad number doesn't end the screen: manager wouldn't start it again."""
import os
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

os.environ.setdefault("RAYLIB_BACKEND", "headless")

import raylib_nb as rl

from openpilot.astralpilot.ui import onroad, path_colors, theme
from openpilot.astralpilot.ui.path_colors import BAND, FURTHEST, GAP, PathColors, heights_on_screen
from openpilot.common.realtime import DT_MDL
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.onroad import model_renderer as commas

NAN = float("nan")
FOCAL, HEIGHT = 600.0, 1.2  # px, m
TO_SCREEN = np.array([[232, FOCAL, 0], [110, 0, FOCAL], [1, 0, 0]], np.float32)
BLUE = theme.THEMES[theme.PLEIADES]


def plan(v0: float, v1: float, reach: float = 60.0, braking=None):
  """A path straight ahead: speeds from v0 to v1 with even braking, m/s"""
  x = np.linspace(0, 1, 33)**2 * reach
  v = np.sqrt(np.maximum(v0**2 + (v1**2 - v0**2) * x / reach, 0.0))
  a = np.full(33, (v1**2 - v0**2) / (2 * reach)) if braking is None else -np.interp(x, *braking)
  return NS(position=NS(x=x.tolist(), y=[0.0] * 33, z=[0.0] * 33), velocity=NS(x=v.tolist()), acceleration=NS(x=a.tolist()))


class PathTest(OpenpilotTestCase):
  def setUp(self):
    self.colors = PathColors()

  def run_for(self, model, a_target: float, v_ego: float, active: bool = True, t: float = 2.0) -> None:
    for _ in range(round(t / DT_MDL)):
      self.colors.update(model, a_target, v_ego, active)

  def at(self, *places: float, look=BLUE) -> list[tuple[int, int, int, int]]:
    """The colors at these places, m ahead"""
    path = np.column_stack((np.linspace(0, FURTHEST, 33), np.zeros((33, 2)))).astype(np.float32)
    seen, heights = heights_on_screen(self.colors.places(), path, TO_SCREEN, HEIGHT, 240.0)
    gradient = self.colors.gradient(seen, heights, look)
    assert len(gradient.colors) == len(gradient.stops) == len(seen) and (np.diff(gradient.stops) >= 0).all()
    index = [int(np.argmin(np.abs(seen - p))) for p in places]
    return [(gradient.colors[i].r, gradient.colors[i].g, gradient.colors[i].b, gradient.colors[i].a) for i in index]


class TestColors(PathTest):
  def test_holding_and_speeding_up(self):
    for model, a in ((plan(15, 15), 0.0), (plan(10, 18), 1.2), (plan(15, 14.8), -0.1)):
      self.run_for(model, a, 15.0)
      for r, g, b, _ in self.at(5, 15, 30):
        assert b > g > r
      for r, g, b, _ in self.at(5, 15, 30, look=None):
        assert g > r and g > b, "without a theme as comma's path without gas and brakes"
      assert self.colors.red == 0.0

  def test_amber_where_it_slows_down(self):
    self.run_for(plan(15, 12, braking=([0, 20, 25, 60], [0, 0, 1.0, 1.0])), 0.0, 15.0)
    near, far = self.at(8, 40)
    assert near[2] > near[0] and far[:3] == path_colors.AMBER
    assert self.colors.red == 0.0

  def test_a_plan_that_trembles_does_not_flicker(self):
    trembling = [plan(15, 12, braking=([0, 60], [b, b])) for b in (0.35, 0.75)]
    seen = []
    for i in range(80):
      self.colors.update(trembling[i % 2], -0.1, 15.0, True)
      seen.append(self.at(20)[0][:3])
    steps = np.abs(np.diff(np.array(seen[40:], int), axis=0)).max(axis=1)
    assert steps.max() < 60, "of 255. From one frame to the next it would be about all of them"

  def test_on_the_way_to_amber_there_is_no_green(self):
    for braking in np.linspace(0, 1, 30):
      self.run_for(plan(15, 12, braking=([0, 60], [braking, braking])), 0.0, 15.0, t=DT_MDL * 40)
      r, g, b, _ = self.at(10)[0]
      assert not (g > r + 5 and g > b + 40), (braking, r, g, b)

  def test_red_only_when_it_brakes_for_the_stop(self):
    v, reach = 12.0, 50.0
    needed = v**2 / (2 * reach)
    self.run_for(plan(v, 0, reach), -0.2 * needed, v)
    assert self.colors.red == 0.0 and self.at(20)[0][:3] == path_colors.AMBER, "planned, not braking for it yet"
    self.run_for(plan(v, 0, reach), -needed, v)
    assert self.colors.red > 0.99 and self.colors.red_stop > 0.99
    assert np.abs(np.array(self.at(20)[0][:3]) - path_colors.RED).max() <= 3

  def test_red_stays_while_the_planned_stop_comes_and_goes(self):
    v, d = 13.0, 60.0
    for i in range(80):
      model = plan(v, 0 if i % 3 else 1.3, max(d, 1.0))  # every third plan ends a little too fast to be a stop
      self.colors.update(model, -1.45, v, True)
      v, d = v - 1.45 * DT_MDL, d - v * DT_MDL
      assert i < 25 or self.colors.red > 0.95, i
    for _ in range(12):
      self.colors.update(plan(v, v), 0.0, v, True)
    assert self.colors.red < 0.1, "the light turned green"

  def test_red_ends_when_the_stop_is_gone_for_good(self):
    self.run_for(plan(13, 0, 60.0), -1.45, 13.0)
    self.run_for(plan(13, 10), -1.45, 13.0, t=1.5)  # it slows down for something else
    assert self.colors.red < 0.05

  def test_one_planned_stop_does_not_make_it_red(self):
    self.run_for(plan(12, 12), -0.8, 12.0)
    self.colors.update(plan(12, 0, 60.0), -0.8, 12.0, True)
    worst = 0.0
    for _ in range(20):
      self.colors.update(plan(12, 12), -0.8, 12.0, True)
      worst = max(worst, self.colors.red)
    assert worst < 0.3

  def test_red_until_it_nearly_stands(self):
    v = 6.0
    while v > 1.1:  # the same soft braking to the end
      self.run_for(plan(v, 0, v**2 / (2 * 0.6)), -0.6, v, t=DT_MDL)
      assert v > 4.5 or self.colors.red > 0.95, v
      v -= 0.6 * DT_MDL

  def test_amber_right_ahead_while_it_slows_down_now(self):
    # for a lower set speed, or because nobody holds the wheel: the model's plan goes on
    for a in (-0.5, -1.2, -2.0):
      self.run_for(plan(15, 15), a, 15.0)
      near, far = self.at(8, 50)
      assert near[:3] == path_colors.AMBER and far[2] > far[0], a
      assert self.colors.red == 0.0
    self.run_for(plan(15, 15), -0.2, 15.0)
    assert self.at(8)[0][2] > 200

  def test_red_when_it_brakes_hard(self):
    self.run_for(plan(25, 15), -3.2, 25.0)
    assert self.colors.red > 0.99 and self.colors.red_stop == 0.0, "no stop, so its bar isn't red"

  def test_not_while_standing_or_rolling_out(self):
    self.run_for(plan(0, 0, 0.5), -2.0, 0.0)
    assert self.colors.red == 0.0
    self.run_for(plan(1.5, 0, 5.0), -0.2, 1.5)
    assert self.colors.red == 0.0

  def test_white_while_the_driver_has_the_gas(self):
    self.run_for(plan(12, 0, 50.0), -3.5, 12.0, active=False)
    assert self.colors.red == 0.0
    assert all(c[:3] == path_colors.WHITE for c in self.at(5, 15, 30))

  def test_it_fades(self):
    self.run_for(plan(12, 12), 0.0, 12.0)
    last = self.colors.red
    for _ in range(20):
      self.colors.update(plan(12, 0, 50.0), -3.5, 12.0, True)
      assert 0.0 <= self.colors.red - last < 0.25
      last = self.colors.red
    assert last > 0.95


class TestBands(PathTest):
  def dark(self) -> np.ndarray:
    """m ahead, where a gap between two bands starts"""
    places = np.arange(4.0, 25.0, 0.05)
    alpha = np.array([c[3] for c in self.at(*places)])
    return places[1:][np.diff(alpha.astype(int)) < -20]

  def test_they_lie_on_the_road(self):
    v, places = 8.0, []
    model = plan(v, 0, 40.0)
    self.run_for(model, -1.5, v)
    driven = 0.0
    for _ in range(40):
      self.colors.update(model, -1.5, v, True)
      driven += v * DT_MDL
      edges = self.dark()
      assert len(edges) >= 4
      places += [(e + driven) % (BAND + GAP) for e in edges]
    turn = np.exp(2j * np.pi * np.array(places) / (BAND + GAP))
    assert abs(turn.mean()) > 0.98, "the same places on the road in every frame"

  def test_none_without_red(self):
    self.run_for(plan(15, 15), 0.0, 15.0)
    assert not len(self.dark())


class TestBadNumbers(PathTest):
  def test_they_do_not_stay(self):
    good = plan(12, 0, 50.0)
    for where in ("position", "velocity", "acceleration"):
      for i in (0, 5, 32):
        bad = plan(12, 0, 50.0)
        getattr(bad, where).x[i] = NAN
        self.colors.update(bad, -1.5, 12.0, True)
        self.at(5, 20)
        self.colors.update(good, -1.5, 12.0, True)
        assert np.isfinite([self.colors.red, self.colors.driven]).all()
    for a, v in ((NAN, 12.0), (-1.5, NAN), (float("-inf"), 12.0)):
      self.colors.update(good, a, v, True)
      assert np.isfinite([self.colors.red, self.colors.driven]).all()
    uneven = plan(12, 0, 50.0)
    uneven.acceleration.x = uneven.acceleration.x[:20]
    self.colors.update(uneven, -1.5, 12.0, True)
    self.at(5, 20)
    empty = NS(position=NS(x=[]), velocity=NS(x=[]), acceleration=NS(x=[]))
    self.colors.update(empty, -1.5, 12.0, True)
    self.at(5, 20)

  def test_nothing_to_see(self):
    places = np.linspace(0, 50, 20)
    for path in (np.empty((0, 3)), np.zeros((1, 3)), np.full((33, 3), NAN)):
      assert not len(heights_on_screen(places, path, TO_SCREEN, HEIGHT, 240.0)[0])

  def test_behind_a_hilltop(self):
    x = np.linspace(0, 100, 33)
    path = np.column_stack((x, np.zeros(33), 0.004 * np.maximum(x - 30, 0)**2))  # z is down
    seen, heights = heights_on_screen(np.linspace(0, 100, 200), path, TO_SCREEN, HEIGHT, 240.0)
    assert 30 < seen.max() < 45 and (np.diff(heights) >= 0).all()


class TestRenderer(PathTest):
  """The same through openpilot's model renderer"""

  def test_both_settings(self):
    sm = {"longitudinalPlan": NS(aTarget=-1.5), "carState": NS(vEgo=12.0), "carControl": NS(longActive=True)}
    ui, own = NS(sm=sm, has_longitudinal_control=True), NS(path_colors=True)
    with mock.patch.object(onroad, "ui_state", ui), mock.patch.object(onroad, "state", own), mock.patch.object(onroad, "get_theme", lambda: BLUE), \
         mock.patch.object(commas, "ui_state", ui):
      r = onroad.ModelRenderer()
      r._rect, r._clip_region = rl.Rectangle(72, 0, 464, 240), rl.Rectangle(-500, -500, 1464, 1240)
      r._car_space_transform, r._path_offset_z = TO_SCREEN, HEIGHT
      line = NS(x=np.linspace(0, 100, 33).tolist(), y=[0.0] * 33, z=[0.0] * 33)
      model = plan(12, 0, 50.0)
      model.laneLines, model.roadEdges, model.laneLineProbs, model.roadEdgeStds = [line] * 4, [line] * 2, [0.9] * 4, [0.1] * 2
      for _ in range(40):
        r._update_raw_points(model)
      r._update_model(None, r._path.raw_points[:, 0])
      assert r._path_colors.red > 0.99 and any(c.r > 240 and c.g < 60 for c in r._path_gradient.colors)
      # as far up as the polygon goes
      top = 1 - r._path.projected_points[:, 1].min() / 240
      assert abs(max(r._path_gradient.stops) - top) < 0.03
      own.path_colors = False
      with mock.patch("openpilot.selfdrive.ui.onroad.model_renderer.ui_state", ui):
        r._update_model(None, r._path.raw_points[:, 0])
      assert not any(c.b < 60 and c.r > 250 and c.g < 45 for c in r._path_gradient.colors) and len(r._path_gradient.colors) < 34
      own.path_colors, ui.has_longitudinal_control = True, False
      untouched = r._path_gradient
      with mock.patch("openpilot.selfdrive.ui.onroad.model_renderer.ui_state", ui):
        r._update_model(None, r._path.raw_points[:, 0])
      assert r._path_gradient is untouched, "a car that controls its own speed: these colors would say nothing"

  def test_the_bar_of_a_stop(self):
    ui, own, drawn = NS(has_longitudinal_control=True), NS(path_colors=True), []
    with mock.patch.object(onroad, "ui_state", ui), mock.patch.object(onroad, "state", own), \
         mock.patch.object(onroad, "draw_polygon", lambda rect, points, color: drawn.append(color)), mock.patch.object(commas, "draw_polygon", lambda *a: None):
      r = onroad.ModelRenderer()
      r._stop_point.bar, r._stop_point.fade_filter.x = np.zeros((4, 2), np.float32), 1.0
      r._draw_lead_indicator()
      assert not drawn, "white, as comma has it, while the stop is only planned"
      r._path_colors.stopping.x = r._path_colors.active.x = 1.0
      r._draw_lead_indicator()
      assert [(c.r, c.g, c.b, c.a) for c in drawn] == [(*path_colors.RED, 255)]
      own.path_colors = False
      r._draw_lead_indicator()
      assert len(drawn) == 1
