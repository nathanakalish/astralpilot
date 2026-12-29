"""The Wi-Fi networks around, joining one and forgetting one, over the bridge.

Whoever joins one from afar can't come here when it goes wrong. So if the bridge can't be reached through the new network, the device goes back to how it was.
"""
import threading
import time
from collections.abc import Callable

from openpilot.common.swaglog import cloudlog
from openpilot.system.ui.lib.wifi_manager import SecurityType, WifiManager

LOOK = 6.0  # s for a first list of networks
IDLE = 90.0  # s without a question until it lets go of the system's network service
JOIN = 25.0  # s to be connected
REACH = 45.0  # s after that to reach the bridge
TICK = 0.25  # s


class Wifi:
  def __init__(self, reach: Callable[[], bool], clock: Callable[[], float] = time.monotonic):
    self.reach, self.clock = reach, clock  # reach: whether the bridge can be reached now, over a new connection
    self.manager: WifiManager | None = None
    self.asked = 0.0
    self.networks: list[dict] = []
    self.joining: str | None = None
    self.problem: str | None = None
    self.stopped = threading.Event()

  def describe(self) -> dict:
    return {"networks": self.networks, "joining": self.joining, "problem": self.problem}

  # The network service

  def use(self) -> WifiManager:
    self.asked = self.clock()
    if self.manager is None:
      self.manager = WifiManager()
      self.manager.set_active(True)
    return self.manager

  def rest(self) -> None:
    """Called once a second"""
    if self.manager is not None and self.joining is None and self.clock() - self.asked > IDLE:
      manager, self.manager, self.networks = self.manager, None, []
      manager.stop()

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
    end = time.monotonic() + LOOK
    while not manager.networks and time.monotonic() < end:
      time.sleep(TICK)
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
    try:
      manager = self.use()
      before, was_saved = manager.connected_ssid, manager.is_connection_saved(name)
      refused: list[str] = []
      manager.add_callbacks(need_auth=refused.append)
      if password or not was_saved:
        manager.connect_to_network(name, password or "")
      else:
        manager.activate_connection(name)
      if not self.wait(lambda: manager.connected_ssid == name, JOIN, lambda: name in refused):
        problem = f"The password for {name} is wrong" if name in refused else f"{name} couldn't be joined"
      elif not self.wait(self.reach, REACH):
        problem = f"The bridge can't be reached through {name}"
      else:
        problem = None
      if problem is not None:
        if password or not was_saved:  # what was saved is gone by now, too
          manager.forget_connection(name, block=True)
        if before is not None:
          manager.activate_connection(before, block=True)
          self.wait(lambda: manager.connected_ssid == before, JOIN)
        cloudlog.warning("bridge: a Wi-Fi network couldn't be used")
      self.problem = problem
      self.list_networks(manager)
    except Exception:
      cloudlog.exception("bridge: joining a Wi-Fi network")
      self.problem = f"{name} couldn't be joined"
    finally:
      self.asked = self.clock()
      self.joining = None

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
