"""The maps in the settings: what is on the device, and which states to keep there for drives without a signal."""
import time

from openpilot.astralpilot.maps.choice import choose, chosen_regions, map_state, region_name, what_goes_on
from openpilot.astralpilot.maps.files import WHOLE
from openpilot.astralpilot.ui.bridge import amount
from openpilot.astralpilot.ui.star import star_texture
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

REFRESH = 0.5  # s


def summary(state: dict, regions: list[str], cellular: bool) -> str:
  """In a few words, for the button"""
  if not regions:
    return "around the car"
  if not state:
    return "loading"
  match what_goes_on(state, cellular):
    case "all":
      return region_name(WHOLE if WHOLE in regions else regions[0]).lower() if WHOLE in regions or len(regions) == 1 else f"{len(regions)} states"
    case "loading":
      return f"{100 * state['here'] // max(state['size'], 1)}% loaded"
    case "cellular":
      return "waits for wi-fi"
    case "full":
      return "no space left"
    case _:
      return "no connection"


def details(state: dict, regions: list[str], cellular: bool, trouble: str = "") -> str:
  """trouble: why there is no state"""
  if not state:
    return "The list of states needs a connection." if trouble else "Loading the list..."
  if not regions:
    return "Choose states to load before a long drive."
  loaded = f"{amount(state['here'])} of {amount(state['size'])}"
  match what_goes_on(state, cellular):
    case "all":
      return f"All of it is here, {amount(state['size'])}."
    case "loading":
      return f"Loading: {loaded}."
    case "cellular":
      return f"{loaded}. The rest waits for Wi-Fi."
    case "full":
      return f"{loaded}. No space left."
    case _:
      return f"{loaded}. Waits for a connection."


class RegionToggle(BigToggle):
  """With room for the switch next to the name"""
  def _get_label_font_size(self):
    return 36

  def _title_width_hint(self) -> int:
    return super()._title_width_hint() - 60


class MapsLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._state: dict = {}
    self._next_refresh = 0.0
    self._info = GreyBigButton("maps", "")
    self._cellular = BigButton("use cellular now", "")
    self._cellular.set_click_callback(self._ask_cellular)
    self._cellular.set_enabled(self._waits_for_wifi)  # always there: the states behind it must not move under a finger
    self._scroller.add_widgets([self._info, self._cellular])
    self._toggles: dict[str, RegionToggle] = {}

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

  def _add_toggles(self) -> None:
    """Once the list is there: what is chosen first, the rest by name"""
    chosen = chosen_regions(ui_state.params)
    regions = [WHOLE, *sorted(self._state["sizes"], key=lambda r: (r not in chosen, r))]
    for region in regions:
      size = self._state["whole"] if region == WHOLE else self._state["sizes"][region]
      self._toggles[region] = RegionToggle(region_name(region).lower(), amount(size), toggle_callback=lambda on, r=region: self._toggle(r, on))
    self._scroller.add_widgets(list(self._toggles.values()))

  def _refresh(self) -> None:
    self._next_refresh = time.monotonic() + REFRESH
    self._state = map_state(ui_state.params)
    if not self._toggles and self._state.get("sizes"):
      self._add_toggles()
    chosen = chosen_regions(ui_state.params)
    told = ui_state.params.get("MapState")
    self._info.set_value(details(self._state, chosen, self._cellular_allowed(), str(told.get("trouble", "")) if isinstance(told, dict) else ""))
    self._cellular.set_value(f"{amount(self._state['size'] - self._state['here'])} to go" if self._waits_for_wifi() else "not needed now")
    for region, toggle in self._toggles.items():
      toggle.set_checked(region in chosen or WHOLE in chosen)
      toggle.set_enabled(region == WHOLE or WHOLE not in chosen)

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
