import re
import subprocess
import sys
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.test import OpenpilotTestCase

ROOT = Path(BASEDIR)
TRANSLATIONS = sorted((ROOT / "openpilot/selfdrive/ui/translations").glob("app*.po*"))


class TestName(OpenpilotTestCase):
  def test_shown_texts_have_our_name(self):
    run = subprocess.run([sys.executable, str(ROOT / "scripts/rebrand.py"), "--check"], capture_output=True, text=True, check=False)
    assert run.returncode == 0, f"run scripts/rebrand.py, it would change:\n{run.stdout}{run.stderr}"

  def test_no_text_is_in_a_translation_twice(self):
    for path in TRANSLATIONS:
      texts = re.findall(r"^msgid .*", path.read_text(), re.MULTILINE)
      assert len(texts) == len(set(texts)), path.name

  def test_comma_keeps_its_words(self):
    onboarding = (ROOT / "openpilot/selfdrive/ui/mici/layouts/onboarding.py").read_text()
    for text in ("comma's Terms & Conditions", "helps improve openpilot for everyone", "openpilot limitations"):
      assert text in onboarding, text
    alerts = (ROOT / "openpilot/selfdrive/selfdrived/alerts_offroad.json").read_text()
    assert "comma" in alerts and "openpilot" not in alerts

  def test_readme_has_what_openpilot_asks_for(self):
    ours, theirs = (ROOT / ".github/README.md").read_text(), (ROOT / "README.md").read_text()
    for start in ("Any user of this software shall indemnify", "**THIS IS ALPHA QUALITY SOFTWARE", "YOU ARE RESPONSIBLE FOR COMPLYING", "NO WARRANTY",
                  "By using openpilot, you agree to"):
      line = next(l for l in theirs.splitlines() if start in l)
      assert line.strip("> ") in ours, start
