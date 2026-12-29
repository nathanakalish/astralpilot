"""Says which speed limit and name the road has, and keeps the maps for it.

A daemon, as athenad: not one of the processes openpilot waits for. Without it, or without a map or GPS, there is no sign and no name, and
nothing else changes. It runs while somebody wants one of the two, has chosen regions to keep, or looks at the list of them.
"""
import threading
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.astralpilot.maps.choice import chosen_regions
from openpilot.astralpilot.maps.files import DIR, Files
from openpilot.astralpilot.maps.matcher import Fix, Matcher
from openpilot.astralpilot.maps.square import corner, name_of, speed_of
from openpilot.astralpilot.metering import Metering
from openpilot.cereal import log, messaging
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

GPS = ("gpsLocationExternal", "gpsLocation")  # the better one first
STEP = 0.35  # s between two looks. GPS comes up to ten times a second
OLD = 5.0  # s: from then on the better GPS is gone
CHECK = 10.0  # s between two looks for something to download
SOON = 1.0  # s until it notices what somebody has chosen
ACCURATE = 15.0  # m. The first position of a drive can be 100 m off: all roads fit that


def wanted(params: Params) -> bool:
  return params.get("SpeedLimitSign", return_default=True) != 0 or params.get_bool("StreetName") or bool(chosen_regions(params)) or params.get_bool("MapList")


class Daemon:
  def __init__(self, params: Params, folder: Path = DIR, files: Files | None = None, clock: Callable[[], float] = time.monotonic):
    self.params, self.clock = params, clock
    self.files = files or Files(folder)
    self.matcher = Matcher()
    self.sm = messaging.SubMaster(list(GPS))
    self.pm = messaging.PubMaster(["astralpilotMap"])
    self.place = self.last_place()  # where to have maps for
    self.last_step = -STEP
    self.shown: dict | None = None  # MapState
    self.opened: tuple[str, tuple[int, int] | None] | None = None  # which file is loaded, and its version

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
    which = (name, self.files.version(name))
    if which != self.opened:
      self.matcher.use(self.files.load(name) if which[1] is not None else None)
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
      number, out.speedLimitIsKmh = speed_of(self.matcher.update(fix))
      out.speedLimit = number * (CV.KPH_TO_MS if out.speedLimitIsKmh else CV.MPH_TO_MS)
      out.roadName = self.matcher.name
      out.state = "noMap" if self.matcher.square is None else "noRoad" if self.matcher.off_the_map else "road"
    self.pm.send("astralpilotMap", msg)

  def download_step(self, metered: bool) -> bool:
    """One file. Whether there may be more"""
    regions, cellular = chosen_regions(self.params), self.params.get_bool("MapsOverCellular")
    # somebody who only looks at the list gets no more than that
    on = bool(regions) or self.params.get("SpeedLimitSign", return_default=True) != 0 or self.params.get_bool("StreetName")
    came = self.files.step(self.place if on else None, regions, metered, cellular)
    now = {**self.files.describe(regions), "loading": came, "metered": metered}
    if now != self.shown:
      self.params.put("MapState", now, block=True)
      self.shown = now
    if cellular and now["here"] == now["size"] and chosen_regions(self.params) == regions:  # that was for these
      self.params.remove("MapsOverCellular")
    return came

  def download(self, done: threading.Event) -> None:
    metering, came, before, last = Metering(self.clock), False, None, -CHECK
    while not done.wait(0.0 if came else SOON):
      try:
        metered = metering()
        asked = (metered, chosen_regions(self.params), self.params.get_bool("MapsOverCellular"))
        if came or asked != before or self.clock() - last >= CHECK:
          before, last = asked, self.clock()
          came = self.download_step(metered)
      except Exception:
        came = False
        cloudlog.exception("maps: unexpected error")
    self.files.tidy(self.place, chosen_regions(self.params))  # this may end because the last region was taken off

  def run(self) -> None:
    done = threading.Event()
    downloads = threading.Thread(target=self.download, args=(done,), daemon=True)
    downloads.start()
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
      downloads.join()


def main() -> None:
  Daemon(Params()).run()
