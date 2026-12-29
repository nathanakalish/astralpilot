"""Astralpilot's settings for the UI, read again five times a second by UIState.update_params."""
from openpilot.astralpilot import connection
from openpilot.common.params import Params


class State:
  def __init__(self):
    self.screen_theme = 1
    self.road_view_color = True
    self.path_colors = True
    self.speed_limit_sign = 0
    self.street_name = False
    self.comma_connection = True

  def update(self, params: Params) -> None:
    self.screen_theme = params.get("ScreenTheme", return_default=True)
    self.road_view_color = bool(params.get("RoadViewColor", return_default=True))
    self.path_colors = bool(params.get("PathColors", return_default=True))
    self.speed_limit_sign = params.get("SpeedLimitSign", return_default=True)
    self.street_name = params.get_bool("StreetName")
    self.comma_connection = connection.is_on(params)


state = State()
