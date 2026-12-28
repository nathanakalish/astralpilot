"""The Pleiades behind the home screen: the star cluster as it stands in the sky, drawn in code."""
import numpy as np
import raylib_nb as rl

from openpilot.astralpilot.ui.shade import shade
from openpilot.astralpilot.ui.star import texture_from_pixels
from openpilot.system.ui.lib.application import gui_app

WIDTH, HEIGHT = 536, 240
# right ascension and declination in degrees, and magnitude: Alcyone, Atlas, Electra, Maia, Merope, Taygeta, Pleione, Celaeno, Asterope
CLUSTER = ((56.87, 24.10, 2.87), (57.29, 24.05, 3.63), (56.22, 24.11, 3.70), (56.46, 24.37, 3.87), (56.58, 23.95, 4.18), (56.30, 24.47, 4.30),
           (57.30, 24.14, 5.05), (56.20, 24.29, 5.45), (56.48, 24.55, 5.76))
CLUSTER_CENTER, CLUSTER_AT, CLUSTER_SCALE = (56.75, 24.2), (418.0, 168.0), 176.0  # degrees, px, px a degree
TWINKLERS = 26
METEOR_EVERY, METEOR_T = 17.0, 0.9  # s
TWINKLE = shade((215, 238, 255))


def _cluster() -> list[tuple[float, float, float]]:
  """x, y and magnitude; east is left, as in the sky"""
  return [(CLUSTER_AT[0] - (ra - CLUSTER_CENTER[0]) * 0.914 * CLUSTER_SCALE, CLUSTER_AT[1] - (dec - CLUSTER_CENTER[1]) * CLUSTER_SCALE, m)
          for ra, dec, m in CLUSTER]


def _field() -> np.ndarray:
  """The faint stars: x, y, size, phase, brightness"""
  r = np.random.default_rng(45).random((110, 5))
  return np.column_stack((r[:, 0] * WIDTH, r[:, 1] * HEIGHT, 0.45 + 0.9 * r[:, 2]**3, r[:, 3] * 2 * np.pi, 0.2 + 0.55 * r[:, 4]))


def make_sky(scale: float = 1.0) -> np.ndarray:
  """The picture without what moves, RGBA"""
  w, h = round(WIDTH * scale), round(HEIGHT * scale)
  yy, xx = (np.mgrid[:h, :w].astype(np.float32) + 0.5) / scale
  t = ((xx * WIDTH + yy * HEIGHT) / (WIDTH**2 + HEIGHT**2))[..., None]
  sky = np.array(shade((2, 6, 14)), dtype=np.float32) * (1 - t) + np.array(shade((6, 36, 72)), dtype=np.float32) * t

  def paint(x, y, r, color, alpha):
    x0, x1, y0, y1 = (int(np.clip(v * scale, 0, n)) for v, n in ((x - r, w), (x + r + 1, w), (y - r, h), (y + r + 1, h)))
    if x0 < x1 and y0 < y1:
      a = alpha(xx[y0:y1, x0:x1] - x, yy[y0:y1, x0:x1] - y)[..., None]
      sky[y0:y1, x0:x1] += (np.array(color, dtype=np.float32) - sky[y0:y1, x0:x1]) * a

  def glow(x, y, r, color, a):
    paint(x, y, r, color, lambda dx, dy: a * np.interp(np.hypot(dx, dy) / r, [0.0, 0.25, 1.0], [1.0, 0.4, 0.0]))

  def disc(x, y, r, color, a=1.0):
    paint(x, y, r + 1, color, lambda dx, dy: a * np.clip((r - np.hypot(dx, dy)) * scale + 0.5, 0.0, 1.0))

  def rays(x, y, r, color, a):
    q = 0.08 * r

    def alpha(dx, dy):
      m, n = np.maximum(abs(dx), abs(dy)), np.minimum(abs(dx), abs(dy))
      return a * np.clip((q * (r - m) / (r - q) - n) * scale + 0.5, 0.0, 1.0) * (m < r)
    paint(x, y, r, color, alpha)

  stars = _cluster()
  for x, y, m in stars:  # the dust they light up
    if m < 4.4:
      glow(x, y, 76, shade((47, 141, 255)), 0.3)
      glow(x + 9, y + 5, 46, shade((124, 196, 255)), 0.2)
  s = np.linspace(0, 1, 64)
  bezier = np.stack(((1 - s)**3, 3 * s * (1 - s)**2, 3 * s**2 * (1 - s), s**3), axis=1)
  x0, y0 = round(300 * scale), round(84 * scale)
  part, px, py = sky[y0:, x0:], xx[0, x0:], yy[y0:, :1]
  for i in range(5):  # and its wisps
    y = np.interp(px, bezier @ np.array([300, 370, 450, WIDTH]), bezier @ np.array([114 + i * 25, 94 + i * 25, 146 + i * 21, 108 + i * 25]))
    a = 0.075 * np.interp(px, [300, 410, WIDTH], [0.0, 1.0, 0.0]) * np.exp(-((py - y) / 5.5)**2)
    part += (np.array(shade((140, 205, 255)), dtype=np.float32) - part) * a[..., None].astype(np.float32)
  for x, y, r, _, a in _field()[TWINKLERS:]:
    disc(x, y, r, shade((207, 234, 255)), a)
  for x, y, m in stars:
    r = (6.6 - m) * 1.25
    glow(x, y, r * 4.6, shade((168, 220, 255)), 0.85)
    disc(x, y, r * 0.72, (255, 255, 255))
    if m < 4.4:
      rays(x, y, r * 3.1, shade((220, 242, 255)), 0.75)
  rgba = np.full((h, w, 4), 255, dtype=np.uint8)
  # a little noise, or the slow gradients show as steps
  rgba[..., :3] = np.clip(sky + np.random.default_rng(1).random((h, w, 1)), 0, 255)
  return rgba


