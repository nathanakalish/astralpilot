"""openpilot's network settings for the comma 4, with a button more for Tailscale and one for the bridge."""
import raylib_nb as rl

from openpilot.astralpilot.ui import bridge, tailscale
from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.system.ui.lib.application import gui_app

REFRESH = 0.5  # s
AFTER = 2  # of comma's buttons: Wi-Fi and cellular


class NetworkLayout(NetworkLayoutMici):
  def __init__(self):
    super().__init__()
    self._tailscale_layout, self._bridge_layout = tailscale.TailscaleLayout(), bridge.BridgeLayout()
    self._tailscale_button = BigButton("tailscale", "", tailscale.nodes_texture(64),
                                       description="Reach this device from your own phone and computers, wherever they are.")
    self._bridge_button = BigButton("bridge", "", bridge.bridge_texture(64), description="Keep every drive on a server of your own.")
    self._tailscale_button.set_click_callback(lambda: gui_app.push_widget(self._tailscale_layout))
    self._bridge_button.set_click_callback(lambda: gui_app.push_widget(self._bridge_layout))
    buttons = [self._tailscale_button, self._bridge_button]
    self._scroller.add_widgets(buttons)
    self._scroller.items[:] = self._scroller.items[:AFTER] + buttons + self._scroller.items[AFTER:-len(buttons)]
    self._next_refresh = 0.0

  def _update_state(self):
    super()._update_state()
    if rl.get_time() >= self._next_refresh:
      self._next_refresh = rl.get_time() + REFRESH
      self._tailscale_button.set_value(tailscale.summary(tailscale.get_state()))
      self._bridge_button.set_value(bridge.summary(bridge.get_state()))
