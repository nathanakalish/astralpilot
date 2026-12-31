"""What a bridge can ask about and do from afar, beyond settings and drives: see specs in bridge/live.py, look.py and device.py."""
import io
import math
import os
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from typing import Any
from unittest import mock

import numpy as np
from PIL import Image

from msgq.visionipc import VisionIpcServer
from opendbc.car.structs import car
from openpilot.astralpilot import processes
from openpilot.astralpilot.bridge import client, link, live, look, requests
from openpilot.astralpilot.bridge import device as this
from openpilot.astralpilot.bridge.client import Bridge, Pairing, Unreachable, Want
from openpilot.astralpilot.bridge.link import by_drive
from openpilot.astralpilot.bridge.requests import this_device
from openpilot.astralpilot.bridge.settings import ONLY_OFF
from openpilot.astralpilot.tests.test_bridge import DRIVE, NEXT, SOFTWARE, BridgeTest
from openpilot.cereal import log, messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.pandad import can_list_to_can_capnp
from openpilot.system.manager.process_config import managed_processes

ThermalStatus, NetworkType = log.DeviceState.ThermalStatus, log.DeviceState.NetworkType


class TestFullVideo(BridgeTest):
  def videos(self, minutes, drive: str = DRIVE) -> dict[str, bytes]:
    data = {}
    for minute in minutes:
      for name in link.VIDEOS:
        data[f"{drive}--{minute}/{name}"] = content = os.urandom(3000)
        (self.root / f"{drive}--{minute}" / name).write_bytes(content)
    return data

  def test_in_few_words(self):
    assert by_drive([]) == {}
    paths = [f"{DRIVE}--{m}/fcamera.hevc" for m in (11, 0, 1, 2, 9, 10, 5)] + [f"{DRIVE}--3/ecamera.hevc", f"{NEXT}--0/fcamera.hevc"]
    assert by_drive(paths) == {DRIVE: {"fcamera.hevc": "0-2,5,9-11", "ecamera.hevc": "3"}, NEXT: {"fcamera.hevc": "0"}}

  def test_only_what_somebody_asks_for(self):
    self.record(minutes=(0, 1))
    data = self.videos((0, 1))
    (self.root / f"{DRIVE}--1" / "dcamera.hevc").write_bytes(b"the cabin")
    link_ = self.link()
    link_.step()
    assert self.bridge.videos == {DRIVE: {"ecamera.hevc": "0-1", "fcamera.hevc": "0-1"}}
    assert not any("hevc" in name for name in self.bridge.kept) and len(self.bridge.kept) == 6
    name = f"{DRIVE}--1/fcamera.hevc"
    self.bridge.want_too = [{"name": f"{DRIVE}--1/dcamera.hevc", "offset": 0}, {"name": "../../secret", "offset": 0}, {"name": name, "offset": 0}]
    self.now += 61
    with mock.patch.object(client, "PIECE", 1000):
      link_.step()
    assert self.bridge.kept[name] == data[name] and self.bridge.puts.count(name) == 3
    assert not any("dcamera" in p or "secret" in p for p in self.bridge.puts), "only what it said it has"

  def test_the_list_is_told_once(self):
    self.record(minutes=(0,))
    self.videos((0,))
    link_ = self.link()
    link_.step()
    self.now += 61
    link_.step()
    assert "videos" in self.bridge.syncs[0] and "videos" not in self.bridge.syncs[-1]
    (self.root / f"{DRIVE}--0/fcamera.hevc").unlink()
    self.now += 61
    link_.step()
    assert self.bridge.syncs[-1]["videos"] == {DRIVE: {"ecamera.hevc": "0"}}
    self.bridge.fail_with = 500
    self.now += 61
    link_.step()
    self.bridge.fail_with = 0
    self.now += 61
    link_.step()
    assert "videos" in self.bridge.syncs[-1], "who knows what it has heard"

  def test_over_a_metered_connection(self):
    self.record(minutes=(0,))
    data = self.videos((0,))
    self.network(NetworkType.cell4G, metered=True)
    link_ = self.link()
    road, wide = (f"{DRIVE}--0/{name}" for name in link.VIDEOS)
    self.bridge.want_too = [{"name": wide, "offset": 0}, {"name": road, "offset": 0, "cellular": True}]
    link_.step()
    assert self.bridge.kept == {road: data[road]}

  def test_what_the_bridge_wants(self):
    self.bridge.want_too = [{"name": "a", "offset": 5}, {"name": "b", "offset": 0, "cellular": True}, {"name": "c", "offset": 0, "cellular": "yes"}]
    bridge = Bridge(Pairing([self.bridge.address], self.bridge.fingerprint, self.bridge.token), SOFTWARE)
    assert bridge.sync([]) == ([], [Want("a", 5), Want("b", 0, True), Want("c", 0)])


