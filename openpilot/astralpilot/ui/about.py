"""What this is, what it is based on, and openpilot's license."""
import html
import os

import raylib_nb as rl

from openpilot.astralpilot.ui.star import star_texture
from openpilot.astralpilot.version import VERSION
from openpilot.common.basedir import BASEDIR
from openpilot.common.version import get_version
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.html_render import ElementType, HtmlRenderer
from openpilot.system.ui.widgets.scroller import NavRawScrollPanel, NavScroller

SOURCE = "github.com/nathanakalish/astralpilot"


def license_text() -> str:
  with open(os.path.join(BASEDIR, "LICENSE")) as f:
    return f.read().strip()


class LicensePage(NavRawScrollPanel):
  def __init__(self):
    super().__init__()
    paragraphs = "".join(f"<p>{html.escape(' '.join(p.split()))}</p>" for p in license_text().split("\n\n"))
    self._content = HtmlRenderer(text=paragraphs, text_size={ElementType.P: 30})

  def _render(self, rect: rl.Rectangle):
    height = self._content.get_total_height(int(rect.width))
    offset = round(self._scroll_panel.update(rect, height))
    self._content.render(rl.Rectangle(rect.x, rect.y + offset, rect.width, height))


class AboutLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._version_card = GreyBigButton("astralpilot", "", star_texture(64))
    license_btn = BigButton("openpilot license", "")
    license_btn.set_click_callback(lambda: gui_app.push_widget(LicensePage()))

    self._scroller.add_widgets([
      self._version_card,
      GreyBigButton("", "Astralpilot is based on openpilot by comma.ai, and is not affiliated with comma.ai."),
      GreyBigButton("based on", f"openpilot {get_version()}"),
      license_btn,
      GreyBigButton("source and help", SOURCE.replace("/", "/\n", 1)),
      GreyBigButton("map data", "© OpenStreetMap contributors,\nopenstreetmap.org/copyright"),
      GreyBigButton("", "Thank you to everyone who works on openpilot."),
    ])

  def show_event(self):
    super().show_event()
    branch, commit = ui_state.params.get("GitBranch") or "", (ui_state.params.get("GitCommit") or "")[:7]
    self._version_card.set_value(f"version {VERSION}  {commit}\n{branch}")
