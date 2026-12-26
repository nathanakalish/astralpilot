#!/usr/bin/env python3
"""Puts Astralpilot's name in the text it shows: screens, alerts, settings and translations.

Run it after bringing in a new openpilot release. A second run changes nothing, and --check only tells. Names in the code, paths, links, comments and copyright
notices stay as they are, and so does text that is about comma's openpilot itself or about comma's services.
"""
import argparse
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "Astralpilot"

# not in a path, link, module or handle; right after a \\n in the source it is. ASCII on purpose: some languages write the name without spaces around it
OLD = re.compile(r"(?:(?<=\\n)|(?<![A-Za-z0-9_./@-]))openpilot(?![A-Za-z0-9_]*[./-]?[A-Za-z0-9_/-])", re.IGNORECASE)

# text about comma's openpilot, its training data and its limitations
KEEP = re.compile("|".join((
  "data with comma helps", "training data uploads", "driving models", "learns to drive by watching", "upstream openpilot", "openpilot limitations",
)), re.IGNORECASE)
# comma's terms are comma's, and help with Astralpilot is not theirs to give: old phrase, new phrase, and the name its translations get
PHRASES = (
  ("accept the Terms & Conditions to use openpilot", f"accept comma's Terms & Conditions to use {NAME}", NAME),
  ("accept the Terms and Conditions to use openpilot", f"accept comma's Terms & Conditions to use {NAME}", NAME),
  ("accept the Terms and Conditions in order to use openpilot", f"accept comma's Terms and Conditions in order to use {NAME}", NAME),
  ("visit github.com/commaai/openpilot and join the community at discord.comma.ai.", "visit github.com/nathanakalish/astralpilot.", NAME),
  (" Read the release notes at blog.comma.ai.", "", NAME),
  ("Join discord.comma.ai.", "See github.com/nathanakalish/astralpilot.", NAME),
  ("Please contact comma.ai/support and share your device's Dongle ID for troubleshooting.", "Please report it at github.com/nathanakalish/astralpilot.", NAME),
)

PYTHON = ("openpilot/selfdrive/ui", "openpilot/system/ui", "openpilot/selfdrive/selfdrived/events.py",
          "openpilot/system/manager/build.py")
# the setup app comes with the OS and installs comma's openpilot
SKIP = re.compile(r"/tests?/|/(?:mici|tici)_setup\.py$|/lib/wifi_manager\.py$|/translations/|/installer/")
TITLES = {"openpilot/selfdrive/ui/layouts/home.py", "openpilot/selfdrive/ui/mici/layouts/home.py"}


def new_name(text: str, small: bool) -> str:
  """In small letters on the comma 4's labels, which have no capitals"""
  return NAME.lower() if small and text == text.lower() and len(text.split()) > 1 and not text.rstrip().endswith((".", "!", "?")) else NAME


def rebrand_text(text: str, name: str) -> str:
  for old, new, _ in PHRASES:
    text = text.replace(old, new)
  return text if KEEP.search(text) else OLD.sub(name, text)


def python_files():
  for path in PYTHON:
    p = ROOT / path
    for f in sorted(p.rglob("*.py")) if p.is_dir() else [p]:
      yield f, bool(SKIP.search("/" + f.relative_to(ROOT).as_posix()))


def literals(source: str):
  """String literals that are not docstrings, with where they are in the file: (start, end, value)"""
  tree = ast.parse(source)
  docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
          and n.body and isinstance(n.body[0], ast.Expr)}
  starts, at = [0], 0
  data = source.encode()
  for line in data.splitlines(keepends=True):
    at += len(line)
    starts.append(at)
  for n in ast.walk(tree):
    if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
      yield starts[n.lineno - 1] + n.col_offset, starts[n.end_lineno - 1] + n.end_col_offset, n.value


def rebrand_python(source: str, path: str, small_labels: set[str]) -> str:
  data = source.encode()
  for start, end, value in sorted(literals(source), reverse=True):
    if rebrand_text(value, NAME) == value:
      continue
    if value.lower() == "openpilot":  # a folder, but for the title of a home screen
      name = NAME.lower()
      if path not in TITLES:
        continue
    else:
      name = new_name(value, "/mici/" in path)
    if rebrand_text(value, name) == value:
      continue
    if name != NAME:
      small_labels.add(value)
    data = data[:start] + rebrand_text(data[start:end].decode(), name).encode() + data[end:]
  return data.decode()


def rebrand_translations(source: str, skip: set[str], small_labels: set[str]) -> str:
  out: list[str] = []
  seen: dict[str, int] = {}
  for entry in re.split(r"(?<=\n)\n+", source):
    lines = entry.split("\n")
    msgid, field = "", ""
    for line in lines:
      if m := re.match(r'(msgid|msgid_plural|msgstr(?:\[\d+])?) (".*")$', line):
        field = m[1]
        msgid += ast.literal_eval(m[2]) if field == "msgid" else ""
      elif line.startswith('"') and field == "msgid":
        msgid += ast.literal_eval(line)
    name = next((n for old, _, n in PHRASES if old in msgid), new_name(msgid, msgid in small_labels))
    if msgid and msgid not in skip and rebrand_text(msgid, name) != msgid:
      lines = [line if line.startswith("#") else rebrand_text(line, name) if line.startswith("msgid") else OLD.sub(name, line) for line in lines]
      msgid = rebrand_text(msgid, name)
    elif msgid and not OLD.search(msgid) and not KEEP.search(msgid):  # some languages name it where English doesn't
      lines = [line if line.startswith("#") else OLD.sub(NAME, line) for line in lines]

    if msgid and msgid in seen:  # two texts that only the name told apart: one entry, the one that is translated
      first = out[seen[msgid]].split("\n")
      where = [line for line in (*first, *lines) if line.startswith("#:")]
      if 'msgstr ""' in first and 'msgstr ""' not in lines:
        first = lines
      out[seen[msgid]] = "\n".join((*dict.fromkeys(where), *(line for line in first if not line.startswith("#:"))))
      continue
    seen[msgid] = len(out)
    out.append("\n".join(lines))
  return "\n".join(out)


def main() -> int:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--check", action="store_true", help="change nothing, fail if there is something to change")
  args = parser.parse_args()

  new: dict[Path, str] = {}
  skipped: set[str] = set()
  small_labels: set[str] = set()
  for f, skip in python_files():
    source = f.read_text()
    if not OLD.search(source) and "comma.ai" not in source:
      continue
    if skip:
      skipped |= {value for _, _, value in literals(source) if OLD.search(value)}
    else:
      new[f] = rebrand_python(source, f.relative_to(ROOT).as_posix(), small_labels)

  alerts = ROOT / "openpilot/selfdrive/selfdrived/alerts_offroad.json"
  new[alerts] = "".join(rebrand_text(line, NAME) for line in alerts.read_text().splitlines(keepends=True))
  for f in sorted((ROOT / "openpilot/selfdrive/ui/translations").glob("app*.po*")):
    new[f] = rebrand_translations(f.read_text(), skipped, small_labels)

  changed = [f for f, text in new.items() if text != f.read_text()]
  for f in changed:
    print(f.relative_to(ROOT))
    if not args.check:
      f.write_text(new[f])
  return int(args.check and bool(changed))


if __name__ == "__main__":
  sys.exit(main())
