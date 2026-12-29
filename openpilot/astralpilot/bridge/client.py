"""Talks to an Astralpilot Bridge, a server of the owner's that keeps this device's drives. The bridge's own documentation has the protocol.

The code it shows for pairing has its addresses, the fingerprint of its certificate, and a secret that works once. From then on only a server with
that certificate is trusted, at whatever address; its name and dates don't matter, and this device's clock may be wrong.
"""
import base64
import contextlib
import dataclasses
import gzip
import hashlib
import http.client
import json
import math
import mmap
import re
import socket
import ssl
import struct
from collections.abc import Callable, Iterable
from typing import NamedTuple, Self
from urllib.parse import parse_qs, urlsplit

CONNECT_TIMEOUT = 5  # s, for each address
TIMEOUT = 30  # s without anything going in or out
HOLD = 75  # s: the bridge lets us wait for a request for 55
SOON = 5  # s: whoever asked for something waits 10 for us to take it, and then 10 for the answer
PIECE = 1 << 20  # bytes: a broken connection costs no more than this, and also on a slow one it gets there within TIMEOUT
LONGEST_ANSWER = 4 << 20  # bytes


class Unreachable(Exception):
  """No bridge at any address, or it is in trouble: try again later"""


class Full(Unreachable):
  """The bridge has no space left"""


class NotPaired(Exception):
  """The bridge doesn't know this device, or not any more"""


class Want(NamedTuple):
  """A file the bridge asks for"""
  name: str
  offset: int
  cellular: bool = False  # also over a metered connection: somebody asked for just this one


@dataclasses.dataclass
class Pairing:
  addresses: list[str]
  fingerprint: str
  token: str = ""

  @classmethod
  def load(cls, saved: object) -> Self | None:
    match saved:
      case {"addresses": [*addresses], "fingerprint": str(fingerprint), "token": str(token)} if addresses and token:
        return cls([str(a) for a in addresses], fingerprint, token)
    return None


def parse_code(text: str) -> tuple[Pairing, str]:
  """What a bridge's QR code says: who it is, and the secret to pair with. ValueError for any other code."""
  url = urlsplit(text)
  if (url.scheme, url.netloc) != ("astralpilot", "pair"):
    raise ValueError("not a bridge's code")
  query = parse_qs(url.query)
  if query.get("v") != ["1"]:
    raise ValueError("a newer kind of code")
  addresses, fingerprint, code = query.get("a", []), query.get("f", [""])[0], query.get("c", [""])[0]
  if not addresses or not re.fullmatch(r"[\w-]{43}", fingerprint, re.ASCII) or not code:
    raise ValueError("incomplete")
  return Pairing(addresses, fingerprint), code


class PinnedConnection(http.client.HTTPSConnection):
  def __init__(self, address: str, fingerprint: str):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # connect() looks at the certificate itself
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    super().__init__(address, timeout=CONNECT_TIMEOUT, context=context)
    self.fingerprint = fingerprint

  def connect(self) -> None:
    super().connect()
    certificate = self.sock.getpeercert(binary_form=True) or b""
    if base64.urlsafe_b64encode(hashlib.sha256(certificate).digest()).rstrip(b"=").decode() != self.fingerprint:
      self.close()
      raise ssl.SSLError("another server than the one it was paired with")
    self.sock.settimeout(TIMEOUT)


