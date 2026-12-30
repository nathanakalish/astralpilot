"""Cruise that follows the speed limit, on the comma 4's screen: its settings, and what stands under the set speed. It is done in driving/limit_cruise.py."""
import raylib_nb as rl

from openpilot.astralpilot.driving.limit_cruise import OFF, OFFSETS, PERCENT
from openpilot.astralpilot.ui.steering import fits_this_car
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import (CENTER_FONT_SIZE, CENTER_LETTER_SPACING, SIDE_FONT_SIZE, SIDE_LETTER_SPACING,
                                                                              ITEM_DRAG_DISTANCE, SpeedScroller)
from openpilot.selfdrive.ui.mici.widgets.button import LABEL_COLOR, BigButton, BigMultiToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialogBase
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FONT_SCALE, FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets.label import UnifiedLabel

MODES = ["off", "ask first", "automatic"]  # by SpeedLimitCruise
UNITS = ["mph", "percent"]  # by SpeedLimitOffsetUnit


class Offset(int):
  def __str__(self) -> str:
    return f"{int(self):+d}" if self else "0"


SIGNED = [str(Offset(offset)) for offset in OFFSETS]  # by SpeedLimitOffset


def with_unit(offset: str, percent: bool) -> str:
  return offset + ("%" if percent else " mph")


def set_speed_label() -> str:
  """MAX, or LIMIT +5 while it is that"""
  cruise = ui_state.sm['astralpilotCruise']
  if not (ui_state.received_since_started('astralpilotCruise') and ui_state.sm.alive['astralpilotCruise'] and cruise.atLimit):
    return "MAX"
  return f"LIMIT {cruise.offset:+d}{'%' if cruise.offsetIsPercent else ''}" if cruise.offset else "LIMIT"


def chosen(key: str, names: list[str]) -> str:
  number = ui_state.params.get(key, return_default=True)
  return names[number if 0 <= number < len(names) else 0]


class OffsetScroller(SpeedScroller):
  def show_event(self):
    super().show_event()
    self._options = [Offset(offset) for offset in OFFSETS]
    self._locked_idx = SIGNED.index(chosen("SpeedLimitOffset", SIGNED))
    self._center_widths, self._side_widths = (
      [measure_text_cached(font, option, size, spacing * size * FONT_SCALE).x for option in SIGNED]
      for font, size, spacing in ((self._center_font, CENTER_FONT_SIZE, CENTER_LETTER_SPACING), (self._side_font, SIDE_FONT_SIZE, SIDE_LETTER_SPACING)))
    self._scroll_panel.set_offset(-self._locked_idx * ITEM_DRAG_DISTANCE)

  def _lock(self, idx: int):
    self._locked_idx = self._clamp_index(idx)
    ui_state.params.put("SpeedLimitOffset", self._locked_idx, block=True)
    self._change_callback()


class OffsetPicker(BigDialogBase):
  def __init__(self, change_callback):
    super().__init__()
    self._unit = self._child(UnifiedLabel("", 36, FontWeight.BOLD, LABEL_COLOR, alignment=TextAlignment.CENTER, letter_spacing=-0.03))
    self._offsets = self._child(OffsetScroller(change_callback))
    self._offsets.set_enabled(lambda: self.enabled and not self.is_dismissing)

  def show_event(self):
    super().show_event()
    self._unit.set_text(chosen("SpeedLimitOffsetUnit", UNITS).upper())

  def _render(self, _):
    self._offsets.render(self._rect)
    self._unit.render(rl.Rectangle(self._rect.x, self._rect.y + 166, self._rect.width, self._rect.height - 166))


class OffsetButton(BigButton):
  TITLE, TEXT = "speed limit offset", "How far above or below the speed limit cruise is set."

  def __init__(self):
    super().__init__(self.TITLE, " ", description=self.TEXT)
    self._picker = OffsetPicker(self.refresh)
    self.set_click_callback(lambda: gui_app.push_widget(self._picker))

  def _get_label_font_size(self):
    return 42  # as its neighbors

  def refresh(self):
    self.set_value(with_unit(chosen("SpeedLimitOffset", SIGNED), chosen("SpeedLimitOffsetUnit", UNITS) == UNITS[PERCENT]))


class LimitCruiseSettings:
  """Three buttons for the driving page"""
  def __init__(self):
    self._mode = BigMultiToggle("cruise at the speed limit", MODES, select_callback=lambda name: self._set("SpeedLimitCruise", MODES.index(name)),
                                description="Change the set speed when the speed limit changes, from OpenStreetMap. USA and Canada, in mph only.\n" +
                                            "Ask first slows down by itself, and asks before it speeds up.\nAutomatic does both by itself.\n" +
                                            "It can't go above the car's own set speed. When the limit is higher, the screen tells you to press RES +.\n" +
                                            "Taps on RES + stop at the speed limit, but extra ones count for later: " +
                                            "it can then speed up that far by itself.\n" +
                                            "Hold RES + to go faster than the limit.\n" +
                                            "Both ask before they slow down by 10 mph or more on a freeway.\n" +
                                            "Answer with RES + or SET - on the steering wheel, within 10 seconds.\n" +
                                            "The map can be wrong, so watch the signs.\n" +
                                            "Turn cruise off and on again after a change here.\nDownloads the map for your area, a few megabytes a month.")
    self._offset = OffsetButton()
    self._unit = BigMultiToggle("offset unit", UNITS, select_callback=lambda name: self._set("SpeedLimitOffsetUnit", UNITS.index(name)),
                                description="Whether the offset is in mph or a percentage of the speed limit.")
    self._mode.set_visible(self._fits)
    for button in (self._offset, self._unit):
      button.set_visible(lambda: self._fits() and self._mode.value != MODES[OFF])
    self.buttons = [self._mode, self._offset, self._unit]

  @staticmethod
  def _fits() -> bool:
    return fits_this_car() and ui_state.has_longitudinal_control and not ui_state.is_metric

  def _set(self, key: str, number: int) -> None:
    ui_state.params.put(key, number, block=True)
    self._offset.refresh()

  def refresh(self) -> None:
    self._mode.set_value(chosen("SpeedLimitCruise", MODES))
    self._unit.set_value(chosen("SpeedLimitOffsetUnit", UNITS))
    self._offset.refresh()
