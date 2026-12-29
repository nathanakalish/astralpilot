"""The maps in the settings: what is on the device, and which states and provinces to keep there for drives without a signal."""
import time
from collections.abc import Callable

from openpilot.astralpilot.maps.choice import NAMES, choose, chosen_regions, map_state, region_name, what_goes_on
from openpilot.astralpilot.maps.files import COUNTRIES, USA
from openpilot.astralpilot.ui.bridge import amount
from openpilot.astralpilot.ui.star import star_texture
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

REFRESH = 0.5  # s


def named(state: dict, regions: list[str]) -> str:
  """What was chosen, without what is part of something larger that was chosen as well"""
  whole = [c for c in state["countries"] if c in regions]
  left = [*whole, *(r for r in regions if r not in COUNTRIES and not any(r in state["countries"][c]["sizes"] for c in whole))]
  return " and ".join(region_name(r).lower() for r in left) if len(left) == 1 or left == whole else f"{len(left)} regions"


def summary(state: dict, regions: list[str], cellular: bool) -> str:
  """In a few words, for the button"""
  if not regions:
    return "around the car"
  if not state:
    return "loading"
  match what_goes_on(state, cellular):
    case "all":
      return named(state, regions)
    case "loading":
      return f"{100 * state['here'] // max(state['size'], 1)}% downloaded"
    case "cellular":
      return "waiting for wi-fi"
    case "full":
      return "out of space"
    case _:
      return "no connection"


def details(state: dict, regions: list[str], cellular: bool, trouble: str = "") -> str:
  """trouble: why there is no state"""
  if not state:
    return "Connect to the internet to see the list of maps." if trouble else "Loading the list..."
  if not regions:
    return "Download more before a long drive."
  loaded = f"{amount(state['here'])} of {amount(state['size'])}"
  match what_goes_on(state, cellular):
    case "all":
      return f"Downloaded, {amount(state['size'])}."
    case "loading":
      return f"Downloading: {loaded}."
    case "cellular":
      return f"{loaded}. Waiting for Wi-Fi for the rest."
    case "full":
      return f"{loaded}. Out of space."
    case _:
      return f"{loaded}. Waiting for a connection."


class RegionToggle(BigToggle):
  """With room for the switch next to the name"""
  def _get_label_font_size(self):
    return 36

  def _title_width_hint(self) -> int:
    return super()._title_width_hint() - 60


class CountryLayout(NavScroller):
  """All of a country, and each part of it"""
  def __init__(self, country: str, part: dict, toggle: Callable[[str, bool], None]):
    super().__init__()
    self.country = country
    chosen = chosen_regions(ui_state.params)
    # what is chosen first, the rest by name
    sizes = {country: part["size"], **{r: part["sizes"][r] for r in sorted(part["sizes"], key=lambda r: (r not in chosen, r))}}
    self.toggles = {r: RegionToggle(region_name(r).lower(), amount(size), toggle_callback=lambda on, r=r: toggle(r, on)) for r, size in sizes.items()}
    self._scroller.add_widgets(list(self.toggles.values()))

  def refresh(self, chosen: list[str]) -> str:
    """What is chosen of it"""
    for region, toggle in self.toggles.items():
      toggle.set_checked(region in chosen or self.country in chosen)
      toggle.set_enabled(region == self.country or self.country not in chosen)
    of_it = [r for r in chosen if r in self.toggles]
    if self.country in of_it:
      return "all of it"
    return region_name(of_it[0]).lower() if len(of_it) == 1 else f"{len(of_it)} regions" if of_it else ""


class MapsLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._state: dict = {}
    self._next_refresh = 0.0
    self._info = GreyBigButton("maps", "")
    self._cellular = BigButton("use cellular now", "")
    self._cellular.set_click_callback(self._ask_cellular)
    self._cellular.set_enabled(self._waits_for_wifi)  # always there: what is behind it must not move under a finger
    self._scroller.add_widgets([self._info, self._cellular])
    self._countries: dict[str, tuple[BigButton, CountryLayout]] = {}

  def _cellular_allowed(self) -> bool:
    return ui_state.params.get_bool("MapsOverCellular")

  def _waits_for_wifi(self) -> bool:
    return bool(chosen_regions(ui_state.params)) and what_goes_on(self._state, self._cellular_allowed()) == "cellular"

  def _ask_cellular(self) -> None:
    missing = amount(self._state["size"] - self._state["here"])
    gui_app.push_widget(BigConfirmationDialog(f"slide to use\n{missing} of cellular", star_texture(64), self._use_cellular))

  def _use_cellular(self) -> None:
    ui_state.params.put_bool("MapsOverCellular", True)
    self._refresh()

  def _toggle(self, region: str, on: bool) -> None:
    now = [r for r in chosen_regions(ui_state.params) if r != region]
    # leave to use cellular was for what had been chosen before
    choose(ui_state.params, [*now, region] if on else now, cellular=False if on else None)
    self._refresh()

  def _add_countries(self) -> None:
    """The ones that aren't there yet: the list comes later, and a newer one may know more"""
    for country, part in self._state.get("countries", {}).items():
      if country not in self._countries:
        button, page = BigButton(NAMES[country] if country == USA else NAMES[country].lower(), ""), CountryLayout(country, part, self._toggle)
        button.set_click_callback(lambda page=page: gui_app.push_widget(page))
        self._countries[country] = button, page
        self._scroller.add_widgets([button])

  def _refresh(self) -> None:
    self._next_refresh = time.monotonic() + REFRESH
    self._state = map_state(ui_state.params)
    self._add_countries()
    chosen = chosen_regions(ui_state.params)
    told = ui_state.params.get("MapState")
    self._info.set_value(details(self._state, chosen, self._cellular_allowed(), str(told.get("trouble", "")) if isinstance(told, dict) else ""))
    self._cellular.set_value(f"{amount(self._state['size'] - self._state['here'])} to go" if self._waits_for_wifi() else "not needed now")
    for country, (button, page) in self._countries.items():
      button.set_value(page.refresh(chosen) or amount(self._state["countries"][country]["size"]) if country in self._state.get("countries", {}) else "")

  def _update_state(self):
    super()._update_state()
    if time.monotonic() >= self._next_refresh:
      self._refresh()

  def show_event(self):
    super().show_event()
    self._refresh()


class MapsButton(BigButton):
  def __init__(self):
    super().__init__("maps", "")
    self._page = MapsLayout()
    self._next_refresh = 0.0
    self.set_click_callback(lambda: gui_app.push_widget(self._page))

  def _render(self, _):
    if time.monotonic() >= self._next_refresh:
      self._next_refresh = time.monotonic() + REFRESH
      chosen = chosen_regions(ui_state.params)
      self.set_value(summary(map_state(ui_state.params) if chosen else {}, chosen, ui_state.params.get_bool("MapsOverCellular")))
    super()._render(_)
