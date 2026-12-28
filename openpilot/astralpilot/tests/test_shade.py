"""PURPLE can be any number from 0 to 1: the theme has to work with every one of them."""
import numpy as np

from openpilot.astralpilot.ui import shade
from openpilot.astralpilot.ui.path_colors import AMBER, RED
from openpilot.astralpilot.ui.theme import ORANGE, YELLOW
from openpilot.common.test import OpenpilotTestCase

STEPS = np.linspace(0, 1, 21).tolist()
LINES = ((88, 199, 255), (98, 204, 255), (190, 226, 255), (47, 141, 255), (155, 225, 255), (200, 241, 255), (58, 162, 255), (127, 201, 255))
TEXT, SKY = (158, 172, 196), ((2, 6, 14), (6, 36, 72))


def luminance(color) -> float:
  return float(np.dot([shade._linear(c) for c in color], (0.2126, 0.7152, 0.0722)))


def contrast(a, b) -> float:
  a, b = sorted((luminance(a), luminance(b)))
  return (b + 0.05) / (a + 0.05)


class TestShade(OpenpilotTestCase):
  def test_the_number(self):
    assert 0 <= shade.PURPLE <= 1
    assert shade.shade((88, 199, 255)) == shade.shade((88, 199, 255), shade.PURPLE)

  def test_nothing_at_zero(self):
    for c in (*LINES, TEXT, *SKY):
      assert shade.shade(c, 0) == c

  def test_only_blues_are_turned(self):
    for c in ((255, 255, 255), (0, 0, 0), (128, 128, 128), (0, 255, 0), ORANGE, YELLOW, AMBER, RED):
      assert shade.shade(c, 1.0) == c

  def test_from_blue_to_purple_in_even_steps(self):
    for c in LINES:
      hues = [shade.to_oklch(shade.shade(c, p))[2] for p in STEPS]
      assert np.all(np.diff(hues) > -0.6), (c, hues)  # whole numbers of a byte
      assert abs(hues[-1] - shade.TARGET) < 3

  def test_never_green_nor_pink(self):
    for c in LINES:
      for p in STEPS:
        r, g, b = shade.shade(c, p)
        assert b == max(r, g, b) and b - r > 20, (c, p, (r, g, b))

  def test_can_be_read_and_seen(self):
    for p in STEPS:
      dark, bright = (shade.shade(c, p) for c in SKY)
      assert contrast(shade.shade(TEXT, p), bright) > 4.5 and luminance(dark) < luminance(bright) < 0.03
      for c in LINES:
        assert contrast(shade.shade(c, p), (60, 62, 66)) > 2.2, (c, p)  # a dark road
