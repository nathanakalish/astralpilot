"""Tailscale in the comma 4's network settings: the switch, the code to sign in with, and what it is connected as."""
import datetime

import numpy as np
import raylib_nb as rl

from openpilot.astralpilot.ui.star import texture_from_pixels
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import EngagedConfirmationButton
from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import NavScroller

REFRESH = 0.5  # s
INFO_WIDTH, INFO_WIDTH_BY_CODE = 476, 292  # px
EDGE = 20  # px: the page's edges are in shadow
SIGN_IN_TIMEOUT = 300  # s the screen stays on for the download and the sign-in on the phone


def nodes_texture(size: int) -> rl.Texture:
  """Three devices, each connected to the others"""
  n = 2 * size
  yy, xx = (np.mgrid[:n, :n].astype(np.float32) + 0.5) / n
  points = ((0.5, 0.2), (0.17, 0.78), (0.83, 0.78))
  distance = np.full((n, n), 1.0, dtype=np.float32)
  for i, (x0, y0) in enumerate(points):
    x1, y1 = points[(i + 1) % 3]
    along = np.clip(((xx - x0) * (x1 - x0) + (yy - y0) * (y1 - y0)) / ((x1 - x0)**2 + (y1 - y0)**2), 0.0, 1.0)
    line = np.hypot(xx - x0 - along * (x1 - x0), yy - y0 - along * (y1 - y0)) - 0.035
    distance = np.minimum(distance, np.minimum(line, np.hypot(xx - x0, yy - y0) - 0.15))
  rgba = np.full((n, n, 4), 255, dtype=np.uint8)
  rgba[..., 3] = 230 * np.clip(0.5 - distance * n, 0.0, 1.0)
  return texture_from_pixels(rgba, size, size)


def get_state() -> dict:
  """TailscaleState as tailscale/daemon.py writes it, {"state": "off"} while it is switched off"""
  if not ui_state.params.get_bool("TailscaleEnabled"):
    return {"state": "off"}
  state = ui_state.params.get("TailscaleState")
  return state if isinstance(state, dict) and "state" in state else {"state": "starting"}


def summary(state: dict) -> str:
  """In a few words, for the button in the network settings"""
  match state["state"]:
    case "on":
      return state.get("ip") or "connected" if state.get("online", True) else "no internet"
    case "downloading":
      return f"downloading {state.get('progress', 0)}%"
    case "waiting":
      return "waiting for internet"
    case "sign_in":
      return "sign in to connect"
    case "approval":
      return "waiting for approval"
    case "error":
      return state.get("error") or "error"
    case other:
      return other


def details(state: dict) -> str:
  match state["state"]:
    case "on":
      lines = [f"Connected as {state.get('name', '').split('.')[0] or 'this device'}", state.get("ip", "")]
      if not state.get("online", True):
        lines.append("No internet right now")
      elif expires := state.get("expires"):
        lines.append(f"Sign in again by {datetime.date.fromisoformat(expires):%b %-d, %Y}")
      return "\n".join(lines)
    case "sign_in":
      return "Scan this with your phone, and sign in to Tailscale." if state.get("url") else "Getting a code..."
    case "approval":
      return "Approve this device in Tailscale's admin console."
    case "stopped":
      return "Tailscale was told to disconnect on this device."
    case "error":
      return f"Tailscale: {state.get('error', 'error')}.\nTrying again soon."
    case "off":
      return "Reach this device from your own phone and computers, wherever they are."
    case _:
      return summary(state).capitalize() + "..."


class SignInCode(Widget):
  """The sign-in link as a QR code; it changes now and then"""
  SIZE = 200

  def __init__(self):
    super().__init__()
    self.url = ""
    self._qr: QR | None = None
    self.set_rect(rl.Rectangle(0, 0, self.SIZE, self.SIZE))

  def set_url(self, url: str) -> None:
    if url != self.url:
      self.url, self._qr = url, QR(url, self.SIZE) if url else None

  def _render(self, rect: rl.Rectangle):
    if self._qr is not None:
      self._qr.render(rect)


class TailscaleLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._state: dict = {"state": "off"}
    self._next_refresh = 0.0

    self._toggle = BigParamControl("tailscale", "TailscaleEnabled",
                                   description="Tailscale is a private network for your own devices. It is free for personal use.\n" +
                                               "SSH and ADB have their own switches in the developer settings.")
    self._code = SignInCode()
    self._code.set_visible(lambda: bool(self._state.get("url")))
    self._info = GreyBigButton("", "")
    self._sign_out = EngagedConfirmationButton("sign out", "sign out", nodes_texture(64), lambda: ui_state.params.put_bool("TailscaleSignOut", True),
                                               description="Take this device off your tailnet.")
    self._sign_out.set_visible(lambda: self._state["state"] in ("on", "approval", "stopped"))
    note = GreyBigButton("", "This device can reach your others too. Lost or sold? Remove it in Tailscale's admin console.")
    note.set_visible(lambda: self._state["state"] in ("off", "sign_in", "on"))
    self._scroller.add_widgets([self._toggle, self._code, self._info, self._sign_out, note])
    self._keep_awake = False

  def _refresh(self) -> None:
    self._state = get_state()
    had_code, has_code = bool(self._code.url), bool(self._state.get("url"))
    self._code.set_url(self._state.get("url") or "")
    self._info.rect.width = INFO_WIDTH_BY_CODE if has_code else INFO_WIDTH
    self._info.set_value(details(self._state))
    if has_code and not had_code and self.is_visible:  # the code and what to do with it fill the screen
      self._scroller._layout()
      self._scroller.scroll_to(self._code.rect.x - self.rect.x - EDGE, smooth=True)
    self._set_keep_awake(self.is_visible and self._state["state"] not in ("off", "on", "error"))

  def _set_keep_awake(self, on: bool) -> None:
    if on != self._keep_awake:  # each call starts the time over
      self._keep_awake = on
      device.set_override_interactive_timeout(SIGN_IN_TIMEOUT if on else None)

  def show_event(self):
    super().show_event()
    self._toggle.refresh()
    self._code.set_url("")  # to bring it into view again
    self._refresh()

  def hide_event(self):
    super().hide_event()
    self._set_keep_awake(False)

  def _update_state(self):
    super()._update_state()
    if rl.get_time() >= self._next_refresh:
      self._next_refresh = rl.get_time() + REFRESH
      self._refresh()


class NetworkLayout(NetworkLayoutMici):
  """openpilot's network settings with one button more"""
  def __init__(self):
    super().__init__()
    self._tailscale_layout = TailscaleLayout()
    self._tailscale_button = BigButton("tailscale", "", nodes_texture(64),
                                       description="Reach this device from your own phone and computers, wherever they are.")
    self._tailscale_button.set_click_callback(lambda: gui_app.push_widget(self._tailscale_layout))
    self._scroller.add_widget(self._tailscale_button)
    self._scroller.items.insert(2, self._scroller.items.pop())  # after Wi-Fi and cellular
    self._tailscale_refresh = 0.0

  def _update_state(self):
    super()._update_state()
    if rl.get_time() >= self._tailscale_refresh:
      self._tailscale_refresh = rl.get_time() + REFRESH
      self._tailscale_button.set_value(summary(get_state()))
