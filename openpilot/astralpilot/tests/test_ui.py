import os
import signal
import time
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np
import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase

os.environ.setdefault("RAYLIB_BACKEND", "headless")

from openpilot.astralpilot import connection, driving
from openpilot.astralpilot.bridge import settings as bridge_settings
from openpilot.astralpilot.driving.limit_cruise import OFFSETS
from openpilot.astralpilot.maps.choice import chosen_regions
from openpilot.astralpilot.maps.files import CANADA, USA
from openpilot.astralpilot.ui import bridge, maps, speed_limit, theme
from openpilot.astralpilot.ui.about import AboutLayout, LicensePage, license_text
from openpilot.astralpilot.ui.home import HomeLayout
from openpilot.astralpilot.ui.limit_cruise import SIGNED, OffsetButton, set_speed_label
from openpilot.astralpilot.ui.onroad import ModelRenderer
from openpilot.astralpilot.ui.settings import AstralpilotLayout, SettingsLayout
from openpilot.astralpilot.ui.state import State, state
from openpilot.astralpilot.ui.network import NetworkLayout
from openpilot.astralpilot.ui.tailscale import get_state, summary
from openpilot.astralpilot.ui.title import Title
from openpilot.astralpilot.version import VERSION
from openpilot.cereal import messaging
from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.device.device_layout import DeviceLayoutMici
from openpilot.selfdrive.ui.mici.layouts.settings.driving import DrivingLayoutMici
from openpilot.selfdrive.ui.mici.onroad.cameraview import CameraView
from openpilot.selfdrive.ui.mici.onroad.hud_renderer import HudRenderer
from openpilot.selfdrive.ui.mici.widgets import button
from openpilot.selfdrive.ui.ui_state import UIStatus, device, ui_state
from openpilot.system.ui.lib.application import MousePos, gui_app
from openpilot.system.ui.spinner import Spinner

GREEN_FREE = 40  # how much more green than blue a theme's color may have


def rgba(c: rl.Color) -> tuple[int, int, int, int]:
  return c.r, c.g, c.b, c.a


class TestState(OpenpilotTestCase):
  def test_defaults_and_changes(self):
    s, params = State(), Params()
    s.update(params)
    assert (s.screen_theme, s.road_view_color, s.path_colors, s.speed_limit_sign, s.street_name) == (theme.PLEIADES, True, True, speed_limit.NEVER, False)
    params.put("ScreenTheme", theme.STANDARD, block=True)
    params.put_bool("RoadViewColor", False, block=True)
    params.put_bool("PathColors", False, block=True)
    params.put("SpeedLimitSign", speed_limit.ALWAYS, block=True)
    params.put_bool("StreetName", True, block=True)
    s.update(params)
    assert (s.screen_theme, s.road_view_color, s.path_colors, s.speed_limit_sign, s.street_name) == (theme.STANDARD, False, False, speed_limit.ALWAYS, True)

  def test_our_classes_are_in_use(self):
    # an update from comma could take a hook out without an error
    main = import_module("openpilot.selfdrive.ui.mici.layouts.main")
    road = import_module("openpilot.selfdrive.ui.mici.onroad.augmented_road_view")
    assert main.MiciHomeLayout is HomeLayout and main.SettingsLayout is SettingsLayout and road.ModelRenderer is ModelRenderer
    onroad = "openpilot/selfdrive/ui/mici/onroad/"
    for path, line in ((onroad + "hud_renderer.py", "draw_wheel_glow("), (onroad + "hud_renderer.py", "engaged_color(WHEEL_GREEN)"),
                       (onroad + "torque_bar.py", "torque_bar_colors("), (onroad + "confidence_ball.py", "ball_colors("),
                       (onroad + "hud_renderer.py", "self._speed_limit_sign.render(rect,"), (onroad + "hud_renderer.py", "self._street_name.render(rect,"),
                       (onroad + "hud_renderer.py", "tr(set_speed_label())"),
                       (onroad + "cameraview.py", "state.road_view_color"), ("openpilot/selfdrive/ui/ui_state.py", "own_state.update("),
                       ("openpilot/system/ui/spinner.py", "star_texture("), ("openpilot/system/updated/updated.py", "read_version("),
                       ("openpilot/common/params_keys.h", "astralpilot/params_keys.inc"),
                       ("openpilot/selfdrive/ui/mici/layouts/settings/settings.py", "astralpilot.ui.network import NetworkLayout"),
                       ("openpilot/system/manager/process_config.py", "procs += own_procs")):
      with open(os.path.join(BASEDIR, path)) as f:
        assert line in f.read(), f"{path} lost {line}"