class Sky:
  STAR = 9  # px

  def __init__(self):
    self._picture = texture_from_pixels(make_sky(gui_app._scale), WIDTH, HEIGHT, smooth=gui_app._scale != 1.0)
    yy, xx = np.mgrid[:self.STAR, :self.STAR] - self.STAR // 2
    star = np.full((self.STAR, self.STAR, 4), 255, dtype=np.uint8)
    star[..., 3] = np.clip(330 * np.exp(-(xx**2 + yy**2) / 1.6), 0, 255)
    self._star = texture_from_pixels(star, self.STAR, self.STAR)
    self._twinklers = _field()[:TWINKLERS].tolist()

  def close(self) -> None:
    rl.unload_texture(self._picture)
    rl.unload_texture(self._star)

  def _draw_star(self, x: float, y: float, size: float, alpha: float) -> None:
    rl.draw_texture_ex(self._star, rl.Vector2(x - self.STAR * size / 2, y - self.STAR * size / 2), 0.0, size, rl.Color(*TWINKLE, round(255 * alpha)))

  def draw(self, rect: rl.Rectangle) -> None:
    rl.draw_texture_ex(self._picture, rl.Vector2(rect.x, rect.y), 0.0, 1.0, rl.WHITE)
    now = rl.get_time()
    for x, y, r, phase, a in self._twinklers:
      self._draw_star(rect.x + x, rect.y + y, 0.5 + 0.4 * r, a * (0.7 + 0.3 * np.sin(1.3 * now + phase)))

    u = (now % METEOR_EVERY - (METEOR_EVERY - METEOR_T)) / METEOR_T
    if u > 0:
      x, y = rect.x + 512 - 190 * u, rect.y + 74 + 80 * u
      for i in range(44):
        self._draw_star(x + 1.5 * i, y - 0.63 * i, 0.62 - 0.008 * i, min(5 * u, 1.0) * (1 - u)**0.5 * (1 - i / 44)**1.5)

  def cover(self, rect: rl.Rectangle, area: rl.Rectangle, alpha: float) -> None:
    """The sky over what was drawn in this area, to fade it in."""
    y0, y1 = max(area.y, rect.y), min(area.y + area.height, rect.y + rect.height)
    x0, x1 = max(area.x, rect.x), min(area.x + area.width, rect.x + rect.width)
    if x0 < x1 and y0 < y1:
      rl.draw_texture_pro(self._picture, rl.Rectangle(x0 - rect.x, y0 - rect.y, x1 - x0, y1 - y0), rl.Rectangle(x0, y0, x1 - x0, y1 - y0),
                          rl.Vector2(0, 0), 0.0, rl.Color(255, 255, 255, round(255 * alpha)))
