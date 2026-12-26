"""The name on the home screen: Audiowide, a free font (assets/Audiowide-OFL.txt), from one color to the other along its letters in a theme."""
from importlib.resources import as_file, files

import raylib_nb as rl

from openpilot.astralpilot.ui.theme import get_theme, mix
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

TEXT = "astralpilot"


class Title(Widget):
  font_size = 88

  def __init__(self):
    super().__init__()
    self._font = self._load_font()
    self._x = [measure_text_cached(self._font, TEXT[:i], self.font_size).x if i else 0.0 for i in range(len(TEXT) + 1)]
    self.set_rect(rl.Rectangle(0, 0, self._x[-1], self.font_size))

  @classmethod
  def _load_font(cls) -> rl.Font:
    letters = sorted({ord(c) for c in TEXT})
    with as_file(files("openpilot.astralpilot") / "assets" / "Audiowide-Regular.ttf") as path:
      font = rl.load_font_ex(path.as_posix(), round(2 * cls.font_size * max(gui_app._scale, 1.0)), letters, len(letters))
    rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    return font

  def _render(self, rect: rl.Rectangle):
    theme = get_theme()
    y = rect.y + 6  # its letters end where the version line begins
    for i, letter in enumerate(TEXT):
      color = mix(theme.title, i / (len(TEXT) - 1)) if theme else rl.WHITE
      rl.draw_text_ex(self._font, letter, rl.Vector2(rect.x + self._x[i], y), self.font_size, 0, color)
