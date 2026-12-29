"""The settings somebody can change over the bridge, with the same words and rules as on this device's own screen. tests/test_bridge.py compares the two.

Left out on purpose: whatever could cut the device off (Wi-Fi, roaming, Tailscale), developer switches, SSH, resets.
"""
import dataclasses
from collections.abc import Callable

from openpilot.common.params import Params

ONLY_OFF = "Only while the car is off"
LOCKED = "Locked on this device"
ONLY_HERE = "Only on the device itself, under Developer: it explains there what changes"
PRIME_LITE = 2  # of prime_state.PrimeType, which would load a lot: the only plan without a SIM


@dataclasses.dataclass(frozen=True)
class Device:
  """What decides whether a setting is there, and can be changed"""
  params: Params
  controls_speed: bool  # openpilot does, on this car
  could_control_speed: bool = False  # with comma's switch for it
  own_driving: bool = False  # a car openpilot/astralpilot/driving is made for
  brand: str = ""  # of the car it recognized
  model: str = ""

  @property
  def full_prime(self) -> bool:
    """comma's own SIM is always metered"""
    prime = self.params.get("PrimeType") or 0
    return prime > 0 and prime != PRIME_LITE

  @property
  def off(self) -> bool:
    return self.params.get_bool("IsOffroad")


@dataclasses.dataclass(frozen=True)
class Setting:
  key: str
  title: str
  text: str
  options: tuple[str, ...] = ()  # none: a switch. Otherwise the param has the number of one
  restarts: bool = False  # openpilot's driving processes. On the screen that is possible while it isn't engaged, from afar only while the car is off
  only_off: bool = False  # the same without a restart: nobody else changes how the car drives under the driver
  lock: str = ""  # a param that forbids a change
  only_here: bool = False  # shown, but not changed from afar
  shown: Callable[[Device], bool] = lambda _: True

  def value(self, params: Params) -> bool | str:
    if not self.options:
      return bool(params.get(self.key, return_default=True))
    number = params.get(self.key, return_default=True)
    return self.options[number if isinstance(number, int) and 0 <= number < len(self.options) else -1]

  def locked(self, device: Device) -> str | None:
    if self.only_here:
      return ONLY_HERE
    if self.lock and device.params.get_bool(self.lock):
      return LOCKED
    return ONLY_OFF if (self.restarts or self.only_off) and not device.off else None

  def fits(self, value: object) -> bool:
    return value in self.options if self.options else isinstance(value, bool)

  def change(self, params: Params, value: bool | str) -> None:
    if self.options:
      params.put(self.key, self.options.index(str(value)), block=True)
    else:
      params.put_bool(self.key, value is True, block=True)


GROUPS: tuple[tuple[str, tuple[Setting, ...]], ...] = (
  ("Driving", (
    Setting("LongitudinalPersonality", "driving personality",
            "Standard is recommended.\nAggressive follows closer, with firmer gas and braking.\n" +
            "Relaxed follows at the same distance as Standard, with gentler acceleration.\nUse the steering wheel distance button on supported cars.",
            options=("aggressive", "standard", "relaxed"), shown=lambda d: d.controls_speed),
    Setting("AlphaLongitudinalEnabled", "alpha longitudinal",
            "Use alpha Astralpilot longitudinal control instead of stock ACC. This may disable Automatic Emergency Braking (AEB).", only_here=True,
            shown=lambda d: d.could_control_speed),
    Setting("LaneCentering", "lane centering",
            "Keep to the middle of the lane, and off its lines.\nOff, the driving model picks its own place in the lane.",
            only_off=True, shown=lambda d: d.own_driving),
    Setting("SteeringWithoutCruise", "steering without cruise",
            "Keep steering after you brake. The main switch turns it on and off.\n" +
            "Tap the wheel on the comma to switch only the steering, also with cruise on.", only_off=True, shown=lambda d: d.own_driving),
    Setting("BlinkerPausesSteering", "pause steering with the blinker", "Let go of the wheel while one blinker is on under 25 mph (40 km/h).",
            only_off=True, shown=lambda d: d.own_driving),
    Setting("MatchSpeedometer", "match the speedometer",
            "Drive the set speed by your car's own speedometer, which may show a little less than Astralpilot measures.\n" +
            "The speed on the comma is the speedometer's too.", only_off=True, shown=lambda d: d.own_driving and d.controls_speed),
    Setting("AlwaysOnDM", "always-on driver monitor", "Monitor the driver even when Astralpilot is not engaged.", lock="AlwaysOnDMLock"),
    Setting("IsLdwEnabled", "lane departure warnings",
            "Warn when you drift across a detected lane line.\nOnly above 31 mph (50 km/h), with no turn signal."),
    Setting("OpenpilotEnabledToggle", "enable astralpilot",
            "Enable to use Astralpilot driver assistance.\nDisable to use your car's stock driver assistance.", restarts=True),
  )),
  ("Screen", (
    Setting("ScreenTheme", "theme",
            "Pleiades: a star cluster behind the home screen, and its color in place of green while driving.\n" +
            "Orange and red mean the same in both.",
            options=("standard", "pleiades")),
    Setting("RoadViewColor", "road in color", "Keep the camera picture in color while Astralpilot drives."),
    Setting("PathColors", "path colors", "Amber where Astralpilot means to slow down, and red while it brakes hard or for a stop.",
            shown=lambda d: d.controls_speed),
    Setting("SpeedLimitSign", "speed limit sign",
            "The speed limit of the road you are on, from OpenStreetMap. In the USA and Canada only.\n" +
            "The map of your area is downloaded, a few megabytes a month.", options=("never", "when it changes", "always")),
    Setting("StreetName", "street name",
            "The name of the street for a moment when it changes, from OpenStreetMap. In the USA and Canada only.\n" +
            "The map of your area is downloaded, a few megabytes a month."),
    Setting("IsMetric", "use metric units", ""),
  )),
  ("Recording", (
    Setting("RecordFront", "record & upload cabin camera", "Upload cabin camera data to help improve driver monitoring.",
            restarts=True, lock="RecordFrontLock"),
    Setting("RecordAudio", "record & upload mic audio",
            "Record microphone audio while driving.\nAudio is included in dashcam videos in comma connect.", restarts=True),
  )),
  ("Network", (
    Setting("GsmMetered", "cellular metered", "Prevent large uploads over the cellular connection.", shown=lambda d: not d.full_prime),
  )),
)


def sentence(title: str) -> str:
  """The screen writes everything small"""
  return (title[0].upper() + title[1:]).replace("astralpilot", "Astralpilot")


def describe(device: Device) -> list[dict]:
  return [{"name": name, "settings": [
    {"key": s.key, "title": sentence(s.title), "text": s.text, "options": list(s.options) or None, "value": s.value(device.params), "locked": s.locked(device)}
    for s in settings if s.shown(device)]} for name, settings in GROUPS]


def change(device: Device, values: dict) -> str | None:
  """All of them or none. Returns why not, for the person who asked"""
  known = {s.key: s for _, settings in GROUPS for s in settings if s.shown(device)}
  for key, value in values.items():
    setting = known.get(key)
    if setting is None or not setting.fits(value):
      return "This device doesn't have that setting"
    if (reason := setting.locked(device)) is not None:
      return reason
  for key, value in values.items():
    if known[key].value(device.params) != value:
      known[key].change(device.params, value)
  return None
