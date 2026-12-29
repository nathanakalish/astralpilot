"""Going back to the version from before the last update, at the end of the software settings."""
from openpilot.astralpilot import updates
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import EngagedConfirmationButton
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app


class GoBackButton(EngagedConfirmationButton):
  def __init__(self):
    super().__init__("go back", "go back", gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70), updates.go_back, exit_on_confirm=False,
                     description="Go back to the version from before the last update. The device will restart.")
    self.set_enabled(lambda: ui_state.is_offroad())
    self.show_event()

  def show_event(self):
    super().show_event()
    before = updates.version_before()
    self.set_visible(before is not None)
    self.set_value(f"{before['version']} ({before['commit']})" if before is not None else "")