class Bridge:
  def __init__(self, pairing: Pairing, software: dict[str, str]):
    self.pairing, self.software = pairing, software
    self.addresses = list(pairing.addresses)
    self.connection: PinnedConnection | None = None

  def interrupt(self) -> None:
    """From another thread: ends a call that is waiting"""
    connection = self.connection
    if connection is not None and connection.sock is not None:
      with contextlib.suppress(OSError):
        connection.sock.shutdown(socket.SHUT_RDWR)

  def give_up(self) -> None:
    """Closes the connection and throws away what didn't get through. The system would go on sending it, and an old state could arrive after a newer one"""
    if self.connection is not None and self.connection.sock is not None:
      with contextlib.suppress(OSError):
        self.connection.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    self.close()

  def close(self) -> None:
    if self.connection is not None:
      self.connection.close()
      self.connection = None

  def _connected(self) -> PinnedConnection:
    if self.connection is not None:
      return self.connection
    problem: Exception | None = None
    for address in list(self.addresses):
      try:
        connection = PinnedConnection(address, self.pairing.fingerprint)
        connection.connect()
      except (OSError, ValueError, http.client.HTTPException) as e:  # ValueError: a name that can't be one
        problem = e
        continue
      self.addresses.sort(key=lambda a, best=address: a != best)  # the one that works goes first from now on
      self.connection = connection
      return connection
    raise Unreachable(str(problem))

  def call(self, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None, timeout: float = TIMEOUT) -> tuple[int, dict]:
    reused = self.connection is not None
    connection = self._connected()
    try:
      connection.sock.settimeout(timeout)
      connection.request(method, f"/link/v1{path}", body, {"Authorization": f"Bearer {self.pairing.token}", **(headers or {})})
      response = connection.getresponse()
      data = response.read(LONGEST_ANSWER + 1)
      if len(data) > LONGEST_ANSWER:
        raise ValueError("an endless answer")
      if response.will_close:
        self.close()
      answer = json.loads(data) if data else {}
      answer = answer if isinstance(answer, dict) else {}
    except (OSError, http.client.HTTPException, ValueError) as e:
      self.give_up()
      if reused and path in ("/sync", "/state", "/live"):  # the bridge ends a connection nobody used for a while. Saying these twice does no harm
        return self.call(method, path, body, headers, timeout)
      raise Unreachable(str(e)) from e
    if response.status == 401:
      raise NotPaired(answer.get("title", ""))
    return response.status, answer

  def pair(self, code: str, hardware_id: str, model: str) -> None:
    """Fills in the token. NotPaired if the code doesn't work any more."""
    body = {"code": code, "hardware_id": hardware_id, "model": model, "software": self.software}
    status, answer = self.call("POST", "/pair", json.dumps(body).encode(), {"Content-Type": "application/json"})
    if status == 403:
      raise NotPaired(answer.get("title", ""))
    match answer.get("token"):
      case str(token) if status == 201 and token:
        self.pairing.token = token
      case _:
        raise Unreachable(f"answered {status}")

  def sync(self, files: Iterable[tuple[str, int]] | None, metered: bool = False, videos: dict | None = None) -> tuple[list[str], list[Want]]:
    """Says which files are here, None for the same as last time, and the same for full videos. Returns (names the bridge has, what it wants)"""
    body: dict = {"software": self.software, "metered": metered}
    if files is not None:
      body["files"] = [{"name": name, "size": size} for name, size in files]
    if videos is not None:
      body["videos"] = videos
    status, answer = self.call("POST", "/sync", gzip.compress(json.dumps(body).encode()), {"Content-Type": "application/json", "Content-Encoding": "gzip"})
    if status != 200:
      raise Unreachable(f"answered {status}")
    try:
      return list(answer["have"]), [Want(w["name"], w["offset"], w.get("cellular") is True) for w in answer["want"]]
    except (KeyError, TypeError) as e:
      raise Unreachable("an answer that makes no sense") from e

  # Requests, see requests.py

  def tell(self, state: dict) -> None:
    status, _ = self.call("PUT", "/state", json.dumps(state).encode(), {"Content-Type": "application/json"}, SOON)
    if status != 204:
      raise Unreachable(f"answered {status}")

  def wait_for_request(self) -> str | None:
    status, answer = self.call("GET", "/requests", timeout=HOLD)
    if status not in (200, 204):
      raise Unreachable(f"answered {status}")
    name = answer.get("id")
    return name if isinstance(name, str) and re.fullmatch(r"[\w-]{1,64}", name, re.ASCII) else None

  def take(self, name: str) -> tuple[str, dict] | None:
    """(what to do, values). None if nobody waits for it any more. If the reply hangs for longer than somebody waits, this raises, and nothing is done"""
    status, answer = self.call("POST", f"/requests/{name}/take", timeout=SOON)
    match answer:
      case {"do": str(what), "values": dict(values)} if status == 200:
        return what, values
    return None

  def live(self, now: dict) -> float | None:
    """How the device is, see live.py. Returns in how many seconds the bridge wants to hear it again"""
    status, answer = self.call("PUT", "/live", json.dumps(now).encode(), {"Content-Type": "application/json"}, SOON)
    if status == 404:  # an older bridge doesn't want to know
      return math.inf
    if status != 200:
      raise Unreachable(f"answered {status}")
    match answer.get("again"):
      case int(again) | float(again):
        return again
    return None

  def picture(self, camera: str, jpeg: bytes) -> bool:
    """Whether somebody still looks"""
    status, answer = self.call("PUT", f"/picture?camera={camera}", jpeg, {"Content-Type": "image/jpeg"}, SOON)
    if status != 200:
      raise Unreachable(f"answered {status}")
    return answer.get("go_on") is True

  def answer(self, name: str, refused: str | None) -> bool:
    """False if it comes too late: nobody waits for it any more"""
    status, _ = self.call("POST", f"/requests/{name}/result", json.dumps({"refused": refused}).encode(), {"Content-Type": "application/json"}, SOON)
    return status == 204

  def send(self, name: str, data: bytes | mmap.mmap, offset: int, keep_going: Callable[[], bool] = lambda: True) -> bool:
    """The file from offset on. True if the bridge has all of it now. If not, the next sync says what is missing"""
    if offset >= len(data):  # it arrived before, and the bridge is still checking it
      return False
    digest = base64.b64encode(hashlib.sha256(data).digest()).decode()
    while offset < len(data):
      if not keep_going():
        return False
      piece = data[offset:offset + PIECE]
      status, _ = self.call("PUT", f"/files/{name}", piece, {
        "Content-Type": "application/octet-stream",
        "Content-Range": f"bytes {offset}-{offset + len(piece) - 1}/{len(data)}",
        "Repr-Digest": f"sha-256=:{digest}:",
      })
      if status == 507:
        raise Full
      if status != 204:  # whatever is wrong with this one, the next may be fine
        self.close()
        return False
      offset += len(piece)
    return True
