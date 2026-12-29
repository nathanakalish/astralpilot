"""Pictures of what the cameras see, while somebody looks at them over the bridge. The cabin camera only if CabinView allows it, which is changed in the car.

While the car is parked the cameras start for it, by LookAround (see processes.py), and stop when nobody looks any more and when the car is started. They draw
on the car's battery and warm the device up, so also after a while, and when either is in a bad way. While it is on, they run anyway.
"""
import io
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from msgq.visionipc import VisionIpcClient
from openpilot.astralpilot.bridge.client import SOON, Bridge, NotPaired, Unreachable
from openpilot.astralpilot.bridge.settings import Device
from openpilot.astralpilot.metering import Metering
from openpilot.cereal import log, messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.hardware import HARDWARE
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

NAME = "look"  # of its thread
CAMERAS = {"road": VisionStreamType.VISION_STREAM_NARROW_ROAD, "wide": VisionStreamType.VISION_STREAM_WIDE_ROAD, "cabin": VisionStreamType.VISION_STREAM_CABIN}
WHILE_PARKED, ALWAYS = 1, 2  # CabinView
LONGEST = 10 * 60  # s after somebody has asked
ALTOGETHER = 40 * 60  # s until the car was driven again
CHECK = 30  # s between two looks at heat and battery
START = 20.0  # s for the cameras to give a picture
SETTLE = 40  # frames until the exposure is right
FAILURES = 3  # in a row that the bridge doesn't take
LOW_BATTERY = 12.0  # V. At 11.8 the device switches itself off
ThermalStatus, NetworkType = log.DeviceState.ThermalStatus, log.DeviceState.NetworkType


def allowed(params: Params, driving: bool) -> list[str]:
  """The cameras somebody can look through"""
  cabin = params.get("CabinView", return_default=True)
  return [c for c in CAMERAS if c != "cabin" or cabin == ALWAYS or (cabin == WHILE_PARKED and not driving)]


def describe(params: Params) -> dict[str, list[str]]:
  return {"parked": allowed(params, False), "driving": allowed(params, True)}


