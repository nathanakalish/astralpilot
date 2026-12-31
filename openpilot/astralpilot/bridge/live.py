"""Says where the car is and how this device is, as often as the bridge wants to know: often only while somebody looks."""
import math
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.astralpilot.bridge.client import Bridge
from openpilot.astralpilot.bridge.remote_start import RemoteStart
from openpilot.cereal import log, messaging
from openpilot.common.constants import CV
from openpilot.common.hardware.hw import Paths

GPS = ("gpsLocationExternal", "gpsLocation")  # the better one first
FRESH = 5.0  # s: anything older says nothing about now
AGAIN = (1, 300)  # s
FIRST = 15.0  # s, if the bridge doesn't say
INTERFACES = {"wlan0": "wifi", "ppp0": "cellular", "wwan0": "cellular"}
NetworkType, NetworkStrength = log.DeviceState.NetworkType, log.DeviceState.NetworkStrength
Traffic = tuple[int, int]  # bytes received and sent


class DataUse:
  """Bytes since this began to count. The system's own counters begin again with every new connection of the modem"""

  def __init__(self, root: Path = Path("/sys/class/net")):
    self.root = root
    self.run = secrets.token_hex(4)
    self.sums = {"wifi": [0, 0], "cellular": [0, 0]}
    self.last = self.read()

  def read(self) -> dict[str, Traffic]:
    found = {}
    for interface in INTERFACES:
      try:
        received, sent = (int((self.root / interface / "statistics" / name).read_text()) for name in ("rx_bytes", "tx_bytes"))
        found[interface] = (received, sent)
      except (OSError, ValueError):  # not there now
        pass
    return found

  def count(self) -> None:
    now = self.read()
    for interface, traffic in now.items():
      before = self.last.get(interface, (0, 0))
      again = any(new < old for new, old in zip(traffic, before, strict=True))
      for i in range(2):
        self.sums[INTERFACES[interface]][i] += traffic[i] - (0 if again else before[i])
    self.last = now

  def describe(self) -> dict:
    return {"run": self.run, **self.sums}


def number(value: float, digits: int) -> float | None:
  return round(value, digits) if math.isfinite(value) else None


class Live:
  def __init__(self, model: Callable[[], str] = lambda: "", clock: Callable[[], float] = time.monotonic):
    """model: openpilot's name for the car"""
    self.model, self.clock = model, clock
    self.sm = messaging.SubMaster(["deviceState", "peripheralState", "selfdriveState", "astralpilotState", "carState", *GPS])
    self.data = DataUse()
    self.remote_start = RemoteStart(clock)
    self.next = 0.0
    self.told: tuple[bool, bool | None] | None = None  # whether it is on, and from afar

  def fresh(self, service: str) -> bool:
    return self.sm.seen[service] and time.monotonic() - self.sm.recv_time[service] < FRESH

  def position(self) -> dict | None:
    for service in GPS:
      gps = self.sm[service]
      if self.fresh(service) and gps.hasFix:
        return {"lat": round(gps.latitude, 6), "lon": round(gps.longitude, 6), "bearing": number(gps.bearingDeg, 0)}
    return None

  def doing(self) -> str:
    if self.fresh("selfdriveState") and self.sm["selfdriveState"].enabled:
      own = self.sm["astralpilotState"]
      steers = own.steering if self.fresh("astralpilotState") and own.steeringSeparate else True
      return "all" if steers else "speed"
    return "steering" if self.fresh("astralpilotState") and self.sm["astralpilotState"].steering else "nothing"

  def readings(self) -> dict:
    device, disk = self.sm["deviceState"], os.statvfs(Paths.log_root() if os.path.isdir(Paths.log_root()) else "/")
    known, on_air = self.fresh("deviceState"), device.networkType not in (NetworkType.none, NetworkType.ethernet)
    voltage = self.sm["peripheralState"].voltage / 1000 if self.fresh("peripheralState") else 0.0
    return {
      "temperature": number(device.maxTempC, 0) if known else None,
      "heat": {"overheated": "overheated", "critical": "critical"}.get(str(device.thermalStatus), "ok") if known else None,
      "free": disk.f_bavail * disk.f_frsize,
      "total": disk.f_blocks * disk.f_frsize,
      "battery": round(voltage, 1) if voltage > 5 else None,  # less: it isn't in a car
      "signal": str(device.networkStrength) if known and on_air and device.networkStrength != NetworkStrength.unknown else None,
    }

  def describe(self) -> dict:
    driving = self.fresh("deviceState") and self.sm["deviceState"].started
    car = self.sm["carState"] if driving and self.fresh("carState") else None
    doing = self.doing() if driving else "nothing"
    cruise = car.vCruiseCluster if car is not None and doing in ("all", "speed") else 0.0
    return {
      "driving": driving,
      "remote_start": self.remote_start.now,
      "doing": doing,
      "speed": number(car.vEgo, 1) if car is not None else None,
      "set_speed": number(cruise * CV.KPH_TO_MS, 2) if 0 < cruise < 250 else None,
      "position": self.position() if driving else None,
      "readings": self.readings(),
      "data": self.data.describe(),
    }

  def step(self, bridge: Bridge) -> None:
    """Once a second"""
    self.sm.update(0)
    self.data.count()
    if not self.fresh("deviceState"):
      return
    driving = self.sm["deviceState"].started
    now = (driving, self.remote_start.update(driving, self.model))
    if self.clock() < self.next and now == self.told:
      return
    again = bridge.live(self.describe())
    self.told = now
    self.next = self.clock() + min(max(again if again is not None else FIRST, AGAIN[0]), AGAIN[1])
