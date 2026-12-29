"""When the street name shows, and how it is written"""
import os
from types import SimpleNamespace as NS
from unittest import mock

os.environ.setdefault("RAYLIB_BACKEND", "headless")

import raylib_nb as rl

from openpilot.astralpilot.driving.tests.near import approx
from openpilot.astralpilot.ui import street_name
from openpilot.astralpilot.ui.speed_limit import GONE_T
from openpilot.astralpilot.ui.street_name import FORGET_T, SETTLE_T, SETTLED, SHOW_T, SIZES, StreetName, readable, same_street, shorten
from openpilot.common.test import OpenpilotTestCase


class TestWords(OpenpilotTestCase):
  def test_as_on_the_signs(self):
    for name, short in (("Main Street", "Main St"), ("Northeast 45th Street", "NE 45th St"), ("1st Avenue South", "1st Ave S"), ("Street Road", "Street Rd"),
                        ("North Avenue", "North Ave"), ("I-80", "I-80"), ("Broadway", "Broadway"), ("Avenue", "Avenue"), ("", ""), ("West Main", "West Main"),
                        ("East West Highway", "E West Hwy"), ("Lake Drive East", "Lake Dr E"), ("Avenue of the Stars", "Avenue of the Stars"),
                        ("South Street", "South St"), ("Señor  Way", "Señor Way"), ("Rue de la Place", "Rue de la Place"), ("Rue Court", "Rue Court"),
                        ("Rue Main Street", "Rue Main St"), ("Rue Sainte-Catherine Ouest", "Rue Sainte-Catherine Ouest"), ("Avenue Road", "Avenue Rd"),
                        ("Silver Rose Crescent", "Silver Rose Cres")):
      assert shorten(name) == short, name

  def test_letters_the_screen_does_not_have(self):
    with mock.patch.object(type(street_name.gui_app), "font_chars", new_callable=mock.PropertyMock, return_value=set(map(chr, range(32, 127))) | {"ñ"}):
      for name, shown in (("Kūhiō Highway", "Kuhio Highway"), ("Aliʻi Drive", "Ali'i Drive"), ("St. Mary’s Road", "St. Mary's Road"),
                          ("Peña Boulevard", "Peña Boulevard"), ("Ünïcode Way", "Unicode Way"), ("大道", ""), ("I-80", "I-80"),
                          ("Chemin de l’Œuvre", "Chemin de l'Oeuvre"), ("Rue Noël", "Rue Noel"), ("ᓅᒧᔅ Route du Nord", " Route du Nord")):
        assert readable(name) == shown


  def test_the_same_street(self):
    for a, b, same in (("Highway 80 NE", "Highway 80", True), ("Main St", "Main St", True), ("E Main St", "Main St", True), ("1st Ave S", "1st Ave", True),
                       ("N Main St", "S Main St", False), ("1st Ave", "2nd Ave", False), ("North Ave", "Ave", False), ("Main St", "", False)):
      assert same_street(a, b) == same_street(b, a) == same, (a, b)


