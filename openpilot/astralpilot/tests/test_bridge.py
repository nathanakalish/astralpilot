import base64
import datetime
import gzip
import hashlib
import http.server
import json
import os
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from openpilot.astralpilot.bridge import client, link, network, requests, settings, software
from openpilot.astralpilot.bridge.client import Bridge, Pairing, Unreachable, Want, parse_code
from openpilot.astralpilot.bridge.link import HANDED_OVER, Link, hardware_id
from openpilot.astralpilot.bridge.requests import Requests, do, this_device
from openpilot.astralpilot.bridge.settings import ONLY_OFF
from openpilot.astralpilot.driving.limit_cruise import AUTOMATIC, Choice
from openpilot.astralpilot.maps import choice
from openpilot.cereal import log
from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.lib.prime_state import PrimeState, PrimeType
from openpilot.system.loggerd import xattr_cache
from openpilot.system.manager.process import DaemonProcess
from openpilot.system.manager.process_config import managed_processes

SOFTWARE = {"name": "Astralpilot", "version": "0.1", "branch": "dev"}
DRIVE, NEXT = "0000002a--1f3c5e7a9b", "0000002b--0123456789"
FINGERPRINT = "q3W0c1m0lH5r2uB9mXb7tS8d4ZQvY1kJx6nPpA0eKfI"


def make_certificate(folder: Path) -> tuple[Path, str]:
  """One that ran out long ago, for a name nobody asked for: neither may matter"""
  key = ec.generate_private_key(ec.SECP256R1())
  name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "somebody")])
  start = datetime.datetime(2001, 1, 1, tzinfo=datetime.UTC)
  cert = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1) \
    .not_valid_before(start).not_valid_after(start + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
  file = folder / "cert.pem"
  file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) +
                   cert.public_bytes(serialization.Encoding.PEM))
  digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).digest()
  return file, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class SmallBridge(http.server.ThreadingHTTPServer):
  """Does what link.yaml says, in memory"""
  daemon_threads = True

  def __init__(self, folder: Path):
    certificate, self.fingerprint = make_certificate(folder)
    super().__init__(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate)
    self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)
    self.code, self.token = "once", "ap_token"
    self.paired: dict | None = None
    self.kept: dict[str, bytes] = {}
    self.parts: dict[str, bytes] = {}
    self.listed: dict[str, int] = {}
    self.syncs: list[dict] = []
    self.puts: list[str] = []
    self.states: list[dict] = []
    self.asked: list[dict] = []  # what somebody wants done; taken from the front
    self.withdrawn = self.too_late = False  # when it is taken, when it is answered
    self.take_takes = 0.0  # s
    self.holds = 0.1  # s that somebody waits for nothing
    self.network = 0  # another one: the device has changed its network, and what waited before never hears anything
    self.quiet_too_long = False  # hang up after a state, as after 90 s without another
    self.results: list[dict] = []
    self.live: list[dict] = []
    self.again: float | None = 2
    self.pictures: list[tuple[str, bytes]] = []
    self.go_on = -1  # so many pictures are enough
    self.videos: dict = {}
    self.want_too: list[dict] = []  # full videos somebody asked for
    self.fail_with = 0  # answer everything with this
    self.refuse: dict[str, int] = {}  # these files get this status
    self.cut = -1  # close the connection after so many puts
    threading.Thread(target=self.serve_forever, daemon=True).start()

  @property
  def address(self) -> str:
    return f"127.0.0.1:{self.server_address[1]}"

  def text(self, *addresses: str) -> str:
    return "astralpilot://pair?v=1&" + "&".join(f"a={a}" for a in addresses or (self.address,)) + f"&f={self.fingerprint}&c={self.code}"

  def handle_error(self, request, client_address):
    pass  # broken connections are part of the tests


