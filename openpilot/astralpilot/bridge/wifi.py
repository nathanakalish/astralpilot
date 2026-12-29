"""The Wi-Fi networks around, joining one and forgetting one, over the bridge.

Whoever joins one from afar can't come here when it goes wrong. So if the bridge can't be reached through the new network, the device goes back to how it was.
"""
import threading
import time
from collections.abc import Callable

from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.wifi_manager import SecurityType, WifiManager

LOOK = 6.0  # s for a first list of networks
IDLE = 90.0  # s without a question until it stops looking
JOIN = 25.0  # s to be connected
REACH = 45.0  # s after that to reach the bridge
TICK = 0.25  # s


class Wifi:
  def __init__(self, reach: Callable[[], bool], moved: Callable[[], None], clock: Callable[[], float] = time.monotonic):
    """reach: whether the bridge can be reached now, over a new connection. moved: is told that the old ones are dead"""
    self.reach, self.moved, self.clock = reach, moved, clock
    self.manager: WifiManager | None = None  # stays once it is there: making a new one takes seconds, and until then it knows no saved networks
    self.active = False
    self.asked = 0.0
    self.networks: list[dict] = []
    self.joining: str | None = None
    self.problem: str | None = None
    self.refused: set[str] = set()  # their password was wrong
    self.stopped = threading.Event()

  def describe(self) -> dict:
    return {"networks": self.networks, "joining": self.joining, "problem": self.problem}

  # The network service

  def use(self) -> WifiManager:
    self.asked = self.clock()
    if self.manager is None:
      self.manager = WifiManager()
      self.manager.add_callbacks(need_auth=self.refused.add)
    if not self.active:
      self.active = True
      self.manager.set_active(True)
    return self.manager

  def rest(self, driving: bool = False) -> None:
    """Called once a second"""
    if self.active and self.joining is None and (driving or self.clock() - self.asked > IDLE) and self.manager is not None:
      self.active, self.networks = False, []
      self.manager.set_active(False)

  def stop(self) -> None:
    self.stopped.set()
    if self.manager is not None:
      self.manager.set_active(False)

  def list_networks(self, manager: WifiManager) -> None:
    self.networks = [{"name": n.ssid, "strength": n.strength, "secure": n.security_type != SecurityType.OPEN,
                      "saved": manager.is_connection_saved(n.ssid), "connected": n.ssid == manager.connected_ssid}
                     for n in manager.networks if not n.is_tethering and n.security_type != SecurityType.UNSUPPORTED]

  # What somebody asks for

  def look(self) -> str | None:
    manager = self.use()
    start = asked_again = time.monotonic()
    while not manager.networks and time.monotonic() - start < LOOK:
      time.sleep(TICK)
      if time.monotonic() - asked_again > 1:  # at first it doesn't know its own hardware yet. The system may have a list already
        asked_again = time.monotonic()
        manager.set_active(True)
    self.list_networks(manager)
    return None if self.networks else "No Wi-Fi networks found"

  def allow_join(self, values: dict) -> str | None:
    """Returns why not"""
    name, password = values.get("name"), values.get("password")
    if self.joining is not None:
      return "This device is joining a network already"
    known = next((n for n in self.networks if n["name"] == name), None)
    if known is None:
      return "This device doesn't see that network"
    if known["connected"]:
      return "It is connected already"
    if known["secure"] and not known["saved"] and not password:
      return "This network needs a password"
    if password and not 8 <= len(password) <= 63:
      return "A Wi-Fi password has 8 to 63 characters"
    self.use()  # so it doesn't rest before it has begun
    return None

  def forget(self, values: dict) -> str | None:
    known = next((n for n in self.networks if n["name"] == values.get("name")), None)
    if known is None or not known["saved"]:
      return "This device doesn't know that network"
    if known["connected"] or self.joining is not None:
      return "Not while it is connected through it"
    manager = self.use()
    manager.forget_connection(known["name"], block=True)
    end = time.monotonic() + 2
    while manager.is_connection_saved(known["name"]) and time.monotonic() < end:
      time.sleep(TICK)
    self.list_networks(manager)
    return None

  def join(self, values: dict) -> None:
    """After the answer: the connection changes under it. In a thread of its own"""
    self.joining, self.problem = values["name"], None
    threading.Thread(target=self._join, args=(values["name"], values.get("password")), daemon=True).start()

  def _join(self, name: str, password: str | None) -> None:
    manager = self.use()
    before = manager.wifi_state.ssid if manager.wifi_state.ssid != name else None
    is_new = not manager.is_connection_saved(name)
    try:
      try:
        problem = self.try_to_join(manager, name, password, is_new)
      except Exception:
        cloudlog.exception("bridge: joining a Wi-Fi network")
        problem = f"{name} couldn't be joined"
      if problem is not None:
        cloudlog.warning("bridge: a Wi-Fi network couldn't be used")
        self.go_back(manager, name, before, is_new)
      self.problem = problem
      self.list_networks(manager)
    except Exception:
      cloudlog.exception("bridge: going back to the Wi-Fi network from before")
      self.problem = f"{name} couldn't be joined"
    finally:
      self.asked = self.clock()
      self.joining = None

  def try_to_join(self, manager: WifiManager, name: str, password: str | None, is_new: bool) -> str | None:
    """Returns why it can't be used"""
    def connected() -> bool:
      return manager.connected_ssid == name

    def refused() -> bool:
      return name in self.refused

    self.refused.discard(name)
    if not is_new:  # with the password it knows. Only if that is wrong with the new one, which takes the place of the saved one
      manager.activate_connection(name)
    if is_new or (not self.wait(connected, JOIN, refused) and refused() and password):
      self.refused.discard(name)
      manager.connect_to_network(name, password or "")
      self.wait(connected, JOIN, refused)
    if not connected():
      return f"The password for {name} is wrong" if refused() else f"{name} couldn't be joined"
    self.moved()
    return None if self.wait(self.reach, REACH) else f"The bridge can't be reached through {name}"

  def go_back(self, manager: WifiManager, name: str, before: str | None, is_new: bool) -> None:
    """To how it was. What was saved stays saved"""
    if is_new:
      manager.forget_connection(name, block=True)
    elif manager.wifi_state.ssid == name:  # it is connected, or still trying
      manager._deactivate_connection(name)
    if before is not None:
      manager.activate_connection(before, block=True)
      self.wait(lambda: manager.connected_ssid == before, JOIN)
    self.moved()

  def wait(self, done: Callable[[], bool], longest: float, failed: Callable[[], bool] = lambda: False) -> bool:
    end = self.clock() + longest
    while self.clock() < end and not failed():
      if self.manager is not None:
        self.manager.process_callbacks()
      if done():
        return True
      if self.stopped.wait(TICK):
        return False
    return False
