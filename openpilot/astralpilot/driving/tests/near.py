import numpy as np


class approx:
  """x == approx(y): as good as equal"""
  def __init__(self, value, rel=1e-6, abs=1e-9):  # noqa: A002
    self.value, self.rel, self.abs = value, rel, abs

  def __eq__(self, other) -> bool:
    return np.allclose(other, self.value, rtol=self.rel, atol=self.abs)

  __hash__ = None  # type: ignore[assignment]

  def __repr__(self) -> str:
    return f"approx({self.value})"
