"""Tells the bridge about this device's settings and software, and does what somebody asks for there, over a connection of its own.

It waits on the bridge until there is something. Whoever asked waits, too, but only for seconds: so nothing is done that isn't still wanted (take), and
nothing any more once the pairing was ended on the screen.
"""
import threading
import time
from collections.abc import Callable

from opendbc.car.structs import car
from openpilot.astralpilot.bridge import settings, software
from openpilot.astralpilot.bridge.client import Bridge, NotPaired, Pairing, Unreachable
from openpilot.astralpilot.bridge.network import Network
from openpilot.astralpilot.bridge.settings import Device
from openpilot.astralpilot.driving import is_ours
from openpilot.astralpilot.maps import choice
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

RETRY = (2, 10, 30, 60)  # s
LOOK = 1.0  # s between two looks at whether something has changed
BREATHER = 0.2  # s after each wait, so a bridge in trouble can't keep this busy


def this_device(params: Params) -> Device:
  if (data := params.get("CarParamsPersistent")) is None:
    return Device(params, False)
  CP = messaging.log_from_bytes(data, car.CarParams)
  controls_speed = params.get_bool("AlphaLongitudinalEnabled") if CP.alphaLongitudinalAvailable else CP.openpilotLongitudinalControl
  return Device(params, controls_speed, CP.alphaLongitudinalAvailable, is_ours(CP))


def state(device: Device, network: Network) -> dict:
  return {"settings": settings.describe(device), "software": software.describe(device), "network": network(), "maps": choice.describe(device.params)}


def do(device: Device, what: str, values: dict) -> str | None:
  """Returns why not"""
  match what:
    case "change_settings":
      return settings.change(device, values)
    case "choose_branch" | "check" | "download" | "install" | "go_back":
      return software.follow(device, what, values)
    case "change_maps":
      return choice.change(device.params, values)
  return "This version of Astralpilot can't do that"


def do_at_last(device: Device, what: str) -> None:
  """What restarts the device, only once the answer is there"""
  match what:
    case "install":
      time.sleep(1)
      software.restart(device)
    case "go_back":
      time.sleep(1)
      software.go_back(device)


class Requests:
  """Two threads: one waits for requests, the other notices when something has changed here"""

  def __init__(self, params: Params, pairing: Pairing, about: dict[str, str]):
    self.params, self.pairing = params, pairing
    self.waiter, self.teller = Bridge(pairing, about), Bridge(pairing, about)
    self.told: dict | None = None
    self.network = Network(params)
    self.stopped = threading.Event()
    self.threads = [threading.Thread(target=self.keep, args=(work, pause), daemon=True) for work, pause in ((self.listen, BREATHER), (self.tell, LOOK))]

  def start(self) -> None:
    for thread in self.threads:
      thread.start()

  def stop(self) -> None:
    self.stopped.set()
    self.waiter.interrupt()

  def wanted(self) -> bool:
    """link.py stops this, but it may be in the middle of a file when the pairing is ended"""
    return not self.stopped.is_set() and Pairing.load(self.params.get("BridgeLink")) == self.pairing

  def keep(self, work: Callable[[], None], pause: float) -> None:
    failures = 0
    while self.wanted():
      try:
        work()
        failures = 0
        self.stopped.wait(pause)
      except NotPaired:  # link.py notices as well, and ends all of it
        return
      except Exception as e:
        if not isinstance(e, Unreachable):
          cloudlog.exception("bridge: a request failed")
        self.told = None
        self.stopped.wait(RETRY[min(failures, len(RETRY) - 1)])
        failures += 1

  def tell(self) -> None:
    now = state(this_device(self.params), self.network)
    if now != self.told:
      self.teller.tell(now)
      self.told = now

  def listen(self) -> None:
    name = self.waiter.wait_for_request()
    if name is None or not self.wanted() or (request := self.waiter.take(name)) is None or not self.wanted():
      return
    what, values = request
    device = this_device(self.params)
    refused = do(device, what, values)
    cloudlog.event("bridge: request", what=what, settings=sorted(values), refused=refused)
    try:  # first, so whoever asked sees it at once. Over this connection, because the other one may have been quiet for too long
      self.waiter.tell(state(this_device(self.params), self.network))
    except Unreachable as e:  # the answer matters more
      cloudlog.warning(f"bridge: {e}")
    self.told = None  # the other thread may be sending an older state right now, so it looks again
    in_time = self.waiter.answer(name, refused)
    if refused is None and in_time and self.wanted():
      do_at_last(device, what)
