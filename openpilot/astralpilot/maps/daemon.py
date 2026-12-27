"""Says which speed limit the road has, while the setting for it is on.

A daemon, as athenad: not one of the processes openpilot waits for. Without it, or without a map or GPS, there is no sign, and nothing else changes.
"""
import threading
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.astralpilot.maps.files import DIR, Files
from openpilot.astralpilot.maps.matcher import Fix, Matcher
from openpilot.astralpilot.maps.square import corner, name_of
from openpilot.astralpilot.metering import Metering
from openpilot.cereal import log, messaging
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

GPS = ("gpsLocationExternal", "gpsLocation")  # the better one first
STEP = 0.35  # s between two looks. GPS comes up to ten times a second
OLD = 5.0  # s: from then on the better GPS is gone
CHECK = 10.0  # s between two looks for something to download
ACCURATE = 15.0  # m. The first position of a drive can be 100 m off: all roads fit that


def wanted(params: Params) -> bool:
  return params.get("SpeedLimitSign", return_default=True) != 0


class Daemon:
  def __init__(self, params: Params, folder: Path = DIR, files: Files | None = None, clock: Callable[[], float] = time.monotonic):
    self.params, self.clock = params, clock
    self.files = files or Files(folder)
    self.matcher = Matcher()
    self.sm = messaging.SubMaster(list(GPS))
    self.pm = messaging.PubMaster(["astralpilotMap"])
    self.place = self.last_place()  # where to have maps for
    self.last_step = -STEP
    self.opened: tuple[str, int] | None = None  # which file is loaded, and from when it is

  def last_place(self) -> tuple[float, float] | None:
    """Of the last drive, so that a new map is there before the next one"""
    try:
      saved = self.params.get("LastGPSPosition")
      if saved:
        gps = messaging.log_from_bytes(saved, log.Event).gpsLocationExternal
        return (gps.latitude, gps.longitude) if gps.hasFix else None
    except Exception:
      cloudlog.exception("maps: last position")
    return None

  def open(self, lat: float, lon: float) -> None:
    """Has the right file loaded, if there is one. It may come, or be replaced, at any time"""
    square = self.matcher.square
    name = name_of(square.south, square.west) if square is not None and square.has(lat, lon, more=0.01) else name_of(*corner(lat, lon))
    try:
      which = (name, self.files.path(name).stat().st_ino)
    except OSError:  # not there
      which = (name, 0)
    if which != self.opened:
      self.matcher.use(self.files.load(name) if which[1] else None)
      self.opened = which

  def step(self) -> None:
    """Waits for GPS, up to a second"""
    self.sm.update(1000)
    now = self.clock()
    service = next((s for s in GPS if self.sm.seen[s] and now - self.sm.recv_time[s] < OLD), None)
    if service is None or not self.sm.updated[service] or now - self.last_step < STEP:
      return
    self.last_step = now
    gps = self.sm[service]
    msg = messaging.new_message("astralpilotMap", valid=True)
    out = msg.astralpilotMap
    if not gps.hasFix or gps.horizontalAccuracy > ACCURATE:
      out.state = "noPosition"
    else:
      self.place = (gps.latitude, gps.longitude)
      self.open(*self.place)
      fix = Fix(self.sm.logMonoTime[service] / 1e9, gps.latitude, gps.longitude, gps.bearingDeg, gps.speed, gps.horizontalAccuracy)
      out.speedLimit = self.matcher.update(fix) * CV.MPH_TO_MS
      out.state = "noMap" if self.matcher.square is None else "noRoad" if self.matcher.off_the_map else "road"
    self.pm.send("astralpilotMap", msg)

  def download(self, done: threading.Event) -> None:
    metered = Metering(self.clock)
    while not done.wait(CHECK):
      try:
        if self.place is not None:
          self.files.step(*self.place, metered())
      except Exception:
        cloudlog.exception("maps: unexpected error")

  def run(self) -> None:
    done = threading.Event()
    threading.Thread(target=self.download, args=(done,), daemon=True).start()
    try:
      checked = 0.0
      while True:
        if self.clock() - checked > 1.0:
          checked = self.clock()
          if not wanted(self.params):
            return
        self.step()
    finally:
      done.set()


def main() -> None:
  Daemon(Params()).run()
