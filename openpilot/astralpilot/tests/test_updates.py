"""An update that doesn't get going is taken back by itself."""
import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from openpilot.astralpilot import updates
from openpilot.astralpilot.bridge import device as this, software
from openpilot.astralpilot.bridge.requests import do, this_device
from openpilot.astralpilot.bridge.settings import ONLY_OFF
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase

GUARD = Path(BASEDIR) / "openpilot/astralpilot/updates/guard.sh"
GIT = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@b", "GIT_CONFIG_GLOBAL": "/dev/null"}
MANAGER, UI, PANDAD, ERROR, CAR_ON = "python3 ./manager.py", "openpilot.selfdrive.ui.ui", "openpilot.selfdrive.pandad.pandad", "python3 ./text.py oh", \
  "openpilot.selfdrive.selfdrived.selfdrived"
LAUNCH = "bash /data/openpilot/launch_chffrplus.sh"
ALL = {LAUNCH: 50, MANAGER: 100, UI: 200, PANDAD: 300}

# Stands in for pgrep: each question for the manager is the next look. A file per look has the lines "pid name", the last one stays
PGREP = """#!/bin/sh
read -r n < "$LOOKS/n"
case "$2" in *manager*) n=$((n + 1)); echo $n > "$LOOKS/n";; esac
[ -e "$LOOKS/$n" ] || n=last
while read -r pid name; do
  case "$2" in
    *manager*) case "$name" in *./manager.py*) echo "$pid";; esac;;
    *elfdrive*ui*ui) case "$name" in *selfdrive.ui.ui*) echo "$pid";; esac;;
    *pandad*) case "$name" in *selfdrive.pandad.pandad*) echo "$pid";; esac;;
    *text*) case "$name" in *./text.py*) echo "$pid";; esac;;
    *aunch_chffrplus*) case "$name" in *launch_chffrplus.sh*) echo "$pid";; esac;;
    *selfdrived*) case "$name" in *selfdrived.selfdrived*) echo "$pid";; esac;;
  esac
done < "$LOOKS/$n"
"""


# Which AGNOS starts next
ABCTL = """#!/bin/sh
case "$1" in
  --boot_slot) cat "$UPDATES_DATA/slot";;
  --set_active) echo "$2" > "$UPDATES_DATA/active"; echo "set 1 lun as boot lun";;
esac
"""


