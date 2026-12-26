import re
import tempfile
from pathlib import Path

from openpilot.astralpilot.version import VERSION, read_version
from openpilot.common.basedir import BASEDIR
from openpilot.common.markdown import parse_markdown
from openpilot.common.test import OpenpilotTestCase


class TestVersion(OpenpilotTestCase):
  def test_version_and_changelog(self):
    assert re.fullmatch(r"\d+\.\d+", VERSION) and read_version() == VERSION
    notes = (Path(BASEDIR) / "CHANGELOG.md").read_text().split("\n\n", 1)[0]  # what the updater shows
    assert re.match(rf"Astralpilot {re.escape(VERSION)} \(20\d\d-\d\d-\d\d\)\n=+\n\* ", notes)
    assert f"<h1>Astralpilot {VERSION}" in parse_markdown(notes)

  def test_a_copy_without_ours(self):
    with tempfile.TemporaryDirectory() as d:
      (Path(d) / "openpilot/common").mkdir(parents=True)
      (Path(d) / "openpilot/common/version.h").write_text('#define COMMA_VERSION "1.2"\n')
      assert read_version(d) == "1.2"
      (Path(d) / "openpilot/astralpilot").mkdir()
      (Path(d) / "openpilot/astralpilot/version.py").write_text('"""Text."""\nVERSION = "7.8"  # a comment\n')
      assert read_version(d) == "7.8"
