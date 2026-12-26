"""The comma 4's home screen: openpilot's, with our name, version and sky."""
import raylib_nb as rl

from openpilot.astralpilot.ui.sky import Sky
from openpilot.astralpilot.ui.theme import get_theme
from openpilot.astralpilot.ui.title import Title
from openpilot.astralpilot.version import VERSION
from openpilot.selfdrive.ui.mici.layouts.home import MiciHomeLayout
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.widgets.label import UnifiedLabel


class HomeLayout(MiciHomeLayout):
  def __init__(self):
    super().__init__()
    self._openpilot_label = Title()
    self._branch_label = UnifiedLabel("", font_size=36, text_color=rl.GRAY, font_weight=FontWeight.ROMAN, wrap_text=False)
    self._sky: Sky | None = None

  def _get_version_text(self) -> tuple[str, str, str, str]:
    return VERSION, ui_state.params.get("GitBranch") or "", "", ""  # the commit is on the About page

  def _render(self, _):
    theme = get_theme()
    if theme is None:
      if self._sky is not None:
        self._sky.close()
        self._sky = None
    else:
      self._sky = self._sky or Sky()
      self._sky.draw(self.rect)
    self._branch_label.set_text_color(theme.text if theme else rl.GRAY)
    super()._render(_)

  def _fade_in(self, rect: rl.Rectangle, progress: float):
    if self._sky is None:
      MiciHomeLayout._fade_in(rect, progress)
    elif progress < 1.0:
      self._sky.cover(self.rect, rect, 1.0 - progress)
