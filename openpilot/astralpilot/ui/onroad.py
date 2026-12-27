"""The road in the theme's colors, on top of openpilot's model renderer."""
import numpy as np
import raylib_nb as rl

from openpilot.astralpilot.ui.theme import ORANGE, get_theme, path_gradient, to_warning
from openpilot.selfdrive.ui.mici.onroad import model_renderer
from openpilot.selfdrive.ui.mici.onroad.model_renderer import LANE_LINE_COLORS, _faded
from openpilot.selfdrive.ui.ui_state import UIStatus, ui_state
from openpilot.system.ui.lib.polygon import Gradient, draw_polygon

WHITE_PATH = Gradient(start=(0.0, 1.0), end=(0.0, 0.0), colors=[rl.Color(255, 255, 255, a) for a in (102, 89, 0)], stops=[0.0, 0.5, 1.0])
HAZE = ((0.5, 0.45), (0.27, 1.0))  # the glow along a lane line: m to either side, share of its opacity


class ModelRenderer(model_renderer.ModelRenderer):
  def __init__(self):
    super().__init__()
    self._haze: list[tuple[int, float, np.ndarray]] = []

  def _update_model(self, lead, path_x_array):
    super()._update_model(lead, path_x_array)
    self._haze = []
    if get_theme() is None:
      return
    for i in (1, 2):
      # the line's own polygon, wider about its middle: left side out, right side back
      pts, half_width = self._lane_lines[i].projected_points, self.LANE_LINE_WIDTHS[i] * float(self._lane_line_probs[i])
      if len(pts) and half_width > 0.01:
        middle, side = (pts + pts[::-1]) / 2, (pts - pts[::-1]) / 2
        self._haze += [(i, share, middle + side * (width / half_width)) for width, share in HAZE]

  def _get_ll_color(self, prob: float, adjacent: bool, left: bool):
    if not np.isfinite(prob):
      return rl.BLANK
    theme = get_theme()
    if theme is None:
      return super()._get_ll_color(prob, adjacent, left)

    alpha = int(255 * np.clip(prob, 0.0, 0.7) * self._visible)
    if not adjacent:
      return rl.Color(theme.edge.r, theme.edge.g, theme.edge.b, alpha)
    base = self._status.color({**LANE_LINE_COLORS, UIStatus.ENGAGED: theme.lane})
    torque = self._torque_filter.x
    warning = float(np.interp(abs(torque), [0.6, 0.8], [0.0, 1.0])) if left == (torque > 0) else 0.0
    return to_warning(rl.Color(base.r, base.g, base.b, alpha), rl.Color(*ORANGE, alpha), warning)

  def _draw_lane_lines(self):
    theme = get_theme()
    if theme is not None:
      for i, share, haze in self._haze:
        color = self._get_ll_color(float(self._lane_line_probs[i]), True, i == 1)
        draw_polygon(self._rect, haze + self._draw_offset(), rl.Color(color.r, color.g, color.b, round(color.a * theme.haze * share)))
    super()._draw_lane_lines()

  def _draw_path(self):
    theme = get_theme()
    if ui_state.steering_apart and not ui_state.sm['selfdriveState'].enabled and self._path.projected_points.size:
      # its colors are for what openpilot does with the gas and brakes, which are the driver's
      draw_polygon(self._rect, self._path.projected_points + self._draw_offset(), gradient=_faded(WHITE_PATH, self._visible))
      return
    if theme is None or ui_state.has_longitudinal_control or not self._path.projected_points.size:
      super()._draw_path()
    else:
      draw_polygon(self._rect, self._path.projected_points + self._draw_offset(), gradient=_faded(path_gradient(theme), self._visible))