class Handler(http.server.BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"
  waits = False  # this connection is the one for requests

  def answer(self, status: int, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else b""
    self.send_response(status)
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def log_message(self, format, *args):  # noqa: A002
    pass

  def handle_call(self):
    b = self.server
    assert isinstance(b, SmallBridge)
    body = self.rfile.read(int(self.headers["Content-Length"] or 0))
    if b.fail_with:
      return self.answer(b.fail_with, {"type": "bridge_error", "title": "Broken", "status": b.fail_with})
    if self.path == "/link/v1/pair":
      asked = json.loads(body)
      if asked["code"] != b.code:
        return self.answer(403, {"type": "code_not_valid", "title": "This code no longer works", "status": 403})
      b.code, b.paired = "used", asked
      return self.answer(201, {"device_id": "dev_1", "token": b.token})
    if self.headers["Authorization"] != f"Bearer {b.token}":
      return self.answer(401, {"type": "not_paired", "title": "Not paired", "status": 401})
    if self.path == "/link/v1/sync":
      asked = json.loads(gzip.decompress(body))
      b.syncs.append(asked)
      if "files" in asked:
        b.listed = {f["name"]: f["size"] for f in asked["files"]}
      have = [n for n in b.listed if n in b.kept]
      b.videos = asked.get("videos", b.videos)
      want = [{"name": n, "offset": len(b.parts.get(n, b""))} for n in b.listed if n not in b.kept][:0 if asked["metered"] else 100]
      want += [w for w in b.want_too if w["name"] not in b.kept and (w.get("cellular") or not asked["metered"])]
      return self.answer(200, {"have": have, "want": want})
    if self.path == "/link/v1/state":
      if status := b.refuse.get("state"):
        return self.answer(status, {"type": "x", "title": "x", "status": status})
      b.states.append(json.loads(body))
      self.close_connection = b.quiet_too_long and not self.waits
      return self.answer(204)
    if self.path == "/link/v1/live":
      b.live.append(json.loads(body))
      return self.answer(200, {} if b.again is None else {"again": b.again})
    if self.path.startswith("/link/v1/picture"):
      b.pictures.append((self.path.partition("?")[2], body))
      return self.answer(200, {"go_on": len(b.pictures) != b.go_on})
    if self.path == "/link/v1/requests":
      self.waits = True
      end, network = time.monotonic() + b.holds, b.network
      while (not b.asked or b.network != network) and time.monotonic() < end:  # nothing gets through any more once that has changed
        time.sleep(0.01)
      return self.answer(200, {"id": "req_1"}) if b.asked else self.answer(204)
    if self.path == "/link/v1/requests/req_1/take":
      request = b.asked.pop(0)
      time.sleep(b.take_takes)
      return self.answer(410, {"type": "withdrawn", "title": "x", "status": 410}) if b.withdrawn else self.answer(200, request)
    if self.path == "/link/v1/requests/req_1/result":
      b.results.append(json.loads(body))
      return self.answer(410, {"type": "withdrawn", "title": "x", "status": 410}) if b.too_late else self.answer(204)
    name = self.path.removeprefix("/link/v1/files/")
    b.puts.append(name)
    if status := b.refuse.get(name, b.refuse.get("*")):
      return self.answer(status, {"type": "x", "title": "x", "status": status})
    if len(b.puts) == b.cut:
      self.close_connection = True
      self.connection.close()
      return None
    first, last, size = (int(x) for x in self.headers["Content-Range"].removeprefix("bytes ").replace("/", "-").split("-"))
    if first != len(b.parts.get(name, b"")) or last - first + 1 != len(body):
      return self.answer(409, {"type": "does_not_fit", "title": "Sync again", "status": 409})
    b.parts[name] = b.parts.get(name, b"") + body
    if last + 1 == size:
      data = b.parts.pop(name)
      assert self.headers["Repr-Digest"] == f"sha-256=:{base64.b64encode(hashlib.sha256(data).digest()).decode()}:"
      b.kept[name] = data
    return self.answer(204)

  do_GET = do_POST = do_PUT = handle_call


class BridgeTest(OpenpilotTestCase):
  def setup_method(self):
    self.prepare()

  def prepare(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name) / "realdata"
    self.root.mkdir()
    self.bridge = SmallBridge(Path(tmp.name))
    self.addCleanup(self.bridge.server_close)
    self.addCleanup(self.bridge.shutdown)
    self.params = Params()
    self.params.put_bool("IsOffroad", True, block=True)
    self.params.put("GitBranch", "dev", block=True)
    self.now = 1000.0
    self.network(log.DeviceState.NetworkType.wifi)
    xattr_cache._cached_attributes.clear()

  def network(self, network_type, metered: bool = False) -> None:
    """What the hardware says from now on"""
    self.asked = 0

    def get_metered(_):
      self.asked += 1
      return metered

    patch = mock.patch.multiple(link.HARDWARE, get_network_type=lambda: network_type, get_network_metered=get_metered)
    patch.start()
    self.addCleanup(patch.stop)

  def record(self, drive: str = DRIVE, minutes=(0,), size: int = 1000, lock: str = "", age: float = 3600) -> dict[str, bytes]:
    data = {}
    for minute in minutes:
      folder = self.root / f"{drive}--{minute}"
      folder.mkdir(exist_ok=True)
      for name in link.FILES:
        data[f"{folder.name}/{name}"] = content = os.urandom(size)
        (folder / name).write_bytes(content)
      if lock:
        (folder / lock).touch()
      for file in folder.iterdir():
        os.utime(file, (time.time_ns() / 1e9 - age, time.time_ns() / 1e9 - age))
    return data

  def link(self, paired: bool = True) -> Link:
    patch = mock.patch.object(link, "Requests")  # has its own tests
    patch.start()
    self.addCleanup(patch.stop)
    if paired:
      self.params.put("BridgeLink", {"addresses": [self.bridge.address], "fingerprint": self.bridge.fingerprint, "token": self.bridge.token}, block=True)
    return Link(self.params, self.root, lambda: self.now)

  def state(self) -> dict:
    return self.params.get("BridgeState") or {}


class TestCode(OpenpilotTestCase):
  def test_a_bridges_code(self):
    pairing, code = parse_code(f"astralpilot://pair?v=1&a=100.64.0.1:8471&a=%5Bfd7a::1%5D:8471&f={FINGERPRINT}&c=7hQm2vXw9TzLr4Nc")
    assert pairing == Pairing(["100.64.0.1:8471", "[fd7a::1]:8471"], FINGERPRINT) and code == "7hQm2vXw9TzLr4Nc"

  def test_other_codes(self):
    good = f"astralpilot://pair?v=1&a=x:1&f={FINGERPRINT}&c=x"
    changes = (("v=1", "v=2"), ("&a=x:1", ""), ("&c=x", ""), ("q3W0", "q3W"), ("q3W0", "é3W0"), ("pair", "else"))
    for text in ("", "https://comma.ai", "LPA:1$x$y", "astralpilot://[", *(good.replace(*change) for change in changes)):
      with self.assertRaises(ValueError):
        parse_code(text)

  def test_what_was_saved(self):
    saved = {"addresses": ["x:1"], "fingerprint": FINGERPRINT, "token": "t"}
    assert Pairing.load(saved) == Pairing(["x:1"], FINGERPRINT, "t")
    for broken in (None, [], {}, {**saved, "addresses": []}, {**saved, "token": ""}, {**saved, "token": 1}, {**saved, "fingerprint": None}):
      assert Pairing.load(broken) is None


class TestClient(BridgeTest):
  def client(self, *addresses: str, fingerprint: str = "") -> Bridge:
    return Bridge(Pairing(list(addresses or [self.bridge.address]), fingerprint or self.bridge.fingerprint, self.bridge.token), SOFTWARE)

  def test_only_the_bridge_from_the_code_is_trusted(self):
    with self.assertRaisesRegex(Unreachable, "another server"):
      self.client(fingerprint=FINGERPRINT).sync([])
    assert self.bridge.syncs == []  # it didn't even get the token

  def test_the_address_that_works_goes_first(self):
    bridge = self.client("127.0.0.1:1", "not a host:5", "nas..home:1", self.bridge.address)
    assert bridge.sync([]) == ([], [])
    assert bridge.addresses[0] == self.bridge.address and bridge.pairing.addresses[0] == "127.0.0.1:1"
    self.bridge.shutdown()
    bridge.close()
    with mock.patch.object(client, "CONNECT_TIMEOUT", 0.2), mock.patch.object(client, "TIMEOUT", 0.2), self.assertRaises(Unreachable):
      bridge.sync([])

  def test_a_connection_that_was_closed_meanwhile(self):
    bridge = self.client()
    bridge.sync([])
    assert bridge.connection is not None
    bridge.connection.sock.close()
    assert bridge.sync([]) == ([], [])
    self.bridge.quiet_too_long = True
    bridge.tell({"a": 1})
    bridge.tell({"a": 2})
    assert self.bridge.states == [{"a": 1}, {"a": 2}]

  def test_nothing_is_sent_on_after_it_gave_up(self):
    # what the system still holds could arrive after something newer
    bridge = self.client()
    bridge.sync([])
    assert bridge.connection is not None
    sock = bridge.connection.sock
    with mock.patch.object(bridge.connection, "getresponse", side_effect=TimeoutError), mock.patch.object(sock, "close"), self.assertRaises(Unreachable):
      bridge.take("req_1")
    assert struct.unpack("ii", sock.getsockopt(socket.SOL_SOCKET, socket.SO_LINGER, 8)) == (1, 0)
    sock.close()

  def test_trouble_in_the_bridge(self):
    self.bridge.fail_with = 500
    with self.assertRaisesRegex(Unreachable, "500"):
      self.client().sync([])
    assert not self.client().send("x", b"x", 0)  # the next file may be fine
    self.bridge.fail_with = 507
    with self.assertRaises(client.Full):
      self.client().send("x", b"x", 0)
    self.bridge.fail_with = 500
    with self.assertRaisesRegex(Unreachable, "500"):
      self.client().pair("once", "x", "comma 4")

  def test_a_large_file_goes_in_pieces(self):
    data = os.urandom(1000)
    with mock.patch.object(client, "PIECE", 300):
      assert self.client().send("a/b", data, 0)
      assert len(self.bridge.puts) == 4 and self.bridge.kept["a/b"] == data
      self.bridge.parts["a/c"] = data[:500]
      assert not self.client().send("a/c", data, 200)  # the bridge has another idea of where to go on
      assert self.client().send("a/c", data, 500) and self.bridge.kept["a/c"] == data
      assert not self.client().send("a/e", data, 1000) and "a/e" not in self.bridge.puts  # all there, but not checked yet: not ours to call done
      assert not self.client().send("a/d", data, 0, keep_going=lambda: len(self.bridge.parts.get("a/d", b"")) < 600)
      assert self.bridge.parts["a/d"] == data[:600]


class TestLink(BridgeTest):
  def test_pairing(self):
    link_ = self.link(paired=False)
    assert not link_.wanted()
    self.params.put("HardwareSerial", "a-serial", block=True)
    self.params.put("BridgeCode", self.bridge.text(), block=True)
    assert link_.wanted()
    link_.step()
    assert self.params.get("BridgeCode") is None and self.params.get("BridgeLink")["token"] == self.bridge.token
    assert self.bridge.paired is not None
    assert self.bridge.paired["hardware_id"] == hardware_id("a-serial") and "a-serial" not in json.dumps(self.bridge.paired)
    assert self.bridge.paired["software"] == {**SOFTWARE, "version": link.VERSION}
    assert self.state()["state"] == "on" and link_.wanted()

  def test_pairing_that_fails(self):
    link_ = self.link(paired=False)
    used = self.bridge.text()
    self.bridge.code = "another"
    for text, state in ((used, "refused"), ("nonsense", "refused"), (used.replace(self.bridge.address, "127.0.0.1:1"), "not_found")):
      self.params.put("BridgeCode", text, block=True)
      link_.step()
      assert self.state() == {"state": state} and not link_.wanted()

  def test_a_failed_pairing_keeps_the_one_before(self):
    link_ = self.link()
    self.params.put("BridgeCode", "nonsense", block=True)
    link_.step()
    assert link_.wanted() and self.bridge.syncs

  def test_everything_is_handed_over_once(self):
    data = self.record(minutes=(0, 1, 2))
    link_ = self.link()
    link_.step()
    assert self.bridge.kept == data
    assert self.state()["state"] == "on" and self.state()["files"] == 0
    link_.step()  # asks right away whether there is more
    assert len(self.bridge.syncs) == 2 and "files" not in self.bridge.syncs[1]
    link_.step()
    assert len(self.bridge.syncs) == 2
    self.now += link.SYNC
    more = self.record(minutes=(3,))
    link_.step()
    assert [f["name"] for f in self.bridge.syncs[2]["files"]] == list(more) and len(self.bridge.puts) == 12

  def test_after_a_restart_nothing_is_sent_again(self):
    self.record()
    self.link().step()
    xattr_cache._cached_attributes.clear()
    self.link().step()
    assert self.bridge.syncs[-1]["files"] == [] and len(self.bridge.puts) == 3

  def test_another_bridge_gets_everything(self):
    self.record()
    link_ = self.link()
    link_.step()
    self.bridge.kept.clear()
    file = str(self.root / f"{DRIVE}--0" / "qlog.zst")
    assert xattr_cache.getxattr(file, HANDED_OVER) == self.bridge.fingerprint[:16].encode()
    xattr_cache.setxattr(file, HANDED_OVER, b"another")
    self.now += link.SYNC
    link_.step()
    assert list(self.bridge.kept) == [f"{DRIVE}--0/qlog.zst"]

  def test_what_the_bridge_already_has_is_not_sent(self):
    self.bridge.kept = self.record()
    link_ = self.link()
    link_.step()
    assert self.bridge.puts == [] and self.state()["files"] == 0

  def test_metered(self):
    self.record()
    lte = log.DeviceState.NetworkType.cell4G
    self.network(lte, metered=True)
    link_ = self.link()
    for _ in range(3):
      link_.step()
      self.now += link.SYNC
    assert self.bridge.puts == [] and len(self.bridge.syncs) == 3 and "files" not in self.bridge.syncs[2]
    assert (self.state()["files"], self.state()["bytes"]) == (3, 3000)
    assert all(s["metered"] for s in self.bridge.syncs)
    self.network(log.DeviceState.NetworkType.none)  # a dead spot: the hardware says that no network isn't metered
    link_.step()
    assert self.bridge.puts == []
    self.now += link.SYNC
    self.network(log.DeviceState.NetworkType.wifi)
    link_.step()
    assert len(self.bridge.kept) == 3

  def test_from_wifi_to_cellular_in_the_middle(self):
    self.record(minutes=range(5))
    link_ = self.link()
    original = Bridge.send

    def send(*args):
      done = original(*args)
      if len(self.bridge.puts) == 4:
        self.network(log.DeviceState.NetworkType.cell4G, metered=True)
      return done

    with mock.patch.object(Bridge, "send", send):
      link_.step()
    assert len(self.bridge.puts) == 4

  def test_the_hardware_is_not_asked_all_the_time(self):
    metering = link.Metering(lambda: self.now)
    assert not any(metering() for _ in range(100)) and self.asked == 1
    self.now += link.Metering.AGAIN + 1
    assert not metering() and self.asked == 2

  def test_the_minute_that_is_being_recorded_is_left_alone(self):
    self.params.put_bool("IsOffroad", False, block=True)
    self.record(NEXT, minutes=(0,))
    self.record(NEXT, minutes=(1,), lock="rlog.lock")
    self.record(DRIVE, minutes=(5,), lock="qcamera.ts.lock")  # the power went in the drive before
    link_ = self.link()
    link_.step()
    assert {n.split("/")[0] for n in self.bridge.kept} == {f"{NEXT}--0", f"{DRIVE}--5"}

  def test_a_drive_that_is_being_recorded_with_a_lower_number(self):
    """The counter starts over when the settings are lost, and the drives stay"""
    self.params.put_bool("IsOffroad", False, block=True)
    self.record("00000000--0123456789", lock="rlog.lock", age=1)
    self.record(DRIVE)
    self.link().step()
    assert {n.split("/")[0] for n in self.bridge.kept} == {f"{DRIVE}--0"}

  def test_names_we_did_not_ask_about(self):
    self.record()
    link_ = self.link()
    with mock.patch.object(Bridge, "sync", lambda *_: (["../../etc/passwd"], [Want("/dev/zero", 0), Want("../secret", 0)])), \
         mock.patch.object(link, "setxattr") as mark:
      link_.step()
    assert not mark.called and self.bridge.puts == []

  def test_the_last_minute_after_a_power_cut(self):
    self.record(lock="rlog.lock", age=10)
    link_ = self.link()
    link_.step()
    assert self.bridge.kept == {}
    self.record(lock="rlog.lock", age=100)
    self.now += link.SYNC
    link_.step()
    assert len(self.bridge.kept) == 3

  def test_only_drives(self):
    self.record("boot")
    (self.root / "crash").mkdir()
    (self.root / f"{DRIVE}--0").mkdir()
    (self.root / f"{DRIVE}--0" / "qlog.zst").touch()  # empty
    (self.root / f"{DRIVE}--0" / "fcamera.hevc").write_bytes(b"x")
    self.link().step()
    assert self.bridge.syncs[0]["files"] == []

  def test_a_broken_connection(self):
    data = self.record(minutes=(0, 1))
    self.bridge.cut = 3
    link_ = self.link()
    link_.step()
    assert len(self.bridge.kept) == 2 and self.state()["state"] == "on"  # not worth a word yet
    link_.step()
    assert len(self.bridge.syncs) == 1
    self.now += link.RETRY[0]
    link_.step()
    assert self.bridge.kept == data

  def test_one_file_that_fails_does_not_hold_up_the_others(self):
    self.record(minutes=(0, 1))
    stuck = f"{DRIVE}--0/qlog.zst"
    self.bridge.parts[stuck] = b"x" * 1000  # the bridge says to start at its end
    link_ = self.link()
    link_.step()
    link_.step()
    assert len(self.bridge.kept) == 5 and self.state()["files"] == 1 and len(self.bridge.syncs) == 1  # and it isn't asked again and again
    assert xattr_cache.getxattr(str(self.root / stuck), HANDED_OVER) is None

  def test_out_of_reach_and_back(self):
    self.record()
    self.network(log.DeviceState.NetworkType.cell4G, metered=True)
    link_ = self.link()
    link_.step()
    self.bridge.fail_with = 503
    for wait in (link.SYNC, *link.RETRY, link.RETRY[-1]):
      self.now += wait - 1
      count = len(self.bridge.syncs)
      link_.step()
      self.now += 1
      link_.step()
      assert len(self.bridge.syncs) == count
    assert self.state()["state"] == "unreachable" and self.state()["files"] == 3 and self.state()["seen"] > 0
    another = Link(self.params, self.root, lambda: self.now)  # after a restart, still can't connect
    another.step()
    self.now += link.RETRY[0]
    another.step()
    assert self.state()["state"] == "unreachable" and self.state()["seen"] > 0
    self.bridge.fail_with = 0
    self.now += link.RETRY[-1]
    link_.step()
    assert self.state()["state"] == "on" and "files" in self.bridge.syncs[-1]  # all of them, to be sure

  def test_files_the_bridge_can_not_take(self):
    self.record(minutes=(0, 1))
    self.bridge.refuse = {f"{DRIVE}--0/qlog.zst": 500}
    link_ = self.link()
    link_.step()
    assert len(self.bridge.kept) == 5 and self.state()["state"] == "on" and self.state()["files"] == 1

  def test_the_bridge_is_full(self):
    self.record()
    self.bridge.refuse = {"*": 507}
    link_ = self.link()
    link_.step()
    assert self.state()["state"] == "full" and self.state()["files"] == 3 and len(self.bridge.puts) == 1
    link_.step()
    assert len(self.bridge.syncs) == 1
    self.bridge.refuse = {}
    self.now += link.RETRY[0]
    link_.step()
    assert self.state()["state"] == "on" and len(self.bridge.kept) == 3

  def test_removed_in_the_bridge(self):
    link_ = self.link()
    link_.step()
    self.bridge.token = "ap_another"
    self.now += link.SYNC
    link_.step()
    assert self.params.get("BridgeLink") is None and self.state() == {"state": "removed"} and not link_.wanted()

  def test_unpaired_here_while_sending(self):
    self.record(minutes=range(5))
    link_ = self.link()
    original = Bridge.send

    def send(*args):
      self.params.remove("BridgeLink")
      return original(*args)

    with mock.patch.object(Bridge, "send", send):
      link_.step()
    assert self.bridge.kept == {} and not link_.wanted()
    link_.step()
    assert link_.bridge is None

  def test_a_file_the_deleter_took(self):
    self.record(minutes=(0, 1))
    link_ = self.link()
    original = Bridge.sync

    def sync(*args):
      answer = original(*args)
      (self.root / f"{DRIVE}--0" / "qlog.zst").unlink()
      return answer

    with mock.patch.object(Bridge, "sync", sync):
      link_.step()
    assert len(self.bridge.kept) == 5
    self.now += link.SYNC
    link_.step()
    assert self.state()["files"] == 0

  def test_a_slow_bridge_still_hears_from_us_every_minute(self):
    self.record(minutes=range(4))
    link_ = self.link()
    original = Bridge.send

    def slow(*args):
      self.now += 25
      return original(*args)

    with mock.patch.object(Bridge, "send", slow):
      link_.step()
      assert len(self.bridge.kept) == 2
      link_.step()
    assert len(self.bridge.syncs) == 2

  def test_run_goes_on_after_an_error_and_ends_without_a_pairing(self):
    link_ = self.link()
    calls = []

    def step():
      calls.append(1)
      if len(calls) == 1:
        raise RuntimeError
      self.params.remove("BridgeLink")

    with mock.patch.object(link_, "step", step), mock.patch.object(link.time, "sleep"):
      link_.run()
    assert len(calls) == 2

  def test_the_daemon(self):
    process = managed_processes["bridge"]
    assert isinstance(process, DaemonProcess) and process.module == "openpilot.astralpilot.bridge"
    # openpilot doesn't wait for a daemon, and doesn't mind when it is gone
    wanted = process.should_run
    assert not wanted(True, self.params, None)
    self.params.put("BridgeCode", "x", block=True)
    assert wanted(False, self.params, None)

  def test_it_steps_back_before_it_loads_anything(self):
    code = "import os, sys, openpilot.astralpilot.background as m; m.step_back(); " + \
           "print(os.nice(0), open('/proc/self/oom_score_adj').read().strip(), any('capnp' in x for x in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert int(out[0]) >= 10 and out[1:] == ["800", "False"]

  def test_nothing_of_it_gets_into_the_logs(self):
    with open(Path(link.__file__).parent.parent / "params_keys.inc") as f:
      lines = [line for line in f if '"Bridge' in line and "Pid" not in line]
    assert len(lines) == 3 and all("DONT_LOG" in line for line in lines)


class TestMaps(BridgeTest):
  def setUp(self):
    super().setUp()
    self.enterContext(mock.patch.object(choice.files, "DIR", Path("/nowhere")))

  def test_until_the_list_has_come(self):
    assert choice.describe(self.params) is None and self.params.get_bool("MapList"), "it starts the daemon, which fetches it"
    assert do(this_device(self.params), "change_maps", {"regions": ["iowa"]}) is not None

  def test_choosing(self):
    countries = {"usa": {"size": 400, "sizes": {"iowa": 8, "new-york": 20}}, "canada": {"size": 50, "sizes": {"nova-scotia": 4}}}
    state = {"date": "2027-01-02", "countries": countries, "size": 0, "here": 0, "trouble": "", "loading": False, "metered": True}
    self.params.put("MapState", state, block=True)
    device = this_device(self.params)

    def now() -> dict:
      described = choice.describe(self.params)
      assert described is not None
      return described
    assert now()["state"] == "none" and now()["whole"] == {"id": "usa", "name": "All of the USA", "size": 400, "chosen": False}
    assert now()["regions"][1] == {"id": "new-york", "name": "New York", "size": 20, "chosen": False}
    usa, canada = now()["countries"]
    assert usa == {"name": "USA", "whole": now()["whole"], "regions": now()["regions"]}, "a bridge from before Canada looks for them where they were"
    assert canada == {"name": "Canada", "whole": {"id": "canada", "name": "All of Canada", "size": 50, "chosen": False},
                      "regions": [{"id": "nova-scotia", "name": "Nova Scotia", "size": 4, "chosen": False}]}
    assert choice.region_name("newfoundland-and-labrador") == "Newfoundland and Labrador"
    assert do(device, "change_maps", {"regions": ["canada", "nova-scotia"]}) is None and [r["chosen"] for r in now()["countries"][1]["regions"]] == [True]
    assert do(device, "change_maps", {"regions": []}) is None
    for wrong in ({}, {"regions": "iowa"}, {"regions": ["atlantis"]}, {"regions": [5]}, {"regions": ["iowa"], "cellular": 1}, {"regions": ["iowa"], "x": 1}):
      assert do(device, "change_maps", wrong) is not None and choice.chosen_regions(self.params) == []
    assert do(device, "change_maps", {"regions": ["new-york", "iowa", "iowa"]}) is None
    assert choice.chosen_regions(self.params) == ["new-york", "iowa"] and not self.params.get_bool("MapsOverCellular")
    self.params.put("MapState", {**state, "size": 28, "here": 8}, block=True)
    assert (now()["state"], now()["size"], now()["here"], now()["cellular"]) == ("cellular", 28, 8, False)
    assert do(device, "change_maps", {"regions": ["new-york", "iowa"], "cellular": True}) is None
    assert (now()["state"], now()["cellular"]) == ("loading", True)
    assert do(device, "change_maps", {"regions": ["iowa", "usa", "new-york"]}) is None
    assert choice.chosen_regions(self.params) == ["new-york", "iowa", "usa"], "in the order in which they were chosen"
    self.params.put_bool("MapsOverCellular", True, block=True)
    assert do(device, "change_maps", {"regions": ["iowa", "new-york"]}) is None and now()["cellular"], "one less: the leave still holds for the others"
    assert do(device, "change_maps", {"regions": ["iowa", "new-york"], "cellular": False}) is None and not now()["cellular"]
    self.params.put_bool("MapsOverCellular", True, block=True)
    assert do(device, "change_maps", {"regions": ["iowa", "new-york", "usa"]}) is None and not now()["cellular"], "one more: it was not for that"
    assert do(device, "change_maps", {"regions": []}) is None and now()["state"] == "none"


  def test_what_was_told_before_a_choice_is_not_about_it(self):
    index = {"version": 1, "release": "maps-2027-01-03", "date": "2027-01-02", "regions": {"iowa": ["N40W102"], "ohio": ["N42W102"]},
             "squares": {"N40W102": {"size": 7, "sha256": "x"}, "N42W102": {"size": 9, "sha256": "x"}}}
    with tempfile.TemporaryDirectory() as folder, mock.patch.object(choice.files, "DIR", Path(folder)):
      (Path(folder) / "index.json").write_text(json.dumps(index))
      told = {"regions": [], "date": "2027-01-02", "countries": {"usa": {"size": 16, "sizes": {"iowa": 7, "ohio": 9}}}, "size": 0, "here": 0, "trouble": "",
              "loading": False,
              "metered": True}
      self.params.put("MapState", told, block=True)
      device = this_device(self.params)
      for regions, size in ((["iowa"], 7), (["iowa", "usa"], 16), (["iowa"], 7)):
        assert do(device, "change_maps", {"regions": regions}) is None
        said = choice.describe(self.params)
        assert said is not None and (said["state"], said["size"], said["here"]) == ("cellular", size, 0), "nothing about the last choice"


class TestSettings(BridgeTest):
  def device(self, controls_speed: bool = False, **kw) -> settings.Device:
    return settings.Device(self.params, controls_speed, **kw)

  def values(self, device: settings.Device) -> dict:
    return {s["key"]: s["value"] for group in settings.describe(device) for s in group["settings"]}

  def test_all_or_nothing(self):
    device = self.device()
    before = self.values(device)
    assert before["ScreenTheme"] == "pleiades" and "LongitudinalPersonality" not in before
    assert settings.change(device, {"ScreenTheme": "standard", "IsMetric": True}) is None
    assert self.values(device) == {**before, "ScreenTheme": "standard", "IsMetric": True} and self.params.get("ScreenTheme") == 0
    for wrong in ({"IsMetric": False, "DongleId": "x"}, {"IsMetric": False, "ScreenTheme": "neon"}, {"IsMetric": "yes"},
                  {"IsMetric": False, "RoadViewColor": 1}, {"IsMetric": False, "LongitudinalPersonality": "relaxed"}):
      assert settings.change(device, wrong) == "This device doesn't have that setting"
      assert self.params.get_bool("IsMetric")

  def test_only_while_the_car_is_off(self):
    device = self.device()
    self.params.put_bool("IsOffroad", False, block=True)
    assert settings.change(device, {"IsMetric": True, "RecordAudio": True}) == ONLY_OFF and not self.params.get_bool("IsMetric")
    assert settings.change(device, {"IsMetric": True}) is None
    locked = {s["key"] for group in settings.describe(device) for s in group["settings"] if s["locked"]}
    assert locked == {"OpenpilotEnabledToggle", "RecordFront", "RecordAudio", "CabinView", "CommaConnection"}

  def test_commas_locks(self):
    self.params.put_bool("AlwaysOnDMLock", True, block=True)
    assert settings.change(self.device(), {"AlwaysOnDM": False}) == settings.LOCKED

  def test_a_car_whose_speed_openpilot_controls(self):
    device = self.device(controls_speed=True)
    assert self.values(device)["LongitudinalPersonality"] == "standard"
    assert self.values(device)["PathColors"] is True and "PathColors" not in self.values(self.device())
    assert settings.change(device, {"LongitudinalPersonality": "relaxed"}) is None and self.params.get("LongitudinalPersonality") == 2
    assert not this_device(self.params).controls_speed  # no car seen yet

  def test_cruise_at_the_speed_limit(self):
    device = self.device(controls_speed=True, own_driving=True)
    offsets = {"SpeedLimitOffset", "SpeedLimitOffsetUnit"}
    values = self.values(device)
    assert values["SpeedLimitCruise"] == "off" and not offsets & set(values)
    assert settings.change(device, {"SpeedLimitCruise": "automatic", "SpeedLimitOffset": "-10", "SpeedLimitOffsetUnit": "percent"}) is None, "all at once"
    assert offsets <= set(self.values(device)) and self.values(device)["SpeedLimitOffset"] == "-10"
    assert Choice.read(self.params) == Choice(AUTOMATIC, -10, True)
    for other in (self.device(controls_speed=True), self.device(own_driving=True)):
      assert not {"SpeedLimitCruise", *offsets} & set(self.values(other))
      assert settings.change(other, {"SpeedLimitOffset": "0"}) == "This device doesn't have that setting"

    self.params.put_bool("IsOffroad", False, block=True)
    for change in ({"SpeedLimitCruise": "off"}, {"SpeedLimitOffset": "0"}, {"SpeedLimitOffsetUnit": "mph"}, {"IsMetric": True}):
      assert settings.change(device, change) == ONLY_OFF, "nobody changes how fast the car goes under the driver"
    self.params.put_bool("IsMetric", True, block=True)
    assert settings.change(device, {"IsMetric": False}) == ONLY_OFF, "it would begin with that"
    self.params.put("SpeedLimitCruise", 0, block=True)
    assert settings.change(device, {"IsMetric": False}) is None

  def test_the_steerings_settings(self):
    names = {"LaneCentering", "SteeringWithoutCruise", "BlinkerPausesSteering"}
    assert not names & set(self.values(self.device(controls_speed=True)))
    device = self.device(own_driving=True)
    assert names <= set(self.values(device)) and self.values(device)["SteeringWithoutCruise"] is False
    self.params.put_bool("IsOffroad", False, block=True)
    for change in ({"BlinkerPausesSteering": False}, {"SteeringWithoutCruise": True}, {"LaneCentering": True}):
      assert settings.change(device, change) == ONLY_OFF, "nobody changes how the car steers under the driver"
    self.params.put_bool("IsOffroad", True, block=True)
    assert settings.change(device, {"SteeringWithoutCruise": True, "BlinkerPausesSteering": False}) is None
    assert self.params.get_bool("SteeringWithoutCruise") and not self.params.get_bool("BlinkerPausesSteering")
    assert "MatchSpeedometer" not in self.values(device) and "MatchSpeedometer" not in self.values(self.device(controls_speed=True))
    assert self.values(self.device(own_driving=True, controls_speed=True))["MatchSpeedometer"] is False

  def test_who_brakes_is_decided_on_the_device(self):
    assert "AlphaLongitudinalEnabled" not in self.values(self.device())
    device = self.device(could_control_speed=True)
    assert self.values(device)["AlphaLongitudinalEnabled"] is False
    for value in (True, False):
      assert settings.change(device, {"AlphaLongitudinalEnabled": value}) == settings.UNDER_DEVELOPER
    assert not self.params.get_bool("AlphaLongitudinalEnabled")

  def test_who_sees_the_cabin_is_decided_on_the_device(self):
    for value in ("always", "while parked"):
      assert settings.change(self.device(), {"CabinView": value}) == settings.IN_THE_CAR
    assert self.values(self.device())["CabinView"] == "off" and self.params.get("CabinView", return_default=True) == 0

  def test_the_connection_to_comma(self):
    device = self.device()
    assert self.values(device)["CommaConnection"] is True
    self.params.put_bool("IsOffroad", False, block=True)
    assert settings.change(device, {"CommaConnection": False}) == ONLY_OFF
    self.params.put_bool("IsOffroad", True, block=True)
    assert settings.change(device, {"CommaConnection": False}) is None and self.values(device)["CommaConnection"] is False

  def test_which_car(self):
    for fingerprint, alpha, own in (("SUBARU_IMPREZA_2020", True, True), ("SUBARU_OUTBACK", False, False), ("TOYOTA_RAV4_TSS2", False, False)):
      CP = car.CarParams.new_message(carFingerprint=fingerprint, alphaLongitudinalAvailable=alpha, openpilotLongitudinalControl=alpha)
      self.params.put("CarParamsPersistent", CP.to_bytes(), block=True)
      device = this_device(self.params)
      assert (device.controls_speed, device.could_control_speed, device.own_driving) == (False, alpha, own)
    self.params.put_bool("AlphaLongitudinalEnabled", True, block=True)
    CP = car.CarParams.new_message(carFingerprint="SUBARU_IMPREZA_2020", alphaLongitudinalAvailable=True)
    self.params.put("CarParamsPersistent", CP.to_bytes(), block=True)
    assert this_device(self.params).controls_speed

  def test_cellular_metered_is_there_when_the_screen_has_it(self):
    # it decides whether drives are sent over cellular
    self.params.put_bool("GsmMetered", True, block=True)
    assert settings.change(self.device(), {"GsmMetered": False}) is None and not self.params.get_bool("GsmMetered")
    for prime in PrimeType:
      self.params.put("PrimeType", int(prime), block=True)
      assert ("GsmMetered" in self.values(self.device())) == (not PrimeState().is_full_prime()), prime

  def test_nothing_that_could_cut_it_off(self):
    keys = {s.key for _, group in settings.GROUPS for s in group}
    assert not [k for k in keys if any(word in k for word in ("Tailscale", "Bridge", "Ssh", "Adb", "Roaming", "Apn", "Network", "Joystick", "Maneuver", "Do"))]


class TestNetwork(BridgeTest):
  def look(self) -> dict:
    return network.describe(self.params)

  def test_wifi(self):
    status = {"ssid": "Zo\\xc3\\xab", "ip_address": "192.168.1.23", "wpa_state": "COMPLETED"}
    with mock.patch.object(network, "wpa_supplicant_cmd", return_value=status):
      assert self.look() == {"kind": "wifi", "name": "Zoë", "technology": None, "address": "192.168.1.23", "metered": False,
                             "tailscale": {"state": "off", "name": None, "address": None, "sign_in_ends": None}}
    with mock.patch.object(network, "wpa_supplicant_cmd", side_effect=TimeoutError):  # just connecting
      assert (self.look()["kind"], self.look()["name"]) == ("wifi", None)
    assert network.readable("half \\x") == "half \\x"

  def test_cellular(self):
    self.params.put_bool("NetworkMetered", True, block=True)
    self.network(log.DeviceState.NetworkType.cell4G)
    for operator, name in (("T-Mobile", "T-Mobile"), ("310260", None), ("", None)):
      with mock.patch.object(network.HARDWARE, "get_modem_state", lambda operator=operator: {"operator": operator, "imei": "secret"}, create=True):
        seen = self.look()
      assert (seen["kind"], seen["name"], seen["technology"], seen["address"], seen["metered"]) == ("cellular", name, "LTE", None, True)
      assert "secret" not in str(seen)
    self.network(log.DeviceState.NetworkType.none)
    assert self.look()["kind"] == "none" and self.look()["technology"] is None

  def test_tailscale(self):
    self.params.put_bool("TailscaleEnabled", True, block=True)
    connected = {"state": "on", "name": "comma.example.ts.net", "ip": "100.64.0.1", "expires": "2027-06-24", "online": True}
    for state, told in ((connected, "on"), ({"state": "sign_in", "url": "https://login.tailscale.com/a/secret"}, "needs_sign_in"),
                        ({"state": "starting"}, "not_connected"), ({"state": "stopped"}, "not_connected")):
      self.params.put("TailscaleState", state, block=True)
      seen = self.look()["tailscale"]
      assert seen["state"] == told and "secret" not in str(seen)
    self.params.put("TailscaleState", connected, block=True)
    assert self.look()["tailscale"] == {"state": "on", "name": "comma.example.ts.net", "address": "100.64.0.1", "sign_in_ends": "2027-06-24"}
    self.params.put_bool("TailscaleEnabled", False, block=True)
    assert self.look()["tailscale"]["state"] == "off"

  def test_it_does_not_look_all_the_time(self):
    there = network.Network(self.params, clock=lambda: self.now)
    with mock.patch.object(network, "describe", side_effect=[{"a": 1}, {"a": 2}]):
      assert there() == there() == {"a": 1}
      self.now += network.AGAIN + 1
      assert there() == {"a": 2}


class TestSoftware(BridgeTest):
  def setup_method(self):
    self.prepare()
    self.device = settings.Device(self.params, False)
    self.signals: list[str] = []
    self.online = self.updater_runs = True
    for patch in (mock.patch.object(software, "signal_updater", self.signal), mock.patch.object(software, "system_time_valid", lambda: self.online),
                  mock.patch.object(software, "STARTS", 0.3)):
      patch.start()
      self.addCleanup(patch.stop)

  def signal(self, signal: str) -> bool:
    if signal != "0":
      self.signals.append(signal)
    return self.updater_runs

  def test_an_update(self):
    params = self.params
    now = software.describe(self.device)
    assert (now["version"], now["branch"], now["state"], now["branches"], now["update"], now["locked"]) == (software.VERSION, "dev", "idle", [], None, None)
    assert software.follow(self.device, "check", {}) is None and self.signals == ["SIGUSR1"]
    params.put("UpdaterState", "checking...", block=True)
    now = software.describe(self.device)
    assert (now["state"], now["progress"]) == ("busy", "Checking")
    assert software.follow(self.device, "download", {}) == software.NOT_NOW

    params.put("UpdaterState", "idle", block=True)
    params.put_bool("UpdaterFetchAvailable", True, block=True)
    assert software.describe(self.device)["state"] == "available"
    assert software.follow(self.device, "install", {}) == "There's nothing to install"
    assert software.follow(self.device, "download", {}) is None and self.signals[-1] == "SIGHUP"

    params.put_bool("UpdaterFetchAvailable", False, block=True)
    params.put_bool("UpdateAvailable", True, block=True)
    params.put("UpdaterCurrentDescription", "0.1 / dev / 382620f / Dec 26", block=True)
    params.put("UpdaterNewDescription", "0.2 / dev / 5df3948 / Dec 27", block=True)
    params.put("UpdaterNewReleaseNotes", b"<h1>Astralpilot 0.2 (2026-12-27)</h1>\n<ul>\n<li>One &amp; two</li>\n<li>A <b>third</b></li>\n</ul>", block=True)
    now = software.describe(self.device)
    assert (now["version"], now["commit"], now["state"]) == ("0.1", "382620f", "ready")
    assert now["update"] == {"version": "0.2", "branch": "dev", "commit": "5df3948", "notes": ["One & two", "A third"]}
    assert software.follow(self.device, "install", {}) is None and not params.get_bool("DoReboot")  # that comes last
    software.restart(self.device)
    assert params.get_bool("DoReboot")

  def test_the_plain_changelog(self):
    self.params.put("UpdaterNewReleaseNotes", b"Astralpilot 0.2 (2026-12-27)\n========================\n* One\n* Two\n", block=True)
    assert software.notes(self.params, "UpdaterNewReleaseNotes") == ["One", "Two"]

  def test_another_branch(self):
    self.params.put("UpdaterAvailableBranches", "dev,main", block=True)
    assert software.follow(self.device, "choose_branch", {"target_branch": "evil"}) == "That branch doesn't exist"
    assert software.follow(self.device, "choose_branch", {}) == "That branch doesn't exist" and self.signals == []
    assert software.follow(self.device, "choose_branch", {"target_branch": "main"}) is None
    assert self.params.get("UpdaterTargetBranch") == "main" and self.signals == ["SIGUSR1"]

  def test_never_while_the_car_is_on(self):
    self.params.put_bool("UpdateAvailable", True, block=True)
    self.params.put_bool("IsOffroad", False, block=True)
    assert software.describe(self.device)["locked"] == ONLY_OFF
    for step in ("check", "download", "install", "choose_branch"):
      assert software.follow(self.device, step, {"target_branch": "dev"}) == ONLY_OFF
    software.restart(self.device)  # started between the answer and the restart
    assert not self.params.get_bool("DoReboot") and self.signals == []

  def test_the_answer_says_what_the_updater_does(self):
    def starts():
      time.sleep(0.1)
      self.params.put("UpdaterState", "checking...", block=True)

    with mock.patch.object(software, "STARTS", 5.0):
      updater = threading.Thread(target=starts)
      updater.start()
      assert software.follow(self.device, "check", {}) is None
      assert software.describe(self.device)["state"] == "busy"
      updater.join()

  def test_an_updater_that_does_not_run(self):
    self.updater_runs = False
    self.params.put("UpdaterAvailableBranches", "dev,main", block=True)
    assert software.follow(self.device, "check", {}) == software.NO_UPDATER
    assert software.follow(self.device, "choose_branch", {"target_branch": "main"}) == software.NO_UPDATER and self.params.get("UpdaterTargetBranch") != "main"

  def test_an_update_that_is_ready_while_there_is_a_newer_one(self):
    for key in ("UpdateAvailable", "UpdaterFetchAvailable"):
      self.params.put_bool(key, True, block=True)
    assert software.describe(self.device)["state"] == "ready" and software.follow(self.device, "install", {}) is None
    self.params.put("UpdateFailedCount", 1, block=True)  # the updater throws it away then
    assert software.describe(self.device)["state"] == "failed" and software.follow(self.device, "install", {}) is not None

  def test_an_updater_that_was_stopped_at_its_work(self):
    self.params.put("UpdaterState", "downloading...", block=True)
    assert software.describe(self.device)["state"] == "busy"
    self.params.put_bool("IsOffroad", False, block=True)
    assert software.describe(self.device)["state"] == "idle"

  def test_offline(self):
    self.online = False
    assert software.follow(self.device, "check", {}) == "The device needs to be online first"


class TestRequests(BridgeTest):
  def setup_method(self):
    self.prepare()
    for patch in (mock.patch.object(requests, "LOOK", 0.05), mock.patch.object(requests, "RETRY", (0.05,))):
      patch.start()
      self.addCleanup(patch.stop)

  def start(self, token: str = "ap_token") -> Requests:
    pairing = {"addresses": [self.bridge.address], "fingerprint": self.bridge.fingerprint, "token": token}
    self.params.put("BridgeLink", pairing, block=True)
    running = Requests(self.params, Pairing(**pairing), SOFTWARE)
    running.start()
    self.addCleanup(running.stop)
    return running

  def until(self, done) -> None:
    end = time.monotonic() + 5
    while not done():
      assert time.monotonic() < end, "waited too long"
      time.sleep(0.01)

  def theme(self) -> str:
    return next(s["value"] for group in self.bridge.states[-1]["settings"] for s in group["settings"] if s["key"] == "ScreenTheme")

  def test_it_tells_what_changes_here(self):
    self.start()
    self.until(lambda: self.bridge.states)
    assert self.theme() == "pleiades" and self.bridge.states[0]["software"]["branch"] == "dev"
    time.sleep(0.2)
    assert len(self.bridge.states) == 1  # nothing new, nothing to say
    self.params.put("ScreenTheme", 0, block=True)
    self.until(lambda: self.theme() == "standard")

  def test_somebody_changes_a_setting(self):
    self.start()
    self.bridge.asked.append({"do": "change_settings", "values": {"ScreenTheme": "standard"}})
    self.until(lambda: self.bridge.results)
    assert self.bridge.results == [{"refused": None}] and self.params.get("ScreenTheme") == 0
    assert self.theme() == "standard"  # it was told before the answer
    self.bridge.asked.append({"do": "fly", "values": {}})
    self.until(lambda: len(self.bridge.results) == 2)
    assert "can't do that" in self.bridge.results[1]["refused"]

  def test_a_request_nobody_waits_for_any_more(self):
    self.bridge.withdrawn = True
    self.bridge.asked.append({"do": "change_settings", "values": {"ScreenTheme": "standard"}})
    self.start()
    self.until(lambda: not self.bridge.asked)
    time.sleep(0.2)
    assert self.params.get("ScreenTheme") != 0 and self.bridge.results == []

  def test_a_change_after_a_long_quiet_time(self):
    # the bridge has hung up on the connection for telling by then
    self.bridge.quiet_too_long = True
    self.start()
    self.until(lambda: self.bridge.states)
    self.bridge.asked.append({"do": "change_settings", "values": {"ScreenTheme": "standard"}})
    self.until(lambda: self.bridge.results)
    assert self.bridge.results == [{"refused": None}] and self.theme() == "standard"
    self.params.put("ScreenTheme", 1, block=True)
    self.until(lambda: self.theme() == "pleiades")

  def test_the_answer_comes_also_if_the_bridge_does_not_want_the_state(self):
    self.bridge.refuse["state"] = 400
    self.start()
    self.bridge.asked.append({"do": "change_settings", "values": {"ScreenTheme": "standard"}})
    self.until(lambda: self.bridge.results)
    assert self.params.get("ScreenTheme") == 0

  def test_a_reply_that_hangs_for_too_long(self):
    self.bridge.take_takes = 0.5
    with mock.patch.object(client, "SOON", 0.1):
      self.start()
      self.bridge.asked.append({"do": "change_settings", "values": {"ScreenTheme": "standard"}})
      self.until(lambda: not self.bridge.asked)
      time.sleep(0.8)
    assert self.params.get("ScreenTheme") != 0 and self.bridge.results == []

  def test_unpaired_on_the_screen(self):
    # link.py may be in the middle of a file, or the bridge may keep it busy: this ends all the same
    self.bridge.take_takes = 0.3
    running = self.start()
    self.bridge.asked.append({"do": "change_settings", "values": {"ScreenTheme": "standard"}})
    self.until(lambda: not self.bridge.asked)
    self.params.remove("BridgeLink")
    for thread in running.threads:
      thread.join(2)
      assert not thread.is_alive()
    assert self.params.get("ScreenTheme") != 0 and self.bridge.results == []

  def test_no_restart_after_everybody_has_left(self):
    self.params.put_bool("UpdateAvailable", True, block=True)
    self.bridge.too_late = True
    self.bridge.asked.append({"do": "install", "values": {}})
    with mock.patch.object(software, "restart") as restart:
      self.start()
      self.until(lambda: self.bridge.results)
      self.bridge.asked.append({"do": "fly", "values": {}})
      self.until(lambda: len(self.bridge.results) == 2)
    assert not restart.called

  def test_install_restarts_after_the_answer(self):
    order = []
    self.params.put_bool("UpdateAvailable", True, block=True)
    self.bridge.asked.append({"do": "install", "values": {}})
    with mock.patch.object(software, "restart", lambda _: order.append(len(self.bridge.results))):
      self.start()
      self.until(lambda: order)
    assert order == [1] and self.bridge.results == [{"refused": None}]

  def test_trouble_and_back(self):
    self.bridge.fail_with = 500
    self.start()
    time.sleep(0.2)
    self.bridge.fail_with = 0
    self.until(lambda: self.bridge.states)

  def test_it_stops_at_once(self):
    running = self.start()
    self.until(lambda: self.bridge.states)
    running.stop()
    for thread in running.threads:
      thread.join(2)
      assert not thread.is_alive()

  def test_removed_in_the_bridge(self):
    self.bridge.token = "ap_another"
    running = self.start()
    for thread in running.threads:
      thread.join(2)
      assert not thread.is_alive()

  def test_the_link_starts_and_ends_it(self):
    link_ = self.link()
    link_.step()
    running: Any = link_.requests
    assert running is not None and running.start.called
    self.params.remove("BridgeLink")
    link_.step()
    assert running.stop.called and link_.requests is None

  def test_what_is_asked_for_goes_to_the_right_place(self):
    device = this_device(self.params)
    self.params.put_bool("IsOffroad", False, block=True)
    assert do(device, "check", {}) == ONLY_OFF and do(device, "", {}) is not None