class TestColors(OpenpilotTestCase):
  def setup_method(self):
    self.addCleanup(setattr, state, "screen_theme", state.screen_theme)

  def test_standard_changes_nothing(self):
    for number in (theme.STANDARD, -1, 99):
      state.screen_theme = number
      assert theme.get_theme() is None
      green = rl.Color(0, 255, 0, 255)
      assert theme.engaged_color(green) is green and theme.ball_colors((green, green)) == (green, green)

  def test_warnings_stay_orange_and_never_pass_green(self):
    state.screen_theme = theme.PLEIADES
    t = theme.get_theme()
    assert t is not None
    for f in np.linspace(0, 1, 101):
      c = theme.to_warning(t.lane, rl.Color(*theme.ORANGE, 255), float(f))
      assert not (c.g > c.r + 5 and c.g > c.b + GREEN_FREE), (f, rgba(c))
    assert rgba(theme.to_warning(t.lane, rl.Color(*theme.ORANGE, 255), 1.0)) == (*theme.ORANGE, 255)
    assert rgba(theme.to_warning(t.lane, rl.Color(*theme.ORANGE, 255), 0.0)) == rgba(t.lane)

  def test_torque_bar(self):
    t = theme.THEMES[theme.PLEIADES]
    for torque in (-1.0, 1.0, 3.0):
      start, end = theme.torque_bar_colors(t, torque, 1.0, 1.0)
      assert rgba(start) == (*theme.ORANGE, 255) and rgba(end) == (*theme.YELLOW, 255)
    start, end = theme.torque_bar_colors(t, 0.2, 1.0, 1.0)
    assert rgba(start)[:3] == rgba(end)[:3] == rgba(t.lane)[:3]
    assert rgba(theme.torque_bar_colors(t, 0.2, 0.0, 1.0)[0])[:3] == (255, 255, 255)  # not engaged

  def test_path_is_blue_or_purple(self):
    for c in theme.path_gradient(theme.THEMES[theme.PLEIADES]).colors:
      assert c.b > max(c.g, c.r)


