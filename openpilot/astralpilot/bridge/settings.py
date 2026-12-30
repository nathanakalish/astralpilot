"""The settings somebody can change over the bridge, with the same words and rules as on this device's own screen. tests/test_bridge.py compares the two.

Left out on purpose: whatever could cut the device off (Wi-Fi, roaming, Tailscale), developer switches, SSH, resets.
"""
import dataclasses
from collections.abc import Callable

from openpilot.astralpilot import connection
from openpilot.common.params import Params

ONLY_OFF = "Only available while the car is off"
LOCKED = "Locked on this device"
UNDER_DEVELOPER = "Can only be changed on the device, under Developer"
IN_THE_CAR = "Can only be changed on the device"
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
  def metric(self) -> bool:
    return self.params.get_bool("IsMetric")

  @property
  def can_follow_limit(self) -> bool:
    return self.own_driving and self.controls_speed and not self.metric

  @property
  def limit_cruise_on(self) -> bool:
    return self.own_driving and self.controls_speed and self.params.get("SpeedLimitCruise", return_default=True) != 0

  @property
  def follows_limit(self) -> bool:
    return self.limit_cruise_on and not self.metric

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
  only_off: bool | Callable[[Device], bool] = False  # the same without a restart: nobody else changes how the car drives under the driver
  lock: str = ""  # a param that forbids a change
  only_here: str = ""  # shown, but not changed from afar, and why
  apply: Callable[[Params, bool], None] | None = None  # for a switch that is more than its param
  shown: Callable[[Device], bool] = lambda _: True
  taken: Callable[[Device], bool] = lambda _: False  # also while it isn't shown: together with the setting it belongs to

  def value(self, params: Params) -> bool | str:
    if not self.options:
      return bool(params.get(self.key, return_default=True))
    number = params.get(self.key, return_default=True)
    return self.options[number if isinstance(number, int) and 0 <= number < len(self.options) else -1]

  def locked(self, device: Device) -> str | None:
    if self.only_here:
      return self.only_here
    if self.lock and device.params.get_bool(self.lock):
      return LOCKED
    only_off = self.only_off(device) if callable(self.only_off) else self.only_off
    return ONLY_OFF if (self.restarts or only_off) and not device.off else None

  def fits(self, value: object) -> bool:
    return value in self.options if self.options else isinstance(value, bool)

  def change(self, params: Params, value: bool | str) -> None:
    if self.apply is not None:
      self.apply(params, value is True)
    elif self.options:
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
            "Use alpha Astralpilot longitudinal control instead of stock ACC. This may disable Automatic Emergency Braking (AEB).", only_here=UNDER_DEVELOPER,
            shown=lambda d: d.could_control_speed),
    Setting("LaneCentering", "lane centering",
            "Stay centered in the lane and away from the lines.\nWhen off, the driving model picks its own position in the lane.",
            only_off=True, shown=lambda d: d.own_driving),
    Setting("SteeringWithoutCruise", "steering without cruise",
            "Keep steering after you brake. Turn it on or off with the main cruise switch.\n" +
            "Tap the wheel on the comma to turn only the steering on or off, even with cruise on.", only_off=True, shown=lambda d: d.own_driving),
    Setting("BlinkerPausesSteering", "pause steering with the blinker", "Stop steering while a turn signal is on below 25 mph (40 km/h).",
            only_off=True, shown=lambda d: d.own_driving),
    Setting("MatchSpeedometer", "match the speedometer",
            "Match the set speed to your car's speedometer, which may read slightly lower than Astralpilot does.\n" +
            "The speed shown on the comma matches it too.", only_off=True, shown=lambda d: d.own_driving and d.controls_speed),
    Setting("SpeedLimitCruise", "cruise at the speed limit",
            "Change the set speed when the speed limit changes, from OpenStreetMap. USA and Canada, in mph only.\n" +
            "Ask first slows down by itself, and asks before it speeds up.\nAutomatic does both by itself.\n" +
            "It can't go above the car's own set speed. When the limit is higher, the screen tells you to press RES +.\n" +
            "Taps on RES + stop at the speed limit, but extra ones count for later: it can then speed up that far by itself.\n" +
            "Hold RES + to go faster than the limit.\n" +
            "Both ask before they slow down by 10 mph or more on a freeway.\n" +
            "Answer with RES + or SET - on the steering wheel, within 10 seconds.\n" +
            "The map can be wrong, so watch the signs.\n" +
            "Turn cruise off and on again after a change here.\nDownloads the map for your area, a few megabytes a month.",
            options=("off", "ask first", "automatic"), only_off=True, shown=lambda d: d.can_follow_limit),
    Setting("SpeedLimitOffset", "speed limit offset", "How far above or below the speed limit cruise is set.",
            options=("-15", "-10", "-5", "0", "+5", "+10", "+15"), only_off=True, shown=lambda d: d.follows_limit, taken=lambda d: d.can_follow_limit),
    Setting("SpeedLimitOffsetUnit", "offset unit", "Whether the offset is in mph or a percentage of the speed limit.", options=("mph", "percent"),
            only_off=True, shown=lambda d: d.follows_limit, taken=lambda d: d.can_follow_limit),
    Setting("QuietMode", "quiet mode", "No chimes when Astralpilot engages or disengages.\nWarnings stay at full volume."),
    Setting("AlwaysOnDM", "always-on driver monitor", "Monitor the driver even when Astralpilot is not engaged.", lock="AlwaysOnDMLock"),
    Setting("IsLdwEnabled", "lane departure warnings",
            "Warn when you drift across a detected lane line.\nOnly above 31 mph (50 km/h), with no turn signal."),
    Setting("OpenpilotEnabledToggle", "enable astralpilot",
            "Enable to use Astralpilot driver assistance.\nDisable to use your car's stock driver assistance.", restarts=True),
  )),
  ("Screen", (
    Setting("ScreenTheme", "theme",
            "Pleiades adds a star cluster to the home screen and replaces green with its own color while driving.\n" +
            "Orange and red mean the same in both.",
            options=("standard", "pleiades")),
    Setting("RoadViewColor", "road in color", "Keep the camera view in color while Astralpilot is driving."),
    Setting("PathColors", "path colors", "Amber when Astralpilot plans to slow down, red when it brakes hard or for a stop.",
            shown=lambda d: d.controls_speed),
    Setting("SpeedLimitSign", "speed limit sign",
            "Show the speed limit of the road you're on, from OpenStreetMap. USA and Canada only.\n" +
            "Downloads the map for your area, a few megabytes a month.", options=("never", "when it changes", "always")),
    Setting("StreetName", "street name",
            "Briefly show the street name when it changes, from OpenStreetMap. USA and Canada only.\n" +
            "Downloads the map for your area, a few megabytes a month."),
    Setting("IsMetric", "use metric units", "", only_off=lambda d: d.limit_cruise_on),  # which only works in mph
  )),
  ("Recording", (
    Setting("RecordFront", "record & upload cabin camera", "Upload cabin camera data to help improve driver monitoring.",
            restarts=True, lock="RecordFrontLock"),
    Setting("RecordAudio", "record & upload mic audio",
            "Record microphone audio while driving.\nAudio is included in dashcam videos in comma connect.", restarts=True),
    Setting("CabinView", "cabin camera view",
            "See inside your car live from the bridge.\nThe video isn't saved.",
            options=("off", "while parked", "always"), only_here=IN_THE_CAR),
  )),
  ("Network", (
    Setting("CommaConnection", "comma connect",
            "Upload drives to comma and stay linked to your comma account.\nTurning it back on only uploads new drives.",
            only_off=True, apply=connection.switch),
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
  known = {s.key: s for _, settings in GROUPS for s in settings if s.shown(device) or s.taken(device)}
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
