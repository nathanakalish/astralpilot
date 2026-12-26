"""Astralpilot's mark: a white star with four points."""
import numpy as np
import raylib_nb as rl

from openpilot.system.ui.lib.application import gui_app

WAIST = 0.17  # how thick it is on the diagonal, from the middle


def texture_from_pixels(rgba: np.ndarray, width: int, height: int, smooth: bool = True) -> rl.Texture:
  h, w = rgba.shape[:2]
  texture = rl.load_texture_from_image(rl.Image(None, w, h, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8))
  rl.update_texture(texture, np.ascontiguousarray(rgba))
  rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR if smooth else rl.TextureFilter.TEXTURE_FILTER_POINT)
  texture.width, texture.height = width, height  # logical, as gui_app.texture has it
  return texture


def star_texture(size: int, fill: float = 1.0) -> rl.Texture:
  """fill: how much of the size the star takes, the rest is an empty border"""
  scale = max(round(gui_app._scale * 2), 2)
  n = size * scale
  yy, xx = np.abs((np.mgrid[:n, :n].astype(np.float32) + 0.5) / (n / 2) - 1.0) / fill
  m, k = np.maximum(xx, yy), np.minimum(xx, yy)
  rgba = np.full((n, n, 4), 255, dtype=np.uint8)
  rgba[..., 3] = 230 * np.clip((WAIST * (1 - m) / (1 - WAIST) - k) * n * fill / 2 + 0.5, 0.0, 1.0)
  return texture_from_pixels(rgba, size, size)
