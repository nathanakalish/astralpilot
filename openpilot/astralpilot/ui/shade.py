"""How much purple is in the Pleiades theme. This one number turns all of its colors, and the sky behind the home screen."""
import math

PURPLE = 0.7  # 0: the blue of the star cluster, 1: purple

BLUES, TARGET = 180.0, 287.0  # degrees of hue in OKLCH: where the blues begin, and purple


def _linear(c: float) -> float:
  c /= 255
  return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055)**2.4


def _byte(c: float) -> int:
  c = min(max(c, 0.0), 1.0)
  return round(255 * (12.92 * c if c <= 0.0031308 else 1.055 * c**(1 / 2.4) - 0.055))


def to_oklch(color: tuple[int, int, int]) -> tuple[float, float, float]:
  """Lightness, chroma and hue as the eye sees them (Björn Ottosson's OKLab)"""
  r, g, b = map(_linear, color)
  l = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  m = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  s = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
  b = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
  return 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360


def _to_linear_rgb(lightness: float, chroma: float, hue: float) -> tuple[float, float, float]:
  a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
  l = (lightness + 0.3963377774 * a + 0.2158037573 * b)**3
  m = (lightness - 0.1055613458 * a - 0.0638541728 * b)**3
  s = (lightness - 0.0894841775 * a - 1.2914855480 * b)**3
  return (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
          -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
          -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)


def shade(color: tuple[int, int, int], purple: float | None = None) -> tuple[int, int, int]:
  """A blue of the theme, this far toward purple. White, gray and every other color stay as they are."""
  purple = PURPLE if purple is None else purple
  lightness, chroma, hue = to_oklch(color)
  if purple == 0 or chroma < 0.004 or not BLUES < hue < TARGET:
    return color
  if chroma > 0.09 and lightness > 0.6:
    lightness -= 0.055 * purple  # a purple this light would be pale
  chroma *= 1 + 0.14 * purple
  hue += purple * (TARGET - hue)
  while chroma > 0 and not all(-1e-4 <= c <= 1.0001 for c in _to_linear_rgb(lightness, chroma, hue)):
    chroma -= 0.002  # what a screen can show
  r, g, b = map(_byte, _to_linear_rgb(lightness, max(chroma, 0.0), hue))
  return r, g, b
