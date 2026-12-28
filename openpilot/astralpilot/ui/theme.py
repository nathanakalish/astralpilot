"""The comma 4's look. ScreenTheme: 0 is openpilot's, 1 is Pleiades.

A theme only takes the place of colors that say "on, and all is well": green, and white lines. Amber, orange and red mean the same in every theme.
"""
from dataclasses import dataclass

import numpy as np
import raylib_nb as rl

from openpilot.astralpilot.ui.shade import shade
from openpilot.astralpilot.ui.state import state
from openpilot.selfdrive.ui.mici.onroad.status import lerp_color
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.polygon import Gradient

STANDARD, PLEIADES = 0, 1
ORANGE, YELLOW = (255, 115, 0), (255, 200, 0)


@dataclass(frozen=True)
class Theme:
  engaged: rl.Color  # the wheel
  lane: rl.Color
  haze: float  # opacity of the glow along the lane lines
  edge: rl.Color  # the other lines
  path_near: tuple[int, int, int]
  path_far: tuple[int, int, int]
  ball: tuple[rl.Color, rl.Color]  # top and bottom, while confident
  title: tuple[rl.Color, rl.Color]  # left and right
  text: rl.Color  # what is gray on the home screen


def _shaded(r: int, g: int, b: int) -> rl.Color:
  return rl.Color(*shade((r, g, b)), 255)


THEMES = {
  # the blues of the star cluster, all turned by shade.PURPLE
  PLEIADES: Theme(engaged=_shaded(88, 199, 255), lane=_shaded(98, 204, 255), haze=0.2, edge=_shaded(190, 226, 255),
                  path_near=shade((47, 141, 255)), path_far=shade((155, 225, 255)), ball=(_shaded(200, 241, 255), _shaded(58, 162, 255)),
                  title=(rl.Color(255, 255, 255, 255), _shaded(127, 201, 255)), text=_shaded(158, 172, 196)),
}


def get_theme() -> Theme | None:
  """None for the standard look."""
  return None if gui_app.big_ui() else THEMES.get(state.screen_theme)


def to_warning(color: rl.Color, warning: rl.Color, f: float) -> rl.Color:
  """From a theme's color to orange or yellow over white: straight there blue turns green or gray, and purple pink."""
  white = rl.Color(255, 255, 255, warning.a)
  return lerp_color(color, white, max(f, 0.0) / 0.25) if f < 0.25 else lerp_color(white, warning, min((f - 0.25) / 0.75, 1.0))


def engaged_color(standard: rl.Color) -> rl.Color:
  theme = get_theme()
  return theme.engaged if theme else standard


def draw_wheel_glow(x: float, y: float, color: rl.Color, strength: float) -> None:
  if get_theme() is not None and strength > 0.01:
    rl.draw_circle_gradient(rl.Vector2(x, y), 36, rl.Color(color.r, color.g, color.b, round(90 * min(strength, 1.0))), rl.Color(color.r, color.g, color.b, 0))


def ball_colors(standard: tuple[rl.Color, rl.Color]) -> tuple[rl.Color, rl.Color]:
  theme = get_theme()
  return theme.ball if theme else standard


def torque_bar_colors(theme: Theme, torque: float, engaged: float, alpha: float) -> tuple[rl.Color, rl.Color]:
  """Start and end of the bar: the lane color, orange to yellow near the limit, and white while not engaged"""
  normal = rl.Color(theme.lane.r, theme.lane.g, theme.lane.b, round(255 * 0.9 * alpha))
  dimmed = rl.Color(255, 255, 255, round(255 * 0.35 * alpha))
  near_limit = min(max(0.0, abs(torque) - 0.75) * 4, 1.0)
  start, end = (lerp_color(dimmed, to_warning(normal, rl.Color(*c, round(255 * alpha)), near_limit), engaged) for c in (ORANGE, YELLOW))
  return start, end


def path_gradient(theme: Theme) -> Gradient:
  """The path while the car's own cruise control sets the speed"""
  return Gradient(start=(0.0, 1.0), end=(0.0, 0.0), colors=[rl.Color(*theme.path_near, 102), rl.Color(*theme.path_far, 89), rl.Color(*theme.path_far, 0)],
                  stops=[0.0, 0.5, 1.0])


def mix(colors: tuple[rl.Color, rl.Color], f: float) -> rl.Color:
  return lerp_color(*colors, float(np.clip(f, 0.0, 1.0)))
