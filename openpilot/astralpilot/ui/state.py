"""Astralpilot's settings for the UI, read again five times a second by UIState.update_params."""
from openpilot.common.params import Params


class State:
  def __init__(self):
    self.screen_theme = 1
    self.road_view_color = True

  def update(self, params: Params) -> None:
    self.screen_theme = params.get("ScreenTheme", return_default=True)
    self.road_view_color = bool(params.get("RoadViewColor", return_default=True))


state = State()
