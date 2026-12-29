"""openpilot's network settings for the comma 4, with a button more for Tailscale, one for the bridge, and the switch for the connection to comma."""
import threading

import raylib_nb as rl

from openpilot.astralpilot import connection
from openpilot.astralpilot.ui import bridge, tailscale
from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app

REFRESH = 0.5  # s
AFTER = 2  # of comma's buttons: Wi-Fi and cellular


class CommaToggle(BigToggle):
  def __init__(self):
    super().__init__("comma connect", toggle_callback=self._switch,
                     description="Upload drives to comma and stay linked to your comma account.\nTurning it back on only uploads new drives.")
    self._work: threading.Thread | None = None
    self.set_enabled(lambda: ui_state.is_offroad() and self._work is None)

  def _switch(self, on: bool) -> None:
    # it goes through every file of every drive
    self._work = threading.Thread(target=connection.switch, args=(ui_state.params, on), daemon=True)
    self._work.start()

  def refresh(self) -> None:
    if self._work is not None and not self._work.is_alive():
      self._work = None
    if self._work is None:
      self.set_checked(connection.is_on(ui_state.params))


class NetworkLayout(NetworkLayoutMici):
  def __init__(self):
    super().__init__()
    self._tailscale_layout, self._bridge_layout = tailscale.TailscaleLayout(), bridge.BridgeLayout()
    self._tailscale_button = BigButton("tailscale", "", tailscale.nodes_texture(64),
                                       description="Connect to this device from your phone and computers, anywhere.")
    self._bridge_button = BigButton("bridge", "", bridge.bridge_texture(64), description="Keep every drive on your own server.")
    self._tailscale_button.set_click_callback(lambda: gui_app.push_widget(self._tailscale_layout))
    self._bridge_button.set_click_callback(lambda: gui_app.push_widget(self._bridge_layout))
    self._comma_toggle = CommaToggle()
    buttons = [self._tailscale_button, self._bridge_button, self._comma_toggle]
    self._scroller.add_widgets(buttons)
    self._scroller.items[:] = self._scroller.items[:AFTER] + buttons + self._scroller.items[AFTER:-len(buttons)]
    self._next_refresh = 0.0

  def _update_state(self):
    super()._update_state()
    if rl.get_time() >= self._next_refresh:
      self._next_refresh = rl.get_time() + REFRESH
      self._tailscale_button.set_value(tailscale.summary(tailscale.get_state()))
      self._bridge_button.set_value(bridge.summary(bridge.get_state()))
      self._comma_toggle.refresh()
