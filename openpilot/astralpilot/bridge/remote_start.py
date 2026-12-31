"""Whether the car is on because somebody started it from their phone. openpilot runs then as in a drive, with nobody in the car.

The car says so itself, until the driver takes over with the brake and the start button. It can't become one again before the car has been off.
"""
import time
from collections.abc import Callable
from typing import NamedTuple

from openpilot.cereal import messaging


class Sign(NamedTuple):
  address: int
  byte: int
  mask: int


SIGNS = {"SUBARU_IMPREZA_2020": Sign(0x330, 3, 0x80)}  # eight times a second. Measured in one of these cars, so others of its maker aren't in here
CAR = 0  # the bus
ENOUGH = 50  # of the newest messages, half a second of them
SURE = 10.0  # s, for a car that has just been turned on: only then not to have seen it says something


class RemoteStart:
  def __init__(self, clock: Callable[[], float] = time.monotonic):
    self.clock = clock
    self.can: messaging.SubSocket | None = None
    self.since = 0.0
    self.now: bool | None = None

  def read(self, sign: Sign) -> bool | None:
    """The newest one since the last time"""
    if self.can is None:
      self.can = messaging.sub_sock("can")
    for data in reversed(messaging.drain_sock_raw(self.can)[-ENOUGH:]):
      for frame in messaging.log_from_bytes(data).can:
        if frame.address == sign.address and frame.src == CAR and len(frame.dat) > sign.byte:
          return bool(frame.dat[sign.byte] & sign.mask)
    return None

  def update(self, started: bool, model: Callable[[], str]) -> bool | None:
    """Once a second. None: the car is off, or nobody knows"""
    if not started:
      self.can, self.now, self.since = None, None, 0.0
      return None
    self.since = self.since or self.clock()
    if self.now is False or (sign := SIGNS.get(model())) is None:
      self.can = None  # nothing more to learn in this drive
      return self.now
    seen = self.read(sign)
    if seen or (seen is False and (self.now or self.clock() - self.since > SURE)):
      self.now = seen
    return self.now
