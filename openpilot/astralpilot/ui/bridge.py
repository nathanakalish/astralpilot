"""The bridge in the comma 4's network settings: scan its code, and see whether it has all drives."""
import datetime
import time

import numpy as np
import raylib_nb as rl

from openpilot.astralpilot.bridge.client import parse_code
from openpilot.astralpilot.ui.star import texture_from_pixels
from openpilot.selfdrive.ui.layouts.settings.software import time_ago
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import EngagedConfirmationButton
from openpilot.selfdrive.ui.mici.layouts.settings.network.esim_ui import QRScannerDialog
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigMultiToggle, GreyBigButton
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller
import itertools

REFRESH = 0.5  # s
OF_NO_PAIRING = ("refused", "not_found", "removed")  # states that make sense without one
PAIRED = ("on", "full", "unreachable", "connecting")
CABIN_NAMES = ["off", "while parked", "always"]  # by CabinView
PAIRING_TIMEOUT = 300  # s the screen stays on


def bridge_texture(size: int) -> rl.Texture:
  """A suspension bridge: a deck, two towers, and a cable over them"""
  n = 2 * size
  yy, xx = (np.mgrid[:n, :n].astype(np.float32) + 0.5) / n
  cable = [(0.04, 0.6)] + [(0.28 + 0.44 * t, 0.24 + 0.3 * (1 - (2 * t - 1)**2)) for t in np.linspace(0, 1, 9)] + [(0.96, 0.6)]
  lines = [((0.04, 0.68), (0.96, 0.68)), ((0.28, 0.2), (0.28, 0.84)), ((0.72, 0.2), (0.72, 0.84)), *itertools.pairwise(cable)]
  distance = np.full((n, n), 1.0, dtype=np.float32)
  for (x0, y0), (x1, y1) in lines:
    along = np.clip(((xx - x0) * (x1 - x0) + (yy - y0) * (y1 - y0)) / ((x1 - x0)**2 + (y1 - y0)**2), 0.0, 1.0)
    distance = np.minimum(distance, np.hypot(xx - x0 - along * (x1 - x0), yy - y0 - along * (y1 - y0)) - 0.035)
  rgba = np.full((n, n, 4), 255, dtype=np.uint8)
  rgba[..., 3] = 230 * np.clip(0.5 - distance * n, 0.0, 1.0)
  return texture_from_pixels(rgba, size, size)


def get_state() -> dict:
  """BridgeState as bridge/link.py writes it, {"state": "off"} without a pairing and nothing to say about it"""
  if ui_state.params.get("BridgeCode") is not None:
    return {"state": "pairing"}
  paired = ui_state.params.get("BridgeLink") is not None
  state = ui_state.params.get("BridgeState")
  if isinstance(state, dict) and state.get("state") in (PAIRED if paired else OF_NO_PAIRING):  # anything else is left over, from before a restart for example
    return state
  return {"state": "connecting" if paired else "off"}


def amount(size: int) -> str:
  return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(size / 1e6, 1):.0f} MB"


def summary(state: dict) -> str:
  """In a few words, for the button in the network settings"""
  match state["state"]:
    case "on":
      return f"{amount(state['bytes'])} to go" if state.get("files") else "up to date"
    case "off":
      return "not paired"
    case "refused" | "not_found":
      return "pairing failed"
    case "unreachable":
      return "can't connect"
    case "full":
      return "bridge is full"
    case other:
      return other


def details(state: dict) -> str:
  match state["state"]:
    case "off":
      return "Automatically keep every drive on your own server."
    case "pairing":
      return "Pairing..."
    case "connecting":
      return "Connecting to your bridge..."
    case "refused":
      return "This code has expired. Get a new one from the bridge."
    case "not_found":
      return "Can't reach the bridge. Use the same network or Tailscale, then scan again."
    case "removed":
      return "This device was removed from the bridge. Scan a new code to pair it again."
    case "on" if not state.get("files"):
      return "Your bridge has every drive."
    case "on":
      waits = "\nWaiting for an unmetered connection." if ui_state.params.get_bool("NetworkMetered") else ""
      return f"{state['files']} file{'s' * (state['files'] != 1)} to go, {amount(state['bytes'])}.{waits}"
    case "full":
      return "Your bridge is out of space. Drives will stay on this device for now."
    case "unreachable":
      seen = datetime.datetime.fromtimestamp(state.get("seen", 0), datetime.UTC)
      known = 0 < seen.timestamp() < time.time_ns() / 1e9  # after a start this device's clock may be behind
      return "Can't reach your bridge." + (f"\nLast contact {time_ago(seen)}." if known else "")  # not at what time: it doesn't know its time zone
    case other:
      return other.capitalize()


class BridgeLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._state: dict = {"state": "off"}
    self._next_refresh = 0.0

    self._info = GreyBigButton("", "")
    self._scan = BigButton("scan code", "", bridge_texture(64), description="Open the bridge's web page to get a code, then hold it up to the cabin camera.")
    self._scan.set_click_callback(self._on_scan)
    self._scan.set_visible(lambda: self._state["state"] in ("off", "refused", "not_found", "removed"))
    self._scan.set_enabled(ui_state.is_offroad)
    self._unpair = EngagedConfirmationButton("unpair", "unpair", bridge_texture(64), self._on_unpair, description="Drives already on the bridge stay there.")
    self._unpair.set_visible(lambda: self._state["state"] in PAIRED)
    self._cabin = BigMultiToggle("cabin camera view", CABIN_NAMES, select_callback=self._set_cabin,
                                 description="See inside your car live from the bridge.\nThe video isn't saved.")
    note = GreyBigButton("", "Astralpilot Bridge runs on a computer or NAS at home.")
    note.set_visible(lambda: self._state["state"] == "off")
    self._scroller.add_widgets([self._info, self._scan, self._cabin, self._unpair, note])
    self._scanner: QRScannerDialog | None = None
    self._keep_awake = False

  def _on_scan(self) -> None:
    self._scanner = QRScannerDialog(self._on_code, check=parse_code, invalid="not a bridge code")
    gui_app.push_widget(self._scanner)
    self._refresh()

  def _on_code(self, text: str) -> None:
    ui_state.params.put("BridgeCode", text, block=True)  # bridge/link.py takes it from here
    self._refresh()

  def _set_cabin(self, name: str) -> None:
    ui_state.params.put("CabinView", CABIN_NAMES.index(name))

  def _on_unpair(self) -> None:
    ui_state.params.remove("BridgeLink")
    ui_state.params.remove("BridgeState")
    self._refresh()

  def _refresh(self) -> None:
    self._state = get_state()
    self._info.set_value(details(self._state))
    if self._scanner is not None and not gui_app.widget_in_stack(self._scanner):
      self._scanner = None
    self._set_keep_awake(self._scanner is not None or (self.is_visible and self._state["state"] == "pairing"))

  def _set_keep_awake(self, on: bool) -> None:
    if on != self._keep_awake:  # each call starts the time over
      self._keep_awake = on
      device.set_override_interactive_timeout(PAIRING_TIMEOUT if on else None)

  def hide_event(self):
    super().hide_event()
    self._set_keep_awake(False)

  def show_event(self):
    super().show_event()
    cabin = ui_state.params.get("CabinView", return_default=True)
    self._cabin.set_value(CABIN_NAMES[cabin if 0 <= cabin < len(CABIN_NAMES) else 0])
    self._refresh()

  def _update_state(self):
    super()._update_state()
    if rl.get_time() >= self._next_refresh:
      self._next_refresh = rl.get_time() + REFRESH
      self._refresh()