def shrink(plane: np.ndarray, by: int) -> np.ndarray:
  """The mean of each square of by times by"""
  if by == 1:
    return plane
  height, width = plane.shape[0] // by * by, plane.shape[1] // by * by
  total = np.zeros((height // by, width // by), dtype=np.uint16)
  for row in range(by):  # five times as fast on the device as one sum over all of it
    for column in range(by):
      total += plane[row:height:by, column:width:by]
  return (total // by**2).astype(np.uint8)


def to_jpeg(buf: Any, by: int, quality: int) -> bytes:
  """buf: NV12, as the cameras give it. by: 1 or an even number, for a picture with that much less of each side"""
  from PIL import Image
  data = np.frombuffer(buf.data, dtype=np.uint8)
  y = data[:buf.uv_offset].reshape(-1, buf.stride)[:buf.height, :buf.width]
  uv = data[buf.uv_offset:buf.uv_offset + buf.stride * (buf.height // 2)].reshape(-1, buf.stride)[:, :buf.width]
  colors = [uv[:, i::2] for i in (0, 1)]  # half as many each way
  planes = [shrink(y, by), *(c.repeat(2, axis=0).repeat(2, axis=1) if by == 1 else shrink(c, by // 2) for c in colors)]
  height, width = (min(p.shape[i] for p in planes) for i in (0, 1))
  out = io.BytesIO()
  Image.merge("YCbCr", [Image.fromarray(p[:height, :width]) for p in planes]).save(out, "JPEG", quality=quality)
  return out.getvalue()


def finish(params: Params) -> None:
  """When the bridge's process ends, or begins after one that was killed: nobody looks any more"""
  for thread in threading.enumerate():
    if thread.name == NAME:
      thread.join(SOON + 1)
  params.put_bool("LookAround", False, block=True)
  params.put_bool("DisableDriverCameraIR", False, block=True)


def on_wifi() -> bool:
  return HARDWARE.get_network_type() in (NetworkType.wifi, NetworkType.ethernet)


class Look:
  def __init__(self, params: Params, bridge: Callable[[], Bridge], clock: Callable[[], float] = time.monotonic):
    self.params, self.bridge, self.clock = params, bridge, clock
    self.metered = Metering(clock)
    self.lock = threading.Lock()
    self.sm: messaging.SubMaster | None = None
    self.looked = 0.0  # s since the car was driven
    self.camera = "road"
    self.driving = False  # when somebody asked
    self.until = 0.0
    self.thread: threading.Thread | None = None

  def start(self, device: Device, values: dict) -> str | None:
    """Returns why not"""
    if values.get("camera") not in CAMERAS:
      return "That camera doesn't exist"
    driving = not device.off
    if values["camera"] not in allowed(self.params, driving):
      return "The cabin camera is only available while the car is off" if values["camera"] in allowed(self.params, False) else \
        "Cabin camera view is turned off on the device"
    if not driving and self.looked > ALTOGETHER:
      return "The cameras have run for 40 minutes since the last drive. To save the car's battery, they'll be available again after the next one"
    if (problem := self.problem(driving, wait=2)) is not None:
      return problem
    with self.lock:
      self.camera, self.driving, self.until = values["camera"], driving, self.clock() + LONGEST
      if self.thread is None:
        self.thread = threading.Thread(target=self.run, name=NAME, daemon=True)
        self.thread.start()
    return None

  def problem(self, driving: bool, wait: float = 0) -> str | None:
    if (sm := self.sm) is None:
      sm = self.sm = messaging.SubMaster(["deviceState", "peripheralState"])
    end = time.monotonic() + wait
    sm.update(0)
    while not all(sm.seen.values()) and time.monotonic() < end:
      sm.update(100)
    if sm.seen["deviceState"] and sm["deviceState"].thermalStatus >= ThermalStatus.overheated:
      return "The device is too hot right now"
    if not driving and sm.seen["peripheralState"] and 5 < sm["peripheralState"].voltage / 1000 < LOW_BATTERY:
      return "The car's battery is low"
    return None

  def stop(self, until: float | None = None) -> None:
    """until: only if nobody has asked again meanwhile"""
    with self.lock:
      if until in (None, self.until):
        self.until = 0.0

  def drove(self) -> None:
    self.looked = 0.0

  def wanted(self) -> bool:
    """Not over a start of the car, or its end: the cameras start again then"""
    driving = not self.params.get_bool("IsOffroad")
    return self.clock() < self.until and driving == self.driving and self.camera in allowed(self.params, driving)

  def run(self) -> None:
    bridge = self.bridge()
    try:
      while True:
        if not self.driving:
          self.params.put_bool("LookAround", True, block=True)
        until = self.until
        try:
          self.send_pictures(bridge)
        except NotPaired:
          self.stop(until)
        except Exception:
          cloudlog.exception("bridge: pictures")
          self.stop(until)
        with self.lock:  # somebody may have asked again a moment ago
          if not self.wanted():
            self.params.put_bool("LookAround", False, block=True)
            self.params.put_bool("DisableDriverCameraIR", False, block=True)
            self.thread = None
            return
    finally:
      bridge.close()

  def send_pictures(self, bridge: Bridge) -> None:
    camera, client, failures, started, last, checked = "", None, 0, self.clock(), self.clock(), self.clock()
    driving = self.driving
    while self.wanted() and self.driving == driving:  # asked again after the car was started, or stopped: run() begins anew then
      began, metered, until = self.clock(), self.metered(), self.until
      self.looked, last = self.looked + (0.0 if driving else began - last), began
      if began - checked > CHECK:
        checked = began
        if (not driving and self.looked > ALTOGETHER) or self.problem(driving) is not None:
          return self.stop(until)
      if client is None or camera != self.camera:
        camera = self.camera
        client = VisionIpcClient("camerad", CAMERAS[camera], True)
        if not driving:  # all cameras run then, and nobody needs light in the cabin for a look at the road
          self.params.put_bool("DisableDriverCameraIR", camera != "cabin", block=True)
      buf = client.recv(500) if client.is_connected() or client.connect(False) else None
      if buf is None or client.frame_id < SETTLE:
        if buf is None and began - started > START:
          cloudlog.error("bridge: no pictures from the camera")
          return self.stop(until)
        time.sleep(0.1)
        continue
      started = began
      try:
        # all of it is 100 KB, too much for a cellular connection that has to give it every second
        go_on = bridge.picture(camera, to_jpeg(buf, 1 if on_wifi() and not metered else 2, 60 if metered else 75))
        failures = 0
      except Unreachable:
        go_on, failures = True, failures + 1
      if not go_on or failures >= FAILURES:
        return self.stop(until)
      time.sleep(max((3.0 if metered else 1.0) - (self.clock() - began), 0.05))
    return None
