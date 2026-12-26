"""Talks to an Astralpilot Bridge, a server of the owner's that keeps this device's drives. The bridge's own documentation has the protocol.

The code it shows for pairing has its addresses, the fingerprint of its certificate, and a secret that works once. From then on only a server with
that certificate is trusted, at whatever address; its name and dates don't matter, and this device's clock may be wrong.
"""
import base64
import dataclasses
import gzip
import hashlib
import http.client
import json
import re
import ssl
from collections.abc import Callable, Iterable
from typing import Self
from urllib.parse import parse_qs, urlsplit

CONNECT_TIMEOUT = 5  # s, for each address
TIMEOUT = 30  # s without anything going in or out
PIECE = 1 << 20  # bytes: a broken connection costs no more than this, and also on a slow one it gets there within TIMEOUT
LONGEST_ANSWER = 4 << 20  # bytes


class Unreachable(Exception):
  """No bridge at any address, or it is in trouble: try again later"""


class Full(Unreachable):
  """The bridge has no space left"""


class NotPaired(Exception):
  """The bridge doesn't know this device, or not any more"""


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

  def call(self, method: str, path: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict]:
    reused = self.connection is not None
    connection = self._connected()
    try:
      connection.request(method, f"/link/v1{path}", body, {"Authorization": f"Bearer {self.pairing.token}", **headers})
      response = connection.getresponse()
      data = response.read(LONGEST_ANSWER + 1)
      if len(data) > LONGEST_ANSWER:
        raise ValueError("an endless answer")
      if response.will_close:
        self.close()
      answer = json.loads(data) if data else {}
      answer = answer if isinstance(answer, dict) else {}
    except (OSError, http.client.HTTPException, ValueError) as e:
      self.close()
      if reused and method == "POST":  # the bridge ends a connection nobody used for a while. Asking twice does no harm
        return self.call(method, path, body, headers)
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

  def sync(self, files: Iterable[tuple[str, int]] | None, metered: bool = False) -> tuple[list[str], list[tuple[str, int]]]:
    """Says which files are here, None for the same as last time. Returns (names the bridge has, (name, offset) of those it wants, none while metered)"""
    body: dict = {"software": self.software, "metered": metered}
    if files is not None:
      body["files"] = [{"name": name, "size": size} for name, size in files]
    status, answer = self.call("POST", "/sync", gzip.compress(json.dumps(body).encode()), {"Content-Type": "application/json", "Content-Encoding": "gzip"})
    if status != 200:
      raise Unreachable(f"answered {status}")
    try:
      return list(answer["have"]), [(w["name"], w["offset"]) for w in answer["want"]]
    except (KeyError, TypeError) as e:
      raise Unreachable("an answer that makes no sense") from e

  def send(self, name: str, data: bytes, offset: int, keep_going: Callable[[], bool] = lambda: True) -> bool:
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
