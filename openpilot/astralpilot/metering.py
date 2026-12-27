"""For whoever wants to move much data: only while the connection isn't metered."""
import time
from collections.abc import Callable

from openpilot.cereal import log
from openpilot.common.hardware import HARDWARE


class Metering:
  """Whether the connection is metered at this moment. NetworkMetered follows a change only after up to 10 s, and until then says no. The network type is quick
  to ask for, the rest isn't: on Wi-Fi it means reading files as root"""
  AGAIN = 10  # s

  def __init__(self, clock: Callable[[], float] = time.monotonic):
    self.clock = clock
    self.type: object = None
    self.metered, self.asked = True, 0.0

  def __call__(self) -> bool:
    now, network_type = self.clock(), HARDWARE.get_network_type()
    if network_type == log.DeviceState.NetworkType.none:
      self.type = None
      return True
    if network_type != self.type or now - self.asked > self.AGAIN:
      self.type, self.asked, self.metered = network_type, now, HARDWARE.get_network_metered(network_type)
    return self.metered