class TestGuard(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    folder = TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.data = Path(folder.name)
    self.now, self.here, self.staging = self.data / "openpilot", self.data / "updates", self.data / "safe_staging"
    (self.data / "params/d").mkdir(parents=True)
    (self.data / "bin").mkdir()
    (self.data / "bin/pgrep").write_text(PGREP)
    (self.data / "bin/reboot").write_text(f"#!/bin/sh\ntouch {self.data}/restarted\n")
    (self.data / "bin/abctl").write_text(ABCTL)
    (self.data / "bin/sudo").write_text('#!/bin/sh\nexec "$@"\n')
    self.system("20.8", "_a")
    for script in ("pgrep", "reboot", "abctl", "sudo"):
      (self.data / "bin" / script).chmod(0o755)
    self.old = self.make(self.now, "0.1")

  def system(self, version: str, slot: str) -> None:
    """The AGNOS that runs now"""
    (self.data / "VERSION").write_text(f"{version}\n")
    (self.data / "slot").write_text(f"{slot}\n")

  def make(self, folder: Path, version: str, system: str = "20.8") -> str:
    """A small copy of Astralpilot"""
    updates_folder = folder / "openpilot/astralpilot/updates"
    updates_folder.mkdir(parents=True)
    (folder / "openpilot/astralpilot/version.py").write_text(f'VERSION = "{version}"\n')
    (folder / "launch_env.sh").write_text(f'if [ -z "$AGNOS_VERSION" ]; then\n  export AGNOS_VERSION="{system}"\nfi\n')
    for name in ("launch_openpilot.sh", "launch_chffrplus.sh"):
      (folder / name).write_text("#!/bin/bash\n")
    (updates_folder / "guard.sh").write_bytes(GUARD.read_bytes())
    for script in (folder / "launch_openpilot.sh", folder / "launch_chffrplus.sh", updates_folder / "guard.sh"):
      script.chmod(0o755)
    for command in (["init", "-q", "-b", "dev"], ["add", "-A"], ["commit", "-qm", version]):
      subprocess.run(["git", *command], cwd=folder, check=True, env=os.environ | GIT)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=folder, text=True).strip()

  def run_guard(self, *arguments: str, looks: list[dict] | None = None, script: Path | None = None) -> subprocess.CompletedProcess:
    looks_folder = self.data / f"looks-{time.monotonic_ns()}"
    looks_folder.mkdir()
    for n, look in enumerate(looks := looks or [{}]):
      (looks_folder / ("last" if n == len(looks) - 1 else str(n))).write_text("".join(f"{pid} {name}\n" for name, pid in look.items()))
    (looks_folder / "n").write_text("-1\n")
    env = os.environ | {"UPDATES_DATA": str(self.data), "UPDATES_SLEEP": "0", "UPDATES_REBOOT": f"{self.data}/bin/reboot", "LOOKS": str(looks_folder),
                        "UPDATES_SYSTEM": f"{self.data}/VERSION", "AGNOS_VERSION": "what runs now",
                        "PATH": f"{self.data}/bin:{os.environ['PATH']}"}
    done = subprocess.run([script or self.here / "guard.sh", *arguments], env=env, timeout=120, check=False, capture_output=True, text=True)
    self.looked = int((looks_folder / "n").read_text()) + 1
    return done

  def swap(self, version: str = "0.2", system: str = "20.8") -> str:
    """As the launch script puts it in place"""
    new = self.make(self.staging / "finalized", version, system)
    self.now.rename(self.staging / "old_openpilot")
    (self.staging / "finalized").rename(self.now)
    return new

  def update(self, version: str = "0.2", system: str = "20.8") -> str:
    new = self.swap(version, system)
    assert self.keep() == 0
    return new

  def keep(self) -> int:
    return self.run_guard("keep", script=self.staging / "old_openpilot/openpilot/astralpilot/updates/guard.sh").returncode

  def before(self) -> dict | None:
    return updates.version_before(self.here, self.data / "VERSION")

  def commit(self) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.now, text=True).strip()

  @property
  def restarted(self) -> bool:
    return (self.data / "restarted").exists()

  def undone(self) -> dict | None:
    file = self.data / "params/d/UndoneUpdate"
    return json.loads(file.read_text()) if file.exists() else None

  def test_a_good_one_stays(self):
    new = self.update()
    assert self.before() == {"version": "0.1", "branch": "dev", "commit": self.old[:7]}
    building = [{LAUNCH: 50}] * 200  # it may build for a quarter of an hour
    self.run_guard("watch", looks=[*building, {MANAGER: 100}, ALL])
    assert self.looked == 201 + 1 + 18, "90 s in a row"
    assert self.commit() == new and not self.restarted and not (self.here / "pending").exists() and self.undone() is None
    assert self.before() is not None, "still there, for somebody who wants to go back"
    self.run_guard("watch")
    assert self.looked == 0, "nothing to watch any more"

  def test_it_does_not_start(self):
    for what, looks, after in (("it builds forever", [{LAUNCH: 50}], 540), ("its launch script ends at once", [{}], 12),
                               ("an error on the screen", [{LAUNCH: 50}, {LAUNCH: 50, ERROR: 7}], 25),
                               ("without a screen", [{MANAGER: 100, PANDAD: 300}], 120),
                               ("the screen starts again and again", [{**ALL, UI: 200 + i} for i in range(400)], 120)):
      with self.subTest(what):
        new = self.update()
        self.run_guard("watch", looks=looks)
        assert self.looked == after
        assert self.restarted and self.commit() == self.old
        assert self.undone() == {"version": "0.2", "commit": new, "why": "start"}
        assert not (self.here / "pending").exists() and self.before() is None
        self.run_guard("watch")
        assert self.looked == 0 and not (self.here / "undone").exists() and self.commit() == self.old, "all is quiet after that"
        (self.data / "restarted").unlink()

  def test_not_while_the_car_is_on(self):
    new = self.update()
    driving = {LAUNCH: 50, MANAGER: 100, PANDAD: 300, CAR_ON: 400}  # without a screen
    self.run_guard("watch", looks=[*[driving] * 300, {MANAGER: 100, PANDAD: 300}])
    assert self.looked == 301 and self.restarted and self.commit() == self.old != new

  def test_a_hiccup_is_no_reason(self):
    new = self.update()
    self.run_guard("watch", looks=[ALL, ALL, {**ALL, UI: 201}, {**ALL, ERROR: 9}, {**ALL, UI: 202}])
    assert not self.restarted and self.commit() == new

  def test_it_restarts_again_and_again(self):
    self.update()
    for start in range(1, 6):
      (self.here / "pending").write_text(f"{start - 1}\n")
      subprocess.run(["timeout", "-s", "KILL", "0.3", self.here / "guard.sh", "watch"], check=False,
                     env=os.environ | {"UPDATES_DATA": str(self.data), "UPDATES_SLEEP": "9", "PATH": f"{self.data}/bin:{os.environ['PATH']}"})
      assert (self.here / "pending").read_text() == f"{start}\n" and not self.restarted
    self.run_guard("watch")
    assert self.looked == 0 and self.restarted and self.commit() == self.old
    assert (undone := self.undone()) is not None and undone["why"] == "restarts"

  def test_one_watcher_is_enough(self):
    self.update()
    with open(self.here / "lock", "w") as lock:
      subprocess.run(["flock", "-n", str(lock.fileno())], pass_fds=[lock.fileno()], check=True)
      self.run_guard("watch")
    assert self.looked == 0 and (self.here / "pending").read_text() == "0\n"

  def test_the_script_of_the_version_before_counts(self):
    (self.staging / "finalized/openpilot/astralpilot/updates").mkdir(parents=True)
    broken = self.staging / "finalized/openpilot/astralpilot/updates/guard.sh"
    broken.write_text("nonsense")
    self.now.rename(self.staging / "old_openpilot")
    (self.staging / "finalized").rename(self.now)
    self.run_guard("keep", script=self.staging / "old_openpilot/openpilot/astralpilot/updates/guard.sh")
    assert (self.here / "guard.sh").read_bytes() == GUARD.read_bytes()
    self.run_guard("watch")
    assert self.restarted and self.commit() == self.old

  def test_going_back_and_forth(self):
    new = self.update()
    self.run_guard("watch", looks=[ALL])
    (self.staging / "finalized").mkdir(parents=True)
    (self.staging / "finalized/.overlay_consistent").touch()
    self.run_guard("back", "asked")
    assert self.restarted and self.commit() == self.old and not (self.staging / "finalized/.overlay_consistent").exists()
    assert self.undone() == {"version": "0.2", "commit": new, "why": "asked"}
    assert self.before() == {"version": "0.2", "branch": "dev", "commit": new[:7]}
    self.run_guard("back", "asked")
    assert self.commit() == new and self.undone() == {"version": "0.1", "commit": self.old, "why": "asked"}

  def test_the_next_update(self):
    """Once a new one runs, what was undone is history"""
    self.update()
    self.run_guard("watch")
    assert self.undone() is not None
    second = self.update("0.3")
    assert self.before() == {"version": "0.1", "branch": "dev", "commit": self.old[:7]}
    self.run_guard("watch", looks=[ALL])
    assert self.commit() == second and self.undone() is None

  def test_nothing_to_go_back_to(self):
    self.update()
    subprocess.run(["rm", "-rf", self.here / "before"], check=True)
    new = self.commit()
    self.run_guard("watch")
    assert self.commit() == new and not self.restarted and not (self.here / "pending").exists()
    assert self.before() is None

  def test_the_names_of_the_processes(self):
    """The real pgrep finds them as they are called on the device, and not the watcher itself"""
    patterns = [line.split("'")[1] for line in GUARD.read_text().splitlines() if "$(running '" in line]
    names = (MANAGER, UI, PANDAD, LAUNCH, ERROR, CAR_ON)
    for pattern, name in zip(patterns, names, strict=True):
      assert [n for n in (*names, "./pandad", "bash guard.sh watch", f"pgrep -f {pattern}") if re.search(pattern, n)] == [name]

  def test_an_update_that_could_not_even_start(self):
    good = self.staging / "finalized"
    self.make(good, "0.2")
    (good / ".overlay_consistent").touch()
    assert self.run_guard("check", str(good), script=GUARD).returncode == 0 and (good / ".overlay_consistent").exists()
    for name, content, mode in (("launch_chffrplus.sh", "<<<<<<< HEAD\nif\n", 0o755), ("launch_env.sh", "if [", 0o644),
                                ("launch_openpilot.sh", "#!/bin/bash\n", 0o644)):
      with self.subTest(name):
        before = (good / name).read_text(), (good / name).stat().st_mode
        (good / name).write_text(content)
        (good / name).chmod(mode)
        (good / ".overlay_consistent").touch()
        assert self.run_guard("check", str(good), script=GUARD).returncode == 1 and not (good / ".overlay_consistent").exists()
        (good / name).write_text(before[0])
        (good / name).chmod(before[1])

  def test_the_power_goes_while_it_keeps_the_one_before(self):
    """After whichever command: the next start finishes it, and half a version is never offered"""
    (self.data / "cut").write_text("set -T; done_=0; trap 'done_=$((done_ + 1)); [ $done_ -lt ${CUT:-9999} ] || kill -9 $$' DEBUG\n")
    ended = 0
    while True:
      ended += 1
      with self.subTest(ended):
        for folder in (self.now, self.here, self.staging):
          subprocess.run(["rm", "-rf", folder], check=True)
        self.make(self.now, "0.1")
        self.update("0.2")
        self.run_guard("watch", looks=[ALL])
        third = self.swap("0.3")
        with mock.patch.dict(os.environ, {"BASH_ENV": f"{self.data}/cut", "CUT": str(ended)}):
          whole = self.keep() == 0
        assert (before := self.before()) is None or before["version"] in ("0.1", "0.2")
        if (self.staging / "old_openpilot").exists():
          assert self.keep() == 0
        self.run_guard("watch", looks=[{LAUNCH: 50}, ALL])
        assert self.commit() == third and not self.restarted
        assert (before := self.before()) is not None and before["version"] == "0.2"
        self.run_guard("back", "start")
        assert self.restarted and "0.2" in (self.now / "openpilot/astralpilot/version.py").read_text()
        (self.data / "restarted").unlink()
      if whole:
        break
    assert ended > 15

  def test_an_update_over_one_that_never_ran(self):
    """Then the good one is still the one from before both"""
    self.update("0.2")
    self.update("0.3")
    assert self.before() == {"version": "0.1", "branch": "dev", "commit": self.old[:7]} and not (self.staging / "old_openpilot").exists()
    self.run_guard("watch")
    assert self.commit() == self.old

  def test_with_another_system(self):
    """An update brings a new AGNOS in the other slot. Going back starts the old one again, without a download"""
    new = self.update("0.2", system="21")
    self.system("21", "_b")
    assert self.before() is not None
    self.run_guard("back", "asked")
    assert self.commit() == self.old and (self.data / "active").read_text() == "0\n" and self.restarted
    self.system("20.8", "_a")
    assert self.before() is not None and (self.here / "before.os").read_text() == "21 _b\n"
    self.run_guard("back", "asked")
    assert self.commit() == new and (self.data / "active").read_text() == "1\n"

  def test_when_its_system_is_gone(self):
    new = self.update("0.2", system="21")
    self.system("21", "_b")
    updates.forget_system(self.here)  # the updater writes something else there
    assert self.before() is None
    assert self.run_guard("back", "asked").returncode == 1 and self.commit() == new and not self.restarted
    self.run_guard("watch")
    assert self.commit() == self.old and self.restarted and not (self.data / "active").exists(), "better comma's updater than one that doesn't run"

  def test_twice_at_once(self):
    self.update()
    with open(self.here / "back.lock", "w") as lock:
      subprocess.run(["flock", "-n", str(lock.fileno())], pass_fds=[lock.fileno()], check=True)
      new = self.commit()
      self.run_guard("back", "asked")
      assert self.commit() == new and not self.restarted

  def test_the_launch_script(self):
    """The whole swap, as launch_chffrplus.sh does it"""
    text = (Path(BASEDIR) / "launch_chffrplus.sh").read_text()
    swap = text.index('mv "${STAGING_ROOT}/finalized" "$DIR"')
    assert text.index("guard.sh\" check") < swap < text.index("agnos.py --verify system") < text.index("watch_update  #")
    assert text.index("watch_update  #") < text.index('exec "${LAUNCHER_LOCATION}"')
    assert text.index("guard.sh keep") < text.index("guard.sh watch") < text.index("function launch {")