class TestStreetName(OpenpilotTestCase):
  def setUp(self):
    self.map, self.car = NS(roadName=""), NS(vEgo=20.0)
    sm = type("SM", (dict,), {"alive": {"astralpilotMap": True}})({"astralpilotMap": self.map, "carState": self.car})
    self.ui, self.state = NS(sm=sm, received_since_started=lambda s: True), NS(street_name=True)
    for name, value in (("ui_state", self.ui), ("state", self.state)):
      patch = mock.patch.object(street_name, name, value)
      patch.start()
      self.addCleanup(patch.stop)
    self.enterContext(mock.patch.object(type(street_name.gui_app), "font_chars", new_callable=mock.PropertyMock, return_value=set(map(chr, range(32, 127)))))
    self.street = StreetName.__new__(StreetName)
    self.street.reset()
    self.now = 100.0

  def run_for(self, t: float, name: str, can_draw: bool = True) -> float:
    self.map.roadName, shown = name, 0
    for _ in range(round(t * 20)):
      self.now += 0.05
      shown += self.street.update(self.now, can_draw) and can_draw
    return shown / 20

  def test_for_a_moment_when_it_changes(self):
    assert self.run_for(60, "Main Street") == approx(SHOW_T, abs=0.1) and self.street.name == "Main St"
    assert self.run_for(60, "Main Street") == 0
    assert self.run_for(60, "2nd Avenue") == approx(SHOW_T, abs=0.1) and self.street.name == "2nd Ave"
    self.run_for(3, "Kūhiō Highway")
    assert self.street.name == "Kuhio Hwy"

  def test_crossing_a_street_is_no_change(self):
    self.run_for(20, "Main Street")
    assert self.run_for(SETTLE_T - 0.1, "2nd Avenue") == 0 and self.run_for(20, "Main Street") == 0
    assert self.run_for(20, "") == 0 and self.run_for(20, "Main Street") == 0, "a piece without a name"
    self.run_for(FORGET_T + 1, "")
    assert self.run_for(20, "Main Street") == approx(SHOW_T, abs=0.1), "a while without: new again"

  def test_crossing_a_street_slowly(self):
    self.run_for(20, "Main Street")
    self.car.vEgo = 6.0
    assert self.run_for(SETTLED / 6 - 0.2, "2nd Avenue") == 0 and self.run_for(20, "Main Street") == 0, "still in the intersection, by the distance"
    self.car.vEgo = 0.0
    assert self.run_for(60, "2nd Avenue") == 0, "it only stands there"
    self.car.vEgo = 6.0
    assert self.run_for(20, "2nd Avenue") == approx(SHOW_T, abs=0.1) and self.street.name == "2nd Ave", "and now it drives on it"

  def test_a_gap_in_the_map(self):
    """Pieces without a name on the way don't start the wait again, and a direction that is missing makes no new street"""
    for _ in range(2):
      assert self.run_for(0.7, "Main Street Northeast") == self.run_for(0.4, "") == 0
    assert self.run_for(1, "Main Street Northeast") > 0.5
    self.run_for(20, "Main Street Northeast")
    for name in ("Main Street", "Main Street Northeast", "Main Street"):
      assert self.run_for(20, name) == 0 and self.street.name == "Main St NE"

  def test_it_goes_when_the_street_is_left(self):
    self.run_for(3, "Main Street")
    assert self.run_for(20, "") < GONE_T + 0.1

  def test_what_hides_it_does_not_use_up_its_time(self):
    assert self.run_for(5, "Main Street") == approx(5 - SETTLE_T, abs=0.1)
    assert self.run_for(10, "Main Street", can_draw=False) == 0
    assert self.run_for(60, "Main Street") == approx(SHOW_T - 5 + SETTLE_T, abs=0.15)

  def test_switched_off_and_without_the_daemon(self):
    self.state.street_name = False
    assert self.run_for(20, "Main Street") == 0
    self.state.street_name = True
    self.ui.sm.alive["astralpilotMap"] = False
    assert self.run_for(20, "2nd Avenue") == 0
    self.ui.sm.alive["astralpilotMap"], self.ui.received_since_started = True, lambda s: False
    assert self.run_for(20, "3rd Avenue") == 0, "from the drive before"

  def test_it_fits(self):
    with mock.patch.object(street_name, "measure_text_cached", lambda font, text, size: NS(x=len(text) * size * 0.5)):
      self.street._font = mock.Mock()
      for name, text, size in (("Main St", "Main St", SIZES[0]), ("Martin Luther King", "Martin Luther King", SIZES[2]),
                               ("Sergeant Somebody Memorial Bridge", "Sergeant Somebody...", SIZES[2])):
        self.street.name = name
        assert self.street.fit(320) == (text, size)

  def test_never_over_the_sign(self):
    drawn = []
    self.street._font, self.street._alpha = mock.Mock(), street_name.FirstOrderFilter(1.0, 0.15, 1 / 60)
    with mock.patch.object(street_name, "measure_text_cached", lambda font, text, size: NS(x=len(text) * size * 0.5)), \
         mock.patch.object(rl, "get_time", lambda: self.now):
      self.run_for(5, "Sergeant Somebody Memorial Bridge")
      rect = rl.Rectangle(72, 0, 464, 240)
      self.street.render(rect, True, lambda font, text, pos, size, alpha, clip: drawn.append((pos.x + len(text) * size * 0.5, text)))
      sign_left = rect.x + rect.width - street_name.speed_limit.MARGIN_RIGHT - street_name.speed_limit.WIDTH
      assert len(drawn) == 1 and rect.x < drawn[0][0] < sign_left
      self.street.render(rect, False, lambda *a: drawn.append(a))
      self.street.render(rl.Rectangle(0, 0, 275, 240), True, lambda *a: drawn.append(a))
      assert len(drawn) == 1, "not over anything else, and not beside the navigation"
