"""Pictures of what the road cameras see, while the car is parked and somebody looks at them over the bridge. Never the cabin camera.

The cameras start for it, by LookAround (see processes.py), and stop when nobody looks any more and when the car is started. They draw on the car's battery
and warm the device up, so also after a while, and when either is in a bad way.
"""
import io
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from msgq.visionipc import VisionIpcClient
from openpilot.astralpilot.bridge.client import SOON, Bridge, NotPaired, Unreachable
from openpilot.astralpilot.bridge.settings import ONLY_OFF, Device
from openpilot.astralpilot.metering import Metering
from openpilot.cereal import log, messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.hardware import HARDWARE
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

NAME = "look"  # of its thread
CAMERAS = {"road": VisionStreamType.VISION_STREAM_NARROW_ROAD, "wide": VisionStreamType.VISION_STREAM_WIDE_ROAD}
LONGEST = 10 * 60  # s after somebody has asked
ALTOGETHER = 40 * 60  # s until the car was driven again
CHECK = 30  # s between two looks at heat and battery
START = 20.0  # s for the cameras to give a picture
SETTLE = 40  # frames until the exposure is right
FAILURES = 3  # in a row that the bridge doesn't take
LOW_BATTERY = 12.0  # V. At 11.8 the device switches itself off
ThermalStatus, NetworkType = log.DeviceState.ThermalStatus, log.DeviceState.NetworkType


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
    self.until = 0.0
    self.thread: threading.Thread | None = None

  def start(self, device: Device, values: dict) -> str | None:
    """Returns why not"""
    if values.get("camera") not in CAMERAS:
      return "There is no such camera"
    if not device.off:
      return ONLY_OFF
    if self.looked > ALTOGETHER:
      return "The cameras ran for 40 minutes since the last drive. That is enough for the car's battery"
    if (problem := self.problem(wait=2)) is not None:
      return problem
    with self.lock:
      self.camera, self.until = values["camera"], self.clock() + LONGEST
      if self.thread is None:
        self.thread = threading.Thread(target=self.run, name=NAME, daemon=True)
        self.thread.start()
    return None

  def problem(self, wait: float = 0) -> str | None:
    if (sm := self.sm) is None:
      sm = self.sm = messaging.SubMaster(["deviceState", "peripheralState"])
    end = time.monotonic() + wait
    sm.update(0)
    while not all(sm.seen.values()) and time.monotonic() < end:
      sm.update(100)
    if sm.seen["deviceState"] and sm["deviceState"].thermalStatus >= ThermalStatus.overheated:
      return "This device is too warm right now"
    if sm.seen["peripheralState"] and 5 < sm["peripheralState"].voltage / 1000 < LOW_BATTERY:
      return "The car's battery is low"
    return None

  def stop(self) -> None:
    self.until = 0.0

  def drove(self) -> None:
    self.looked = 0.0

  def wanted(self) -> bool:
    return self.clock() < self.until and self.params.get_bool("IsOffroad")

  def run(self) -> None:
    bridge = self.bridge()
    try:
      while True:
        self.params.put_bool("LookAround", True, block=True)
        try:
          self.send_pictures(bridge)
        except NotPaired:
          self.stop()
        except Exception:
          cloudlog.exception("bridge: pictures")
          self.stop()
        with self.lock:  # somebody may have asked again a moment ago
          if not self.wanted():
            self.params.put_bool("LookAround", False, block=True)
            self.thread = None
            return
    finally:
      bridge.close()

  def send_pictures(self, bridge: Bridge) -> None:
    camera, client, failures, started, last, checked = "", None, 0, self.clock(), self.clock(), self.clock()
    while self.wanted():
      began, metered = self.clock(), self.metered()
      self.looked, last = self.looked + began - last, began
      if began - checked > CHECK:
        checked = began
        if self.looked > ALTOGETHER or self.problem() is not None:
          return self.stop()
      if client is None or camera != self.camera:
        camera = self.camera
        client = VisionIpcClient("camerad", CAMERAS[camera], True)
      buf = client.recv(500) if client.is_connected() or client.connect(False) else None
      if buf is None or client.frame_id < SETTLE:
        if buf is None and began - started > START:
          cloudlog.error("bridge: no pictures from the camera")
          return self.stop()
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
        return self.stop()
      time.sleep(max((3.0 if metered else 1.0) - (self.clock() - began), 0.05))
    return None
