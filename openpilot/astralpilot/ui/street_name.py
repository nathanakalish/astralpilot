"""The name of the street at the top of the road view, for a moment when it changes. Everything else there goes first: it is only for when there is room.
The speed limit sign has a place of its own next to it (speed_limit.py). Where the name comes from: openpilot/astralpilot/maps."""
import re
import unicodedata

import raylib_nb as rl

from openpilot.astralpilot.ui import speed_limit
from openpilot.astralpilot.ui.state import state
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

SHOW_T = speed_limit.SHOW_T  # s: both often change together
# A new name has to last this long, and the car has to have driven this far on it: in an intersection it is for a moment on the street it crosses, longer the
# slower it goes, and in a roundabout on whatever that is called
SETTLE_T = 2.5  # s
SETTLED = 45.0  # m
FORGET_T = 60.0  # s without a name after which the same one counts as new

MARGIN_LEFT, MARGIN_TOP = 17, 12
GAP = 14  # px to the sign
SIZES = (44, 38, 32)  # px, the largest that fits
MIN_WIDTH = 160  # px. Next to the navigation there is no room

# as on the signs. Only at the end of a name, or in front of it for the directions: there is a Street Road, and a North Avenue
SHORT = {"Avenue": "Ave", "Boulevard": "Blvd", "Circle": "Cir", "Court": "Ct", "Crescent": "Cres", "Drive": "Dr", "Expressway": "Expy", "Freeway": "Fwy",
         "Highway": "Hwy", "Lane": "Ln", "Parkway": "Pkwy", "Place": "Pl", "Road": "Rd", "Square": "Sq", "Street": "St", "Terrace": "Ter", "Trail": "Trl",
         "Turnpike": "Tpke"}
WAYS = {"North": "N", "South": "S", "East": "E", "West": "W", "Northeast": "NE", "Northwest": "NW", "Southeast": "SE", "Southwest": "SW"}
# in a French name the kind of street comes first, and what is at its end is its name: Rue Court, Rue de la Place
FRENCH = ("Allée", "Chemin", "Montée", "Promenade", "Rang", "Rue")
FRENCH_BEFORE = ("de", "du", "des", "la")
LIGATURES = {"Œ": "Oe", "œ": "oe", "Æ": "Ae", "æ": "ae"}  # what no decomposition takes apart


def shorten(name: str) -> str:
  """Northeast 45th Street -> NE 45th St"""
  words = name.split()
  after = words.pop() if len(words) > 2 and words[-1] in WAYS else None  # 1st Avenue South
  before = words.pop(0) if len(words) > 2 and words[0] in WAYS else None
  if len(words) > 1 and words[-1] in SHORT and words[-2] not in (FRENCH_BEFORE if len(words) > 2 else FRENCH):
    words[-1] = SHORT[words[-1]]
  return " ".join([*([WAYS[before]] if before else []), *words, *([WAYS[after]] if after else [])])


def same_street(a: str, b: str) -> bool:
  """Whoever draws the map leaves out the direction of some pieces: Highway 80 NE, Highway 80"""
  def bare(name: str) -> str:
    words = name.split()
    if len(words) > 2 and words[-1] in WAYS.values():
      words.pop()
    elif len(words) > 2 and words[0] in WAYS.values():
      words.pop(0)
    return " ".join(words)
  return a == b or a == bare(b) or bare(a) == b


def readable(name: str) -> str:
  """In letters the screen has: it would show a question mark for each of the others. Kūhiō Highway -> Kuhio Highway"""
  name = re.sub("[ʻʼ‘’]", "'", name)
  for letter, two in LIGATURES.items():
    if letter not in gui_app.font_chars:
      name = name.replace(letter, two)
  return "".join(c if c in gui_app.font_chars else "".join(p for p in unicodedata.normalize("NFKD", c) if p in gui_app.font_chars) for c in name)


class StreetName:
  def __init__(self):
    self._font = gui_app.font(FontWeight.SEMI_BOLD)
    self._alpha = FirstOrderFilter(0.0, 0.15, 1 / gui_app.target_fps)
    self.reset()

  def reset(self) -> None:
    self.name = ""  # as shown
    self._shown_since = -SHOW_T
    self._candidate = ""
    self._candidate_since = self._candidate_at = 0.0
    self._driven = 0.0  # m on it
    self._known_at = 0.0
    self._last: float | None = None

  @staticmethod
  def _read() -> str:
    if not ui_state.received_since_started('astralpilotMap') or not ui_state.sm.alive['astralpilotMap']:
      return ""
    return shorten(readable(ui_state.sm['astralpilotMap'].roadName[:80]))

  def update(self, now: float, can_draw: bool = True) -> bool:
    """Whether it should be there"""
    if not can_draw and self._last is not None and now - self._shown_since < SHOW_T:
      self._shown_since += now - self._last  # the time something hides it doesn't count
    dt, self._last = min(now - self._last, 1.0) if self._last is not None else 0.0, now
    name = self._read()
    if (name and not same_street(name, self._candidate)) or now - self._candidate_at > speed_limit.GONE_T:  # shorter pieces without one don't count
      self._candidate, self._candidate_since, self._driven = name, now, 0.0
    self._driven += ui_state.sm['carState'].vEgo * dt
    if name:
      self._candidate_at = now
      if self.name and same_street(name, self.name):
        self._known_at = now
      elif now - self._candidate_since >= SETTLE_T and self._driven >= SETTLED:
        self.name, self._shown_since, self._known_at = name, now, now
    elif now - self._known_at > FORGET_T:
      self.name = ""
    return state.street_name and self.name != "" and now - self._shown_since < SHOW_T and now - self._known_at < speed_limit.GONE_T

  def fit(self, width: float) -> tuple[str, int]:
    """The text and its size"""
    for size in SIZES:
      if measure_text_cached(self._font, self.name, size).x <= width:
        return self.name, size
    text = self.name
    while text and measure_text_cached(self._font, text + "...", SIZES[-1]).x > width:
      text = text[:-1].rstrip()
    return text + "...", SIZES[-1]

  def render(self, rect: rl.Rectangle, can_draw: bool, draw_text) -> None:
    """draw_text: the road view's own, with the shadow that makes it readable over the picture"""
    width = rect.width - MARGIN_LEFT - speed_limit.MARGIN_RIGHT - speed_limit.WIDTH - GAP
    can_draw = can_draw and width >= MIN_WIDTH
    alpha = self._alpha.update(float(self.update(rl.get_time(), can_draw) and can_draw))
    if not can_draw or alpha < 1e-2 or not self.name:  # what hides it takes its place at once
      return
    text, size = self.fit(width)
    draw_text(self._font, text, rl.Vector2(rect.x + MARGIN_LEFT, rect.y + MARGIN_TOP), size, alpha, rect)
