"""The road's speed limit as a small sign in the top right corner of the road view. Where it comes from: openpilot/astralpilot/maps.

It looks like the ones along the road and says the same number: mph in the USA, km/h in Canada, whatever the unit of the driver's own speed is."""
import raylib_nb as rl

from openpilot.astralpilot.ui.state import state
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

NEVER, WHEN_IT_CHANGES, ALWAYS = 0, 1, 2  # SpeedLimitSign
SHOW_T = 8.0  # s
SETTLE_T = 0.7  # s a new limit has to last
GONE_T = 2.0  # s without a limit until the sign goes: some short pieces of road have none on the map
FORGET_T = 60.0  # s without a limit after which the same one counts as new

WIDTH, HEIGHT = 58, 74
MARGIN_TOP = 10
MARGIN_RIGHT = 56  # clear of the confidence ball
ALPHA = 0.92


class SpeedLimitSign:
  def __init__(self):
    self._bold, self._semi_bold = gui_app.font(FontWeight.BOLD), gui_app.font(FontWeight.SEMI_BOLD)
    self._alpha = FirstOrderFilter(0.0, 0.15, 1 / gui_app.target_fps)
    self.reset()

  def reset(self) -> None:
    self.limit = 0  # as shown
    self.kmh = False
    self._shown_since = -SHOW_T
    self._candidate = (0, False)
    self._candidate_since = 0.0
    self._known_at = 0.0
    self._last: float | None = None

  @staticmethod
  def _read() -> tuple[int, bool]:
    """The number, 0 without one, and whether it is km/h"""
    if not ui_state.received_since_started('astralpilotMap') or not ui_state.sm.alive['astralpilotMap']:
      return 0, False
    road = ui_state.sm['astralpilotMap']
    if not 0.0 < road.speedLimit < 60.0:
      return 0, False
    return round(road.speedLimit * (CV.MS_TO_KPH if road.speedLimitIsKmh else CV.MS_TO_MPH)), road.speedLimitIsKmh

  def update(self, now: float, can_draw: bool = True) -> bool:
    """Whether the sign should be there"""
    if not can_draw and self._last is not None and now - self._shown_since < SHOW_T:
      self._shown_since += now - self._last  # the time an alert hides it doesn't count
    self._last = now
    limit = self._read()
    if limit != self._candidate:
      self._candidate, self._candidate_since = limit, now
    if limit[0]:
      if limit == (self.limit, self.kmh):
        self._known_at = now
      elif now - self._candidate_since >= SETTLE_T:
        (self.limit, self.kmh), self._shown_since, self._known_at = limit, now, now
    elif now - self._known_at > FORGET_T:
      self.limit = 0

    known = self.limit > 0 and now - self._known_at < GONE_T
    mode = state.speed_limit_sign
    return known and (mode == ALWAYS or (mode == WHEN_IT_CHANGES and now - self._shown_since < SHOW_T))

  def render(self, rect: rl.Rectangle, can_draw: bool) -> None:
    alpha = self._alpha.update(float(self.update(rl.get_time(), can_draw) and can_draw))
    if alpha < 1e-2 or not self.limit:
      return

    a = int(255 * ALPHA * alpha)
    white, black = rl.Color(255, 255, 255, a), rl.Color(0, 0, 0, a)
    x, y = rect.x + rect.width - MARGIN_RIGHT - WIDTH, rect.y + MARGIN_TOP
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, WIDTH, HEIGHT), 0.18, 8, white)
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x + 3, y + 3, WIDTH - 6, HEIGHT - 6), 0.14, 8, 2, black)
    if self.kmh:
      number = (36, 19) if self.limit < 100 else (28, 23)
      lines = (("MAXIMUM", self._semi_bold, 9, 10), (str(self.limit), self._bold, *number), ("km/h", self._semi_bold, 14, 54))
    else:
      number = (36, 31) if self.limit < 100 else (28, 35)
      lines = (("SPEED", self._semi_bold, 14, 8), ("LIMIT", self._semi_bold, 14, 20), (str(self.limit), self._bold, *number))
    for text, font, size, top in lines:
      w = measure_text_cached(font, text, size).x
      rl.draw_text_ex(font, text, rl.Vector2(round(x + (WIDTH - w) / 2), y + top), size, 0, black)
