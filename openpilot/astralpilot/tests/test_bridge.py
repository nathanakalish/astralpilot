import base64
import datetime
import gzip
import hashlib
import http.server
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from openpilot.astralpilot.bridge import client, link
from openpilot.astralpilot.bridge.client import Bridge, Pairing, Unreachable, parse_code
from openpilot.astralpilot.bridge.link import HANDED_OVER, Link, hardware_id
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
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
      want = [{"name": n, "offset": len(b.parts.get(n, b""))} for n in b.listed if n not in b.kept][:0 if asked["metered"] else 100]
      return self.answer(200, {"have": have, "want": want})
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

  do_POST = do_PUT = handle_call


class BridgeTest(OpenpilotTestCase):
  def setup_method(self):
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
    with mock.patch.object(Bridge, "sync", lambda *_: (["../../etc/passwd"], [("/dev/zero", 0), ("../secret", 0)])), \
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
    another = Link(self.params, self.root, lambda: self.now)  # after a restart, still out of reach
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
    code = "import os, sys, openpilot.astralpilot.bridge.__main__ as m; m.step_back(); " + \
           "print(os.nice(0), open('/proc/self/oom_score_adj').read().strip(), any('capnp' in x for x in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert int(out[0]) >= 10 and out[1:] == ["800", "False"]

  def test_nothing_of_it_gets_into_the_logs(self):
    with open(Path(link.__file__).parent.parent / "params_keys.inc") as f:
      lines = [line for line in f if '"Bridge' in line and "Pid" not in line]
    assert len(lines) == 3 and all("DONT_LOG" in line for line in lines)
