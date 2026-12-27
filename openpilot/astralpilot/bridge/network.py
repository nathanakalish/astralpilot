"""How this device reaches the internet, for the bridge's page. Only to look at: nothing here can be changed from afar."""
import contextlib
import time
from collections.abc import Callable

from openpilot.cereal import log
from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.comma.hardware import wpa_supplicant_cmd
from openpilot.common.params import Params

AGAIN = 10  # s between two looks
NetworkType = log.DeviceState.NetworkType
CELLULAR = {NetworkType.cell2G: "2G", NetworkType.cell3G: "3G", NetworkType.cell4G: "LTE", NetworkType.cell5G: "5G"}


def readable(ssid: str) -> str:
  r"""wpa_supplicant writes everything but ASCII as \xNN"""
  try:
    return ssid.encode().decode("unicode_escape").encode("latin-1").decode("utf-8", "replace")
  except (UnicodeDecodeError, UnicodeEncodeError):
    return ssid


def tailscale(params: Params) -> dict:
  """Never with the sign-in link"""
  state = params.get("TailscaleState") if params.get_bool("TailscaleEnabled") else None
  match state:
    case {"state": "on", "name": name, "ip": ip, "expires": expires}:
      return {"state": "on", "name": name or None, "address": ip or None, "sign_in_ends": expires or None}
    case {"state": "sign_in" | "approval"}:
      return {"state": "needs_sign_in", "name": None, "address": None, "sign_in_ends": None}
  return {"state": "off" if state is None else "not_connected", "name": None, "address": None, "sign_in_ends": None}


def describe(params: Params) -> dict:
  """Without the strength of the signal: it changes all the time, and each change would be sent"""
  network_type = HARDWARE.get_network_type()
  kind, name, address = "none", None, None
  if network_type == NetworkType.wifi:
    kind = "wifi"
    with contextlib.suppress(OSError):
      status = wpa_supplicant_cmd("STATUS")
      name, address = readable(status.get("ssid", "")) or None, status.get("ip_address")
  elif network_type == NetworkType.ethernet:
    kind = "ethernet"
  elif network_type in CELLULAR:
    kind = "cellular"
    operator = str(getattr(HARDWARE, "get_modem_state", dict)().get("operator") or "")
    name = None if operator.isdigit() else operator or None  # some carriers only have a number
  return {"kind": kind, "name": name, "technology": CELLULAR.get(network_type), "address": address, "metered": params.get_bool("NetworkMetered"),
          "tailscale": tailscale(params)}


class Network:
  """Remembers it for a while: whoever tells the bridge looks once a second"""
  def __init__(self, params: Params, clock: Callable[[], float] = time.monotonic):
    self.params, self.clock = params, clock
    self.last: dict = {}
    self.looked = -float("inf")

  def __call__(self) -> dict:
    if self.clock() - self.looked > AGAIN:
      self.last, self.looked = describe(self.params), self.clock()
    return self.last