class TestScreens(OpenpilotTestCase):
  def setup_method(self):
    self.addCleanup(setattr, ui_state, "params", ui_state.params)
    ui_state.params = Params()  # this test's own, not the ones from when ui_state was made
    self.addCleanup(setattr, state, "screen_theme", state.screen_theme)
    for s in (signal.SIGINT, signal.SIGTERM):  # init_window takes them, and a later test's processes would no longer end when told to
      self.addCleanup(signal.signal, s, signal.getsignal(s))
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    gui_app.init_window("test", fps=60)
    self.addCleanup(gui_app.close)
    self.rect = rl.Rectangle(0, 0, gui_app.width, gui_app.height)

  def draw(self, widget, frames: int = 3):
    for _ in range(frames):
      rl.begin_drawing()
      rl.clear_background(rl.BLACK)
      widget.render(self.rect)
      rl.end_drawing()

  def test_home_in_every_theme(self):
    ui_state.params.put("GitBranch", "a-very-long-branch-name-" * 4, block=True)
    home = HomeLayout()
    home.set_rect(self.rect)
    for number in (theme.PLEIADES, theme.STANDARD, theme.PLEIADES, 7):
      state.screen_theme = number
      self.draw(home)
      assert (home._sky is not None) == (number == theme.PLEIADES)
    assert isinstance(home._openpilot_label, Title)

  def test_boot_about_and_settings(self):
    self.draw(Spinner())
    ui_state.params.put("GitBranch", "dev", block=True)
    ui_state.params.put("GitCommit", "5df3948e31e94c423a7402d06a19d7c3cf64383d", block=True)
    about = AboutLayout()
    about.show_event()
    self.draw(about)
    assert about._version_card.value == f"version {VERSION}  5df3948\ndev"
    self.draw(LicensePage())
    assert "Copyright (c) 2018, Comma.ai, Inc." in license_text() and "THE SOFTWARE IS PROVIDED" in license_text()
    settings = SettingsLayout()
    settings.show_event()
    self.draw(settings)

  def test_tailscale_page(self):
    network = NetworkLayout()
    page = network._tailscale_layout
    page.show_event()
    self.draw(page)
    assert summary(get_state()) == "off" and network._scroller.items[2] is network._tailscale_button
    ui_state.params.put_bool("TailscaleEnabled", True, block=True)
    assert summary(get_state()) == "starting"  # nothing written yet
    self.addCleanup(device.set_override_interactive_timeout, None)
    connected = {"state": "on", "name": "comma.example.ts.net", "ip": "100.64.0.1", "expires": "2027-06-24"}
    for shown in ({"state": "downloading", "progress": 12}, {"state": "waiting"}, {"state": "sign_in", "url": ""}, {"state": "approval"},
                  {"state": "sign_in", "url": "https://example.com/a"}, connected, {"state": "on", "name": "", "ip": "", "expires": ""}, {"state": "stopped"},
                  {"state": "error", "error": "download failed"}, {"state": "new to us"}):
      ui_state.params.put("TailscaleState", shown, block=True)
      page._refresh()
      self.draw(page)
      assert summary(shown) and page._info.value
      assert page._code.is_visible == bool(shown.get("url")) and page._sign_out.is_visible == (shown["state"] in ("on", "approval", "stopped"))
      assert page._keep_awake == (shown["state"] not in ("on", "error"))
    ui_state.params.put("TailscaleState", {**connected, "online": False}, block=True)
    page._refresh()
    assert summary(get_state()) == "no internet" and "No internet" in page._info.value
    page.hide_event()
    assert not page._keep_awake
    self.draw(network)

  def test_bridge_page(self):
    network = NetworkLayout()
    page = network._bridge_layout
    assert network._scroller.items[3] is network._bridge_button
    params = ui_state.params

    def look(expected: str, scan: bool, unpair: bool) -> str:
      page.show_event()
      self.draw(page)
      assert bridge.summary(bridge.get_state()) == expected
      assert (page._scan.is_visible, page._unpair.is_visible) == (scan, unpair)
      return page._info.value

    look("not paired", True, False)
    params.put("BridgeState", {"state": "on", "files": 0, "bytes": 0, "seen": 0}, block=True)
    look("not paired", True, False)  # left over from a pairing that is gone
    for name, words in (("refused", "has expired"), ("not_found", "same network"), ("removed", "removed from the bridge")):
      params.put("BridgeState", {"state": name}, block=True)
      assert words in look("removed" if name == "removed" else "pairing failed", True, False)

    page._on_code("astralpilot://pair?made-up")
    assert look("pairing", False, False) == "Pairing..."
    params.remove("BridgeCode")
    params.put("BridgeLink", {"addresses": ["192.168.1.20:8471"], "fingerprint": "x", "token": "x"}, block=True)
    params.remove("BridgeState")
    look("connecting", False, True)
    params.put("BridgeState", {"state": "on", "files": 0, "bytes": 0, "seen": 0}, block=True)
    assert look("up to date", False, True) == "Your bridge has every drive."
    params.put("BridgeState", {"state": "on", "files": 14, "bytes": 183_500_800, "seen": 0}, block=True)
    assert look("184 MB to go", False, True) == "14 files to go, 184 MB."
    params.put_bool("NetworkMetered", True, block=True)
    assert "unmetered" in look("184 MB to go", False, True)
    params.put("BridgeState", {"state": "unreachable", "seen": time.time_ns() // 10**9 - 3 * 3600}, block=True)
    assert "Last contact 3 hours ago." in look("can't connect", False, True)
    params.put("BridgeState", {"state": "unreachable"}, block=True)
    look("can't connect", False, True)
    params.put("BridgeState", {"state": "unreachable", "seen": time.time_ns() // 10**9 + 10_000}, block=True)
    assert "Last contact" not in look("can't connect", False, True)  # this device's clock is behind
    params.put("BridgeState", {"state": "full", "files": 1, "bytes": 10**6}, block=True)
    assert "out of space" in look("bridge is full", False, True)
    params.put("BridgeState", {"state": "pairing"}, block=True)
    look("connecting", False, True)
    page._on_unpair()
    look("not paired", True, False)
    params.put("BridgeState", {"state": "pairing"}, block=True)  # it lost power while pairing
    look("not paired", True, False)

    with mock.patch.object(device, "set_override_interactive_timeout") as awake:
      gui_app.push_widget(page)
      page._on_scan()
      assert awake.call_args.args == (bridge.PAIRING_TIMEOUT,)
      gui_app.pop_widget()
      page._refresh()
      assert awake.call_args.args == (None,)
    self.draw(network)

  def test_settings_over_the_bridge_are_the_ones_on_the_screen(self):
    # the same words, options and params, so an update from comma can't leave ours behind
    original = button.BigToggle.__init__

    def noted(widget, text, *args, **kwargs):
      original(widget, text, *args, **kwargs)
      widgets.append((text, kwargs.get("description", ""), widget))

    widgets: list = []
    with mock.patch.object(button.BigToggle, "__init__", noted):
      DrivingLayoutMici()
      DeveloperLayoutMici()
      DeviceLayoutMici()
      AstralpilotLayout()
      NetworkLayout()
    seen = {title: (text, tuple(getattr(w, "_options", ())), getattr(w, "param", getattr(w, "_param", ""))) for title, text, w in widgets}
    seen[OffsetButton.TITLE] = OffsetButton.TEXT, tuple(SIGNED), "SpeedLimitOffset"  # not a switch
    for _, group in bridge_settings.GROUPS:
      for s in group:
        text, options, param = seen[s.title]
        assert (text, options) == (s.text, s.options), s.key
        assert param in (s.key, ""), s.key  # "": the page writes it itself

  def test_our_settings_page_follows_changes_from_outside(self):
    page = AstralpilotLayout()
    for number, name in ((theme.STANDARD, "standard"), (theme.PLEIADES, "pleiades"), (42, "pleiades")):
      ui_state.params.put("ScreenTheme", number, block=True)
      ui_state.params.put_bool("RoadViewColor", number == theme.STANDARD, block=True)
      page.show_event()
      assert page._theme.value == name and page._color_road._checked == (number == theme.STANDARD)
    page._set_theme("standard")
    assert state.screen_theme == theme.STANDARD
    self.addCleanup(setattr, state, "speed_limit_sign", state.speed_limit_sign)
    for number, name in ((speed_limit.ALWAYS, "always"), (speed_limit.WHEN_IT_CHANGES, "when it changes"), (42, "never"), (speed_limit.NEVER, "never")):
      ui_state.params.put("SpeedLimitSign", number, block=True)
      page.show_event()
      assert page._sign.value == name
    page._set_sign("always")
    assert state.speed_limit_sign == speed_limit.ALWAYS

  def test_cruise_at_the_speed_limit(self):
    page, params = DrivingLayoutMici(), ui_state.params
    mode, offset, unit = page._limit_cruise.buttons
    ui_state.CP = NS(carFingerprint=driving.FINGERPRINT, passive=False, pcmCruise=True)
    ui_state.has_longitudinal_control = True
    self.addCleanup(setattr, ui_state, "is_metric", False)
    self.addCleanup(setattr, ui_state, "CP", None)
    self.addCleanup(setattr, ui_state, "has_longitudinal_control", False)

    def shown() -> list[bool]:
      return [b.is_visible for b in (mode, offset, unit)]
    page._limit_cruise.refresh()
    assert shown() == [True, False, False] and mode.value == "off" and offset.value == "0 mph"
    mode._handle_mouse_release(MousePos(0, 0))
    assert params.get("SpeedLimitCruise") == 1 and mode.value == "ask first" and shown() == [True] * 3
    unit._handle_mouse_release(MousePos(0, 0))
    assert params.get("SpeedLimitOffsetUnit") == 1 and offset.value == "0%"
    picker = offset._picker
    picker.show_event()
    self.draw(picker)
    for idx, text in ((4, "+5%"), (6, "+15%"), (0, "-15%"), (-3, "-15%")):
      picker._offsets._lock(idx)
      assert OFFSETS[params.get("SpeedLimitOffset")] == int(text[:-1]) and offset.value == text
    self.draw(picker)
    ui_state.is_metric = True
    assert shown() == [False] * 3
    ui_state.is_metric, ui_state.has_longitudinal_control = False, False
    assert shown() == [False] * 3
    ui_state.has_longitudinal_control, ui_state.CP = True, NS(carFingerprint="TOYOTA_RAV4_TSS2", passive=False, pcmCruise=True)
    assert shown() == [False] * 3
    for key in ("SpeedLimitCruise", "SpeedLimitOffset", "SpeedLimitOffsetUnit"):
      params.put(key, 42, block=True)
    page._limit_cruise.refresh()
    assert mode.value == "off" and unit.value == "mph", "from another version"

  def test_whose_set_speed_it_is(self):
    sm = ui_state.sm
    self.addCleanup(sm.data.__setitem__, 'astralpilotCruise', sm.data['astralpilotCruise'])
    self.addCleanup(sm.recv_frame.__setitem__, 'astralpilotCruise', sm.recv_frame['astralpilotCruise'])
    self.addCleanup(sm.alive.__setitem__, 'astralpilotCruise', sm.alive['astralpilotCruise'])
    assert set_speed_label() == "MAX"
    sm.recv_frame['astralpilotCruise'], sm.alive['astralpilotCruise'] = ui_state._started_frame + 1, True
    for at_limit, number, percent, text in ((False, 5, False, "MAX"), (True, 0, False, "LIMIT"), (True, 5, False, "LIMIT +5"), (True, -10, True, "LIMIT -10%")):
      sm.data['astralpilotCruise'] = NS(atLimit=at_limit, offset=number, offsetIsPercent=percent)
      assert set_speed_label() == text
    sm.alive['astralpilotCruise'] = False
    assert set_speed_label() == "MAX"

  def test_the_connection_to_comma(self):
    settings, network = SettingsLayout(), NetworkLayout()
    toggle, names = network._comma_toggle, lambda layout: {getattr(w, "text", "") for w in layout._scroller.items if w.is_visible}
    for on in (True, False, True):
      if toggle._checked != on:
        toggle._handle_mouse_release(MousePos(0, 0))
      if toggle._work is not None:
        toggle._work.join()
      toggle.refresh()
      state.update(ui_state.params)
      assert toggle._checked == on == connection.is_on(ui_state.params) and toggle._work is None
      assert ("firehose" in names(settings)) == on and ("driver\ncamera preview" in names(settings._device_panel))
      assert settings._device_panel._pairing_button.is_visible == on
      self.draw(network)
      self.draw(settings)

  def test_who_sees_the_cabin(self):
    page = NetworkLayout()._bridge_layout
    for number, name in ((2, "always"), (1, "while parked"), (9, "off"), (0, "off")):
      ui_state.params.put("CabinView", number, block=True)
      page.show_event()
      assert page._cabin.value == name
    page._set_cabin("always")
    while ui_state.params.get("CabinView") != 2:
      pass
    self.draw(page)

  def test_lane_colors(self):
    model = ModelRenderer()
    model._visible = 1.0
    state.screen_theme = theme.PLEIADES
    assert rgba(model._get_ll_color(float("nan"), True, True))[3] == 0
    edge = theme.THEMES[theme.PLEIADES].edge
    assert rgba(model._get_ll_color(1.0, False, True))[:3] == rgba(edge)[:3]
    for torque in (0.0, 1.0):
      model._torque_filter.x = torque
      for prob in (0.0, 0.4, 1.0):
        assert 0 <= model._get_ll_color(prob, True, True).a <= 255
    self.draw(model)

  def test_maps_page(self):
    params, page = ui_state.params, maps.MapsLayout()
    button = maps.MapsButton()
    state_on_disk = mock.patch.object(maps.map_state.__globals__["files"], "DIR", Path("/nowhere"))
    state_on_disk.start()
    self.addCleanup(state_on_disk.stop)
    page.show_event()
    self.draw(page)
    assert params.get_bool("MapList") and page._info.value == "Loading the list..." and not page._countries, "opening the page fetches the list"
    params.put("MapState", {"regions": [], "countries": {}, "trouble": "offline"}, block=True)
    page._refresh()
    assert "Connect to the internet" in page._info.value

    countries = {USA: {"size": 400_000_000, "sizes": {"iowa": 8_000_000, "new-york": 20_000_000}}, CANADA: {"size": 57_000_000, "sizes": {"yukon": 1_000_000}}}

    def look(**changes) -> str:
      params.put("MapState", {"date": "2027-01-02", "countries": countries, "size": 0, "here": 0,
                              "trouble": "", "loading": False, "metered": False, **changes}, block=True)
      page._refresh()
      button._next_refresh = 0.0
      self.draw(page)
      self.draw(button)
      return page._info.value

    assert "Download more" in look() and button.value == "around the car" and list(page._countries) == [USA, CANADA]
    (usa, states), (canada, provinces) = page._countries.values()
    toggles = states.toggles
    assert (usa.text, usa.value, canada.text, canada.value) == ("USA", "400 MB", "canada", "57 MB")
    assert list(toggles) == [USA, "iowa", "new-york"] and list(provinces.toggles) == [CANADA, "yukon"]
    assert [t.value for t in toggles.values()] == ["400 MB", "8 MB", "20 MB"] and [t.text for t in toggles.values()] == ["all of the usa", "iowa", "new york"]
    for country in (states, provinces):
      country.show_event()
      self.draw(country)
    page._toggle("new-york", True)
    assert chosen_regions(params) == ["new-york"] and toggles["new-york"]._checked and not toggles["iowa"]._checked
    assert (usa.value, canada.value) == ("new york", "57 MB")
    page._toggle(USA, True)
    assert toggles["iowa"]._checked and not toggles["iowa"].enabled, "it is part of the whole country"
    assert not provinces.toggles["yukon"]._checked and provinces.toggles["yukon"].enabled and usa.value == "all of it"
    page._toggle(USA, False)
    assert not toggles["iowa"]._checked and toggles["iowa"].enabled
    assert "5 MB of 20 MB" in look(size=20_000_000, here=5_000_000) and button.value == "25% downloaded" and not page._cellular.enabled
    assert "Waiting for Wi-Fi" in look(size=20_000_000, here=5_000_000, metered=True) and button.value == "waiting for wi-fi"
    assert page._cellular.enabled and page._cellular.value == "15 MB to go"
    page._use_cellular()
    params.put_bool("MapsOverCellular", True, block=True)
    assert "Downloading" in look(size=20_000_000, here=5_000_000, metered=True) and not page._cellular.enabled
    page._toggle("iowa", True)
    assert not params.get_bool("MapsOverCellular"), "that was for new york, not for whatever comes next"
    for trouble, words in (("full", "Out of space"), ("offline", "Waiting for a connection"), ("failed", "Waiting for a connection")):
      assert words in look(size=28_000_000, here=5_000_000, trouble=trouble)
    assert "Downloaded, 28 MB." == look(size=28_000_000, here=28_000_000) and button.value == "2 regions" == usa.value
    page._toggle(USA, True)
    look(size=400_000_000, here=400_000_000)
    assert button.value == "all of the usa"
    assert chosen_regions(params) == ["new-york", "iowa", USA] and toggles["iowa"]._checked and not toggles["iowa"].enabled
    page._toggle("yukon", True)
    look(size=401_000_000, here=401_000_000)
    assert (button.value, canada.value) == ("2 regions", "yukon"), "one country, and one more"
    page._toggle(CANADA, True)
    look(size=457_000_000, here=457_000_000)
    assert button.value == "all of the usa and all of canada" and not provinces.toggles["yukon"].enabled
    page._toggle(CANADA, False)
    page._toggle("yukon", False)
    page._toggle(USA, False)
    assert chosen_regions(params) == ["new-york", "iowa"] and toggles["iowa"].enabled, "nobody took those off"

  def test_a_list_that_knows_more(self):
    params, page = ui_state.params, maps.MapsLayout()
    self.enterContext(mock.patch.object(maps.map_state.__globals__["files"], "DIR", Path("/nowhere")))
    state = {"regions": [], "date": "2027-01-02", "size": 0, "here": 0, "trouble": "", "metered": False}
    params.put("MapState", {**state, "whole": 400, "sizes": {"iowa": 8}}, block=True)
    page.show_event()
    self.draw(page)
    assert not page._countries, "as an earlier version told it"
    usa = {USA: {"size": 400, "sizes": {"iowa": 8}}}
    for countries in (usa, {**usa, CANADA: {"size": 57, "sizes": {"yukon": 1}}}, usa):
      params.put("MapState", {**state, "countries": countries}, block=True)
      page._refresh()
      self.draw(page)
      assert set(page._countries) >= set(countries)

  def test_the_maps_pages_words_fit(self):
    page = maps.MapsLayout()
    state = {"size": 2_600_000_000, "here": 1_500_000_000, "countries": {USA: {"size": 1, "sizes": {"iowa": 1}}}}
    words = [maps.details({}, [], False), maps.details({}, [], False, "offline"), maps.details(state, [], False)]
    for more in ({}, {"metered": True}, {"trouble": "full"}, {"trouble": "failed"}, {"here": 2_600_000_000}):
      words.append(maps.details({**state, **more}, ["iowa"], False))
    for text in words:
      page._info.set_value(text)
      label = page._info._sub_label
      assert label.get_content_height(int(page._info._rect.width - 2 * page._info.LABEL_HORIZONTAL_PADDING)) <= 2.2 * 36 * 1.2, text

  def test_the_sign_on_the_road_view(self):
    self.addCleanup(setattr, state, "speed_limit_sign", state.speed_limit_sign)
    self.addCleanup(setattr, state, "street_name", state.street_name)
    sm, now = ui_state.sm, [100.0]
    before = {k: (sm.data[k], sm.recv_frame[k], sm.alive[k]) for k in ("astralpilotMap", "selfdriveState", "carState")}

    def put_back():
      for k, (data, frame, alive) in before.items():
        sm.data[k], sm.recv_frame[k], sm.alive[k] = data, frame, alive
    self.addCleanup(put_back)
    self.addCleanup(setattr, ui_state, "_started_frame", ui_state._started_frame)
    ui_state._started_frame = -1

    def tell(service: str, **values):
      msg = messaging.new_message(service)
      for k, v in values.items():
        setattr(getattr(msg, service), k, v)
      sm.data[service], sm.recv_frame[service], sm.alive[service] = getattr(msg.as_reader(), service), max(sm.frame, 0), True

    def sign_after(t: float) -> float:
      for _ in range(round(t * 20)):  # the filters go on as at 60 frames a second
        now[0] += 0.05
        self.draw(hud, frames=1)
      return hud._speed_limit_sign._alpha.x

    state.speed_limit_sign, state.street_name = speed_limit.ALWAYS, True
    hud, names = HudRenderer(), []
    self.enterContext(mock.patch.object(hud._street_name, "fit", lambda width: names.append(now[0]) or ("", 32)))
    with mock.patch.object(rl, "get_time", lambda: now[0]):
      tell("astralpilotMap", speedLimit=35 * 0.44704, roadName="Main Street")
      tell("carState", vCruiseCluster=50.0, vEgo=20.0)
      tell("selfdriveState", enabled=True, personality="standard")
      assert sign_after(6) > 0.95 and hud._speed_limit_sign.limit == 35
      assert now[0] - names[-1] < 0.1 and min(names) > 102.0, "both, but the name only once the set speed is gone"
      hud.set_can_draw_top_icons(False)
      assert sign_after(2) < 0.1 and now[0] - names[-1] > 1.9, "an alert is there"
      hud.set_can_draw_top_icons(True)
      assert sign_after(2) > 0.9
      tell("selfdriveState", enabled=True, personality="relaxed")
      assert sign_after(1.5) < 0.1, "the personality's name reaches under it"
      tell("carState", vCruiseCluster=255.0, vEgo=20.0)
      tell("selfdriveState", enabled=False, personality="relaxed")
      assert sign_after(2.5) > 0.95, "cruise went off while the name was there"
      tell("carState", vCruiseCluster=50.0, vEgo=20.0)
      tell("selfdriveState", enabled=True, personality="relaxed")
      assert sign_after(3) > 0.95
      tell("selfdriveState", enabled=True, personality="aggressive")
      assert sign_after(1.5) < 0.1 and sign_after(4.5) > 0.95

  def test_road_in_color(self):
    self.addCleanup(setattr, state, "road_view_color", state.road_view_color)
    self.addCleanup(setattr, ui_state, "status", ui_state.status)
    view = CameraView.__new__(CameraView)
    ui_state.status = UIStatus.ENGAGED
    for color, cabin, saturation in ((True, False, 1.0), (False, False, 0.2), (True, True, 0.2)):
      state.road_view_color, view._enhance_driver = color, cabin
      assert view._frame_color()[1] == saturation