class TestDataUse(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    folder = TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.root = Path(folder.name)

  def counters(self, interface: str, received: int, sent: int) -> None:
    folder = self.root / interface / "statistics"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rx_bytes").write_text(f"{received}\n")
    (folder / "tx_bytes").write_text(f"{sent}\n")

  def test_counting(self):
    self.counters("wlan0", 1000, 100)
    data = live.DataUse(self.root)
    assert data.describe() == {"run": data.run, "wifi": [0, 0], "cellular": [0, 0]}, "what was before isn't known to be new"
    self.counters("wlan0", 1500, 130)
    self.counters("ppp0", 40, 4)
    self.counters("lo", 9999, 9999)
    data.count()
    data.count()
    assert data.describe() == {"run": data.run, "wifi": [500, 30], "cellular": [40, 4]}
    self.counters("ppp0", 10, 1)  # a new connection
    data.count()
    self.counters("ppp0", 30, 2)
    data.count()
    assert data.describe()["cellular"] == [70, 6]
    (self.root / "ppp0/statistics/rx_bytes").unlink()
    data.count()
    self.counters("ppp0", 5, 5)
    data.count()
    assert data.describe()["cellular"] == [75, 11] and live.DataUse(self.root).run != data.run


class TestLive(BridgeTest):
  def setup_method(self):
    self.prepare()
    self.live = live.Live(lambda: self.model, lambda: self.now)
    self.model = "HONDA_CIVIC"
    self.speaker = Bridge(Pairing([self.bridge.address], self.bridge.fingerprint, self.bridge.token), SOFTWARE)

  def hears(self, started: bool = True, hot=ThermalStatus.ok, network=NetworkType.cell4G, volts: float = 14.3, fix: bool = True, enabled: bool = True,
            steering: bool = True, separate: bool = True, cruise: float = 100.0, old: tuple[str, ...] = ()) -> None:
    """What openpilot says at this moment"""
    said = {
      "deviceState": {"started": started, "maxTempC": 61.44, "thermalStatus": hot, "networkType": network, "networkStrength": "good"},
      "peripheralState": {"voltage": round(volts * 1000)},
      "selfdriveState": {"enabled": enabled},
      "astralpilotState": {"steering": steering, "steeringSeparate": separate},
      "carState": {"vEgo": 20.04, "vCruiseCluster": cruise},
      "gpsLocationExternal": {"hasFix": fix, "latitude": 32.71571234, "longitude": -117.16111234, "bearingDeg": 271.4},
      "gpsLocation": {},
    }
    messages = {}
    for name, values in said.items():
      messages[name] = getattr(messaging.new_message(name), name)
      messages[name].from_dict(values)
    sm: Any = mock.MagicMock()
    sm.__getitem__.side_effect = messages.__getitem__
    sm.seen = dict.fromkeys(said, True)
    sm.recv_time = {name: time.monotonic() - (100 if name in old else 0) for name in said}
    self.live.sm = sm

  def test_in_a_drive(self):
    self.hears()
    self.live.step(self.speaker)
    told = self.bridge.live[-1]
    readings, data = told.pop("readings"), told.pop("data")
    assert told.pop("position") == {"lat": 32.715712, "lon": -117.161112, "bearing": 271.0}
    assert told == {"driving": True, "remote_start": None, "doing": "all", "speed": 20.0, "set_speed": 27.78}
    assert readings.pop("total") > readings.pop("free") > 0
    assert readings == {"temperature": 61.0, "heat": "ok", "battery": 14.3, "signal": "good"} and set(data) == {"run", "wifi", "cellular"}

  def test_parked(self):
    self.hears(started=False, volts=12.36, network=NetworkType.wifi, hot=ThermalStatus.critical)
    self.live.step(self.speaker)
    told = self.bridge.live[-1]
    assert not told["driving"] and told["doing"] == "nothing"
    assert told["speed"] is None and told["set_speed"] is None and told["position"] is None, "where it stands is no news"
    assert told["readings"]["battery"] == 12.4 and told["readings"]["heat"] == "critical"

  def test_a_remote_start(self):
    """Until the driver takes over, with the brake and the start button"""
    pub = messaging.pub_sock("can")

    def second(*bits: bool, started: bool = True, bus: int = 0) -> bool | None:
      for bit in bits:
        others = [(0x330, bytes(8), 2), (0x240, b"\xff" * 8, 0), (0x330, b"\xff", 0)]
        pub.send(can_list_to_can_capnp([*others, (0x330, bytes([0, 0, 0, 0x80 * bit, 0, 0, 0, 0]), bus)]))
        for _ in range(11):
          pub.send(can_list_to_can_capnp(others))
      self.hears(started=started)
      self.now += 1
      self.live.step(self.speaker)
      return self.live.describe()["remote_start"]
    self.model = "SUBARU_IMPREZA_2020"
    assert second(started=False) is None
    assert second(True) is None, "it only begins to listen"
    assert [second(True, True), second(), second(True, bus=1)] == [True] * 3
    count = len(self.bridge.live)
    assert second(True, False) is False and self.bridge.live[-1]["remote_start"] is False and len(self.bridge.live) == count + 1, "told at once"
    assert second(True) is False, "it can't become one again"
    assert second(started=False) is None and second() is None
    assert second(False) is None, "too early to be sure"
    self.now += 10
    assert second() is None and second(False) is False
    second(started=False)
    self.model = "HONDA_CIVIC"
    assert [second(True), second(True)] == [None, None], "nobody knows, with other cars"

  def test_who_drives(self):
    for enabled, steering, separate, doing in ((True, True, True, "all"), (True, False, True, "speed"), (True, False, False, "all"),
                                               (False, True, True, "steering"), (False, False, True, "nothing")):
      self.hears(enabled=enabled, steering=steering, separate=separate)
      now = self.live.describe()
      assert now["doing"] == doing and (now["set_speed"] is not None) == enabled, (enabled, steering, separate)
    self.hears(cruise=255.0)
    assert self.live.describe()["set_speed"] is None, "that means none"

  def test_what_is_not_known(self):
    self.hears(old=("peripheralState", "gpsLocationExternal", "carState", "selfdriveState", "astralpilotState"))
    now = self.live.describe()
    assert (now["position"], now["speed"], now["doing"], now["readings"]["battery"]) == (None, None, "nothing", None)
    self.hears(volts=0.0, fix=False, network=NetworkType.none)
    now = self.live.describe()
    assert now["position"] is None and now["readings"]["battery"] is None and now["readings"]["signal"] is None
    self.hears(old=("deviceState",))
    self.live.step(self.speaker)
    assert self.bridge.live == [], "openpilot is still starting"

  def test_as_often_as_the_bridge_wants(self):
    self.hears()
    for again, wait in ((2, 2), (60, 60), (0, 1), (100000, 300), (None, 15)):
      self.bridge.again = again
      self.now += 1000
      self.live.step(self.speaker)
      count = len(self.bridge.live)
      self.now += wait - 0.1
      self.live.step(self.speaker)
      assert len(self.bridge.live) == count, again
      self.now += 0.2
      self.live.step(self.speaker)
      assert len(self.bridge.live) == count + 1, again
    self.hears(started=False)
    self.live.step(self.speaker)
    assert not self.bridge.live[-1]["driving"], "parking is told at once"

  def test_an_older_bridge(self):
    self.hears()
    with mock.patch.object(self.speaker, "call", return_value=(404, {})) as call:
      self.live.step(self.speaker)
      self.now += 299
      self.live.step(self.speaker)
      assert call.call_count == 1
    with mock.patch.object(self.speaker, "call", return_value=(500, {})), self.assertRaises(Unreachable):
      self.now += 2
      self.live.step(self.speaker)


class TestLook(BridgeTest):
  WIDTH, HEIGHT = 1344, 760  # as on a comma four

  def setup_method(self):
    self.prepare()
    self.device = this_device(self.params)
    self.look = look.Look(self.params, lambda: Bridge(Pairing([self.bridge.address], self.bridge.fingerprint, self.bridge.token), SOFTWARE))
    self.addCleanup(self.look.stop)
    for patch in (mock.patch.object(look.Look, "problem", return_value=None), mock.patch.object(look.time, "sleep", lambda _: threading.Event().wait(0.01))):
      patch.start()
      self.addCleanup(patch.stop)

  def cameras(self) -> None:
    """In place of camerad: the road is red, the wide one is blue, and the cabin is dark"""
    server = VisionIpcServer("camerad")
    streams = {VisionStreamType.VISION_STREAM_NARROW_ROAD: (76, 85, 255), VisionStreamType.VISION_STREAM_WIDE_ROAD: (29, 255, 107),
               VisionStreamType.VISION_STREAM_CABIN: (0, 128, 128)}
    frames = {}
    for stream, (y, u, v) in streams.items():
      server.create_buffers(stream, 4, self.WIDTH, self.HEIGHT)
      uv = np.tile(np.array([u, v], dtype=np.uint8), self.WIDTH * self.HEIGHT // 4)
      frames[stream] = np.concatenate([np.full(self.WIDTH * self.HEIGHT, y, dtype=np.uint8), uv]).tobytes()
    server.start_listener()
    stop = threading.Event()

    def run():
      frame = 0
      while not stop.wait(0.005):
        if self.params.get_bool("LookAround") or not self.params.get_bool("IsOffroad"):
          for stream, data in frames.items():
            server.send(stream, data, frame, 0, 0)
          frame += 1
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    self.addCleanup(thread.join)
    self.addCleanup(stop.set)

  def until_done(self) -> None:
    end = time.monotonic() + 20
    while self.look.thread is not None:
      assert time.monotonic() < end, "waited too long"
      threading.Event().wait(0.01)

  def color(self, jpeg: bytes) -> tuple[tuple[int, int], tuple]:
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    return image.size, tuple(round(int(c) / 64) for c in np.asarray(image)[100, 100])

  def test_until_nobody_looks(self):
    self.cameras()
    self.bridge.go_on = 3
    assert self.look.start(self.device, {"camera": "road"}) is None
    self.until_done()
    assert [where for where, _ in self.bridge.pictures] == ["camera=road"] * 3
    assert self.color(self.bridge.pictures[0][1]) == ((self.WIDTH, self.HEIGHT), (4, 0, 0))
    assert not self.params.get_bool("LookAround")
    self.network(NetworkType.cell4G, metered=True)
    self.look.metered.type = None
    self.bridge.go_on = 4
    assert self.look.start(self.device, {"camera": "wide"}) is None
    self.until_done()
    where, jpeg = self.bridge.pictures[-1]
    assert where == "camera=wide" and self.color(jpeg) == ((self.WIDTH // 2, self.HEIGHT // 2), (0, 0, 4)), "smaller where it costs"

  def test_the_other_camera(self):
    self.cameras()
    self.look.start(self.device, {"camera": "road"})
    end = time.monotonic() + 20
    while not self.bridge.pictures and time.monotonic() < end:
      threading.Event().wait(0.01)
    thread = self.look.thread
    self.look.start(self.device, {"camera": "wide"})
    assert self.look.thread is thread
    while self.bridge.pictures[-1][0] != "camera=wide" and time.monotonic() < end:
      threading.Event().wait(0.01)
    self.look.stop()
    self.until_done()
    assert self.bridge.pictures[-1][0] == "camera=wide"

  def test_the_car_is_started(self):
    self.cameras()
    self.look.start(self.device, {"camera": "road"})
    self.params.put_bool("IsOffroad", False, block=True)
    self.until_done()
    assert not self.params.get_bool("LookAround")

  def test_in_a_drive(self):
    """The cameras run anyway, so neither LookAround nor a limit for the battery"""
    self.cameras()
    self.params.put_bool("IsOffroad", False, block=True)
    self.device = this_device(self.params)
    self.look.looked = look.ALTOGETHER + 1
    self.bridge.go_on = 3
    with mock.patch.object(self.look, "problem", return_value=None) as problem:
      assert self.look.start(self.device, {"camera": "wide"}) is None
      while not self.bridge.pictures:
        assert not self.params.get_bool("LookAround") and not self.params.get_bool("DisableDriverCameraIR")
      self.until_done()
      assert problem.call_args_list[0] == mock.call(True, wait=2)
    assert [where for where, _ in self.bridge.pictures] == ["camera=wide"] * 3 and self.look.looked == look.ALTOGETHER + 1
    self.bridge.go_on = 100
    assert self.look.start(self.device, {"camera": "wide"}) is None
    self.params.put_bool("IsOffroad", True, block=True)
    self.until_done()


  def test_asked_again_as_the_drive_ends(self):
    self.cameras()
    self.params.put_bool("IsOffroad", False, block=True)
    self.look.start(this_device(self.params), {"camera": "road"})
    self.wait_for("camera=road")
    thread = self.look.thread
    with mock.patch.object(self.look, "wanted", return_value=True):  # it hasn't noticed yet
      self.params.put_bool("IsOffroad", True, block=True)
      self.look.start(self.device, {"camera": "wide"})
      self.wait_for("camera=wide")
      assert self.look.thread is thread and self.params.get_bool("LookAround"), "the cameras run for it"
    self.look.stop()
    self.until_done()

  def test_asked_again_as_it_stops(self):
    until = self.look.until = 5.0
    self.look.until = 7.0
    self.look.stop(until)
    assert self.look.until == 7.0
    self.look.stop()
    assert self.look.until == 0.0

  def test_no_pictures(self):
    with mock.patch.object(look, "START", 0.3):
      self.look.start(self.device, {"camera": "road"})
      self.until_done()
    assert self.bridge.pictures == [] and not self.params.get_bool("LookAround")

  def test_a_bridge_in_trouble(self):
    self.cameras()
    self.bridge.fail_with = 500
    self.look.start(self.device, {"camera": "road"})
    self.until_done()
    assert not self.params.get_bool("LookAround")

  def test_its_own_core(self):
    """It couldn't have it while the car was off, because that was asleep"""
    CP = car.CarParams.new_message().as_reader()
    camerad = managed_processes["camerad"]
    running = NS(pid=4321, is_alive=lambda: True)
    with mock.patch.object(processes, "PC", False), mock.patch.object(camerad, "proc", running), mock.patch.object(processes.os, "sched_setaffinity") as pin:
      for started in (False, False, True, True, False, True):
        camerad.should_run(started, self.params, CP)
      assert pin.call_args_list == [mock.call(4321, {6})] * 2
      pin.side_effect = OSError
      camerad.should_run(False, self.params, CP)
      assert camerad.should_run(True, self.params, CP)

  def test_the_process_ends(self):
    """Unpaired on the screen while somebody looks, or killed"""
    self.params.put_bool("LookAround", True, block=True)
    with mock.patch.object(link.Link, "run", lambda _: self.params.put_bool("LookAround", True, block=True)):
      link.main()
    assert not self.params.get_bool("LookAround")
    with mock.patch.object(link.Link, "run", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
      self.params.put_bool("LookAround", True, block=True)
      link.main()
    assert not self.params.get_bool("LookAround"), "the next one begins with that"

  def test_it_gets_too_warm(self):
    self.cameras()
    self.look.start(self.device, {"camera": "road"})
    with mock.patch.object(look, "CHECK", 0.05), mock.patch.object(self.look, "problem", return_value="The device is too hot right now"):
      self.until_done()

  def test_enough_for_the_battery(self):
    self.cameras()
    with mock.patch.multiple(look, ALTOGETHER=0.2, CHECK=0.05):
      self.look.start(self.device, {"camera": "road"})
      self.until_done()
      assert "40 minutes" in (self.look.start(self.device, {"camera": "road"}) or "")
      self.look.drove()
      self.bridge.go_on = len(self.bridge.pictures) + 1
      assert self.look.start(self.device, {"camera": "road"}) is None
      self.until_done()

  def test_who_sees_the_cabin(self):
    both, cabin = ["road", "wide"], ["road", "wide", "cabin"]
    assert self.params.get("CabinView", return_default=True) == 0
    for number, parked, driving in ((0, both, both), (look.WHILE_PARKED, cabin, both), (look.ALWAYS, cabin, cabin), (3, both, both), (-1, both, both)):
      self.params.put("CabinView", number, block=True)
      assert look.describe(self.params) == {"parked": parked, "driving": driving}
      for off, cameras in ((True, parked), (False, driving)):
        self.params.put_bool("IsOffroad", off, block=True)
        with mock.patch.object(look.Look, "run"):
          for camera in ("road", "wide", "cabin", "driver", None):
            assert (self.look.start(this_device(self.params), {"camera": camera}) is None) == (camera in cameras), (number, off, camera)
          self.look.thread = None

  def test_the_cabin(self):
    self.cameras()
    self.params.put("CabinView", look.WHILE_PARKED, block=True)
    self.look.start(self.device, {"camera": "road"})
    self.wait_for("camera=road")
    assert self.params.get_bool("DisableDriverCameraIR"), "no light for a look at the road"
    self.look.start(self.device, {"camera": "cabin"})
    self.wait_for("camera=cabin")
    assert not self.params.get_bool("DisableDriverCameraIR") and self.color(self.bridge.pictures[-1][1])[1] == (0, 0, 0)
    self.params.put("CabinView", 0, block=True)  # somebody in the car
    self.until_done()
    self.look.start(self.device, {"camera": "road"})
    self.wait_for("camera=road")
    self.look.stop()
    self.until_done()
    assert not self.params.get_bool("DisableDriverCameraIR")

  def wait_for(self, where: str) -> None:
    end = time.monotonic() + 20
    while not self.bridge.pictures or self.bridge.pictures[-1][0] != where:
      assert time.monotonic() < end, "waited too long"
      threading.Event().wait(0.01)

  def test_the_cameras_run_for_it(self):
    CP = car.CarParams.new_message().as_reader()

    def runs(name: str, started: bool = False) -> bool:
      return managed_processes[name].should_run(started, self.params, CP)
    assert not runs("camerad")
    self.params.put_bool("LookAround", True, block=True)
    assert not runs("camerad"), "nobody is paired"
    self.params.put("BridgeLink", {"token": "x"}, block=True)
    assert runs("camerad") and runs("camerad", started=True)
    assert not any(runs(name) for name in ("dmonitoringmodeld", "modeld", "encoderd", "loggerd", "soundd", "micd"))


class TestWhenNotToLook(OpenpilotTestCase):
  def test_heat_and_battery(self):
    device, pandas = (messaging.PubMaster([s]) for s in ("deviceState", "peripheralState"))
    for hot, volts, word in ((ThermalStatus.ok, 12.5, None), (ThermalStatus.ok, 0.0, None), (ThermalStatus.ok, 11.9, "battery"),
                             (ThermalStatus.overheated, 12.5, "hot"), (ThermalStatus.critical, 12.5, "hot")):
      stop = threading.Event()

      def say(hot=hot, volts=volts, stop=stop):
        while not stop.wait(0.05):
          d, p = messaging.new_message("deviceState"), messaging.new_message("peripheralState")
          d.deviceState.thermalStatus, p.peripheralState.voltage = hot, round(volts * 1000)
          device.send("deviceState", d)
          pandas.send("peripheralState", p)
      thread = threading.Thread(target=say, daemon=True)
      thread.start()
      asked = look.Look(Params(), mock.Mock())
      problem, driving = asked.problem(False, wait=2), asked.problem(True, wait=2)
      stop.set()
      thread.join()
      assert (problem is None) if word is None else (problem is not None and word in problem), (hot, volts, problem)
      assert driving == (problem if word == "hot" else None), "the car charges its battery"


class TestDevice(BridgeTest):
  def test_openpilot_is_off_but_the_car_is_on(self):
    """As when the device is too hot to start. It would be off in the middle of a drive"""
    device, pandas = this_device(self.params), messaging.PubMaster(["pandaStates"])
    for line, can in ((True, False), (False, True), (False, False)):
      stop = threading.Event()

      def say(line=line, can=can, stop=stop):
        while not stop.wait(0.02):
          msg = messaging.new_message("pandaStates", 1)
          msg.pandaStates[0].ignitionLine, msg.pandaStates[0].ignitionCan = line, can
          pandas.send("pandaStates", msg)
      thread = threading.Thread(target=say, daemon=True)
      thread.start()
      refused = this.allow(device, "power_off")
      stop.set()
      thread.join()
      assert (refused == ONLY_OFF) == (line or can)

  def test_only_while_the_car_is_off(self):
    device = this_device(self.params)
    before = {"version": "0.1", "branch": "dev", "commit": "abcdef0"}
    for step, param in (("restart", "DoReboot"), ("power_off", "DoShutdown")):
      assert requests.do(device, step, {}) is None and not self.params.get_bool(param), "not before the answer"
      self.params.put_bool("IsOffroad", False, block=True)
      this.do(device, step)
      assert requests.do(device, step, {}) == ONLY_OFF and not self.params.get_bool(param)
      self.params.put_bool("IsOffroad", True, block=True)
      this.do(device, step)
      assert self.params.get_bool(param)
      self.params.remove(param)
    with mock.patch.object(this.updates, "version_before", return_value=before), mock.patch.object(this.updates, "go_back") as go_back:
      assert requests.do(device, "go_back", {}) is None
      this.do(device, "go_back")
      go_back.assert_called_once()

  def test_reset_calibration(self):
    for key in this.LEARNED:
      self.params.put(key, b"learned", block=True)
    self.params.put("SpeedLimitSign", 1, block=True)
    device = this_device(self.params)
    assert requests.do(device, "reset_calibration", {}) is None
    this.do(device, "reset_calibration")
    assert all(self.params.get(key) is None for key in this.LEARNED) and self.params.get("SpeedLimitSign") == 1


class TestRequests(BridgeTest):
  """All of it together, over the wire"""
  def setup_method(self):
    self.prepare()
    for patch in (mock.patch.object(requests, "LOOK", 0.05), mock.patch.object(requests, "RETRY", (0.05,)),
                  mock.patch.object(requests.time, "sleep", lambda _: None)):
      patch.start()
      self.addCleanup(patch.stop)
    pairing = {"addresses": [self.bridge.address], "fingerprint": self.bridge.fingerprint, "token": self.bridge.token}
    self.params.put("BridgeLink", pairing, block=True)
    self.running = requests.Requests(self.params, Pairing(**pairing), SOFTWARE)
    self.running.start()
    self.addCleanup(self.running.stop)

  def until(self, done) -> None:
    end = time.monotonic() + 10
    while not done():
      assert time.monotonic() < end, "waited too long"
      threading.Event().wait(0.01)

  def ask(self, what: str, **values) -> str | None:
    count = len(self.bridge.results)
    self.bridge.asked.append({"do": what, "values": values})
    self.until(lambda: len(self.bridge.results) > count)
    return self.bridge.results[-1]["refused"]

  def test_what_it_can_do(self):
    """Its Wi-Fi is only for its own screen"""
    self.until(lambda: self.bridge.states)
    assert set(self.bridge.states[-1]) == {"settings", "software", "network", "car", "maps", "look"}
    assert self.ask("wifi_look") == "This version of Astralpilot can't do that"

  def test_restart(self):
    self.bridge.too_late = True
    assert self.ask("restart") is None
    threading.Event().wait(0.3)
    assert not self.params.get_bool("DoReboot"), "nobody waits for it any more"
    self.bridge.too_late = False
    assert self.ask("restart") is None
    self.until(lambda: self.params.get_bool("DoReboot"))

  def test_an_older_state_is_not_told_again_when_live_fails(self):
    self.until(lambda: self.bridge.states)
    count = len(self.bridge.states)
    with mock.patch.object(self.running.live, "step", side_effect=Unreachable("no")) as step:
      self.until(lambda: step.call_count > 3)
    assert len(self.bridge.states) == count

  def test_numbers(self):
    assert live.number(math.nan, 1) is None and live.number(math.inf, 1) is None and live.number(1.26, 1) == 1.3


class TestCar(BridgeTest):
  def test_what_it_recognized(self):
    """So a bridge knows what else this car's owner may want, such as the car maker's own service"""
    for brand, model, told in (("subaru", "SUBARU_IMPREZA_2020", {"brand": "subaru", "model": "SUBARU_IMPREZA_2020"}), ("mock", "MOCK", None)):
      CP = car.CarParams.new_message(brand=brand, carFingerprint=model)
      self.params.put("CarParamsPersistent", CP.to_bytes(), block=True)
      assert requests.state(this_device(self.params), mock.Mock(return_value=None))["car"] == told
    self.params.remove("CarParamsPersistent")
    assert requests.state(this_device(self.params), mock.Mock(return_value=None))["car"] is None
