"""Astralpilot's version: on the home screen, in the software settings, on the About page and in update texts. openpilot's own (common/version.h) stays what
logs and comma's services go by.

Two numbers: the second goes up with every release, the first with a big step. CHANGELOG.md has a part for each.
"""
import os
import re

from openpilot.common.basedir import BASEDIR
from openpilot.common.version import get_version

VERSION = "0.1"


def read_version(basedir: str = BASEDIR) -> str:
  """The version of another copy, such as a downloaded update. openpilot's, if that copy has none of ours."""
  try:
    with open(os.path.join(basedir, "openpilot", "astralpilot", "version.py")) as f:
      if m := re.search(r'^VERSION = "([^"]+)"', f.read(), re.MULTILINE):
        return m[1]
  except FileNotFoundError:
    pass
  return get_version(basedir)
