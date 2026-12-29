"""The comma 4's settings, with Astralpilot's own page and the About page at the end."""
from openpilot.astralpilot.ui.about import AboutLayout
from openpilot.astralpilot.ui.maps import MapsButton
from openpilot.astralpilot.ui.star import star_texture
from openpilot.astralpilot.ui.state import state
from openpilot.selfdrive.ui.mici.layouts.settings import settings
from openpilot.selfdrive.ui.mici.layouts.settings.settings import SettingsBigButton
from openpilot.selfdrive.ui.mici.widgets.button import BigMultiToggle, BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

THEME_NAMES = ["standard", "pleiades"]  # by ScreenTheme
SIGN_NAMES = ["never", "when it changes", "always"]  # by SpeedLimitSign


class AstralpilotLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._theme = BigMultiToggle("theme", THEME_NAMES, select_callback=self._set_theme,
                                 description="Pleiades adds a star cluster to the home screen and replaces green with its own color while driving.\n" +
                                             "Orange and red mean the same in both.")
    self._color_road = BigParamControl("road in color", "RoadViewColor", description="Keep the camera view in color while Astralpilot is driving.")
    self._path_colors = BigParamControl("path colors", "PathColors",
                                        description="Amber when Astralpilot plans to slow down, red when it brakes hard or for a stop.")
    self._path_colors.set_visible(lambda: ui_state.has_longitudinal_control)
    self._sign = BigMultiToggle("speed limit sign", SIGN_NAMES, select_callback=self._set_sign,
                                description="Show the speed limit of the road you're on, from OpenStreetMap. USA and Canada only.\n" +
                                            "Downloads the map for your area, a few megabytes a month.")
    self._street = BigParamControl("street name", "StreetName",
                                   description="Briefly show the street name when it changes, from OpenStreetMap. USA and Canada only.\n" +
                                               "Downloads the map for your area, a few megabytes a month.")
    self._scroller.add_widgets([self._theme, self._color_road, self._path_colors, self._sign, self._street, MapsButton()])

  def _set_theme(self, name: str):
    ui_state.params.put("ScreenTheme", THEME_NAMES.index(name))
    state.screen_theme = THEME_NAMES.index(name)

  def _set_sign(self, name: str):
    ui_state.params.put("SpeedLimitSign", SIGN_NAMES.index(name))
    state.speed_limit_sign = SIGN_NAMES.index(name)

  def show_event(self):
    super().show_event()
    state.update(ui_state.params)
    self._theme.set_value(THEME_NAMES[state.screen_theme if 0 <= state.screen_theme < len(THEME_NAMES) else 1])
    self._color_road.set_checked(state.road_view_color)
    self._path_colors.set_checked(state.path_colors)
    self._street.set_checked(state.street_name)
    self._sign.set_value(SIGN_NAMES[state.speed_limit_sign if 0 <= state.speed_limit_sign < len(SIGN_NAMES) else 0])


class SettingsLayout(settings.SettingsLayout):
  def __init__(self):
    super().__init__()
    self._own_panel, self._about_panel = AstralpilotLayout(), AboutLayout()
    buttons = []
    for name, panel in (("astralpilot", self._own_panel), ("about", self._about_panel)):
      button = SettingsBigButton(name, "", star_texture(64))
      button.set_click_callback(lambda p=panel: gui_app.push_widget(p))
      buttons.append(button)
    self._scroller.add_widgets(buttons)