class TestUndone(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.params = Params()
    self.commit = "0123456789abcdef0123456789abcdef01234567"

  def test_it_is_not_downloaded_again(self):
    assert not updates.is_undone(self.params, self.commit) and not updates.is_undone(self.params, "")
    self.params.put("UndoneUpdate", {"version": "0.2", "commit": self.commit, "why": "start"}, block=True)
    assert updates.is_undone(self.params, self.commit) and not updates.is_undone(self.params, self.commit[::-1])

  def test_the_driver_is_told(self):
    self.params.put("GitCommit", self.commit[::-1], block=True)
    for why, told in (("start", True), ("restarts", True), ("asked", False)):
      self.params.put("UndoneUpdate", {"version": "0.2", "commit": self.commit, "why": why}, block=True)
      updates.tell(self.params)
      alert = self.params.get("Offroad_UpdateUndone")
      assert (alert is not None) == told
      if told:
        assert alert["extra"] == "Astralpilot 0.2 (0123456)"
    self.params.put("UndoneUpdate", {"version": "0.2", "commit": self.commit, "why": "start"}, block=True)
    self.params.put("GitCommit", self.commit, block=True)
    updates.tell(self.params)
    assert self.params.get("Offroad_UpdateUndone") is None, "somebody put it in place by hand"

  def test_from_the_bridge(self):
    self.params.put_bool("IsOffroad", True, block=True)
    before = {"version": "0.1", "branch": "dev", "commit": "abcdef0"}
    device = this_device(self.params)
    assert software.describe(device)["before"] is None and software.describe(device)["undone"] is None
    assert do(device, "go_back", {}) == "There's no previous version to go back to"
    with mock.patch.object(updates, "version_before", return_value=before), mock.patch.object(updates, "go_back") as go_back:
      assert software.describe(device)["before"] == before
      assert do(device, "go_back", {}) is None
      go_back.assert_not_called()
      this.do(device, "go_back")
      go_back.assert_called_once()
      self.params.put_bool("IsOffroad", False, block=True)
      device = this_device(self.params)
      assert do(device, "go_back", {}) == ONLY_OFF
      this.do(device, "go_back")
      go_back.assert_called_once()
