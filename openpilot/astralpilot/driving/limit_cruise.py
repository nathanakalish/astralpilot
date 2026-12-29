"""Cruise that follows the speed limit: the set speed changes with it, plus or minus an offset the driver has chosen.

"Ask first" slows down by itself, and speeds up after a press on RES. "Automatic" does both by itself. Off, everything is as without this file.

The limit comes from the map (openpilot/astralpilot/maps), a second or two after the sign. Now and then it is wrong, and about one road in six has none. So
- a limit counts once it has lasted SETTLE_T. Without one, or without news from the map, the set speed stays
- it slows down by comma's cruise law, no harder than for a tap on SET
- a freeway doesn't often lose 10 mph: there it asks before it slows down by that much
- it speeds up by itself only on a straight road and without a turn signal

What the driver sets by hand counts until the limit changes, also over a stop in between. If they had just set it for the new limit, a moment before the sign,
nothing takes that back. Nothing changes while they are at the buttons, and only a press after they can have noticed a question is an answer to it.

The car has a set speed of its own that nobody can change but the driver's buttons. It stays behind, and may be far too high for the road by now. So once this
has a number, the car's is no longer looked at until SET switches cruise on or the main switch goes off, also after the setting was switched off: the taps
are counted here, by the car's rules (opendbc/car/subaru/impreza_2020/low_set_speed.py), and the number on the dash is this one. That works in mph, the unit
those rules are known in.
"""
import dataclasses
import math

import openpilot.cereal.messaging as messaging
from opendbc.car.structs import car
from opendbc.car.subaru.impreza_2020.low_set_speed import FLOOR, GAS_FRAMES, HOLD_FRAMES, HOLD_STEP_FRAMES, LOWEST, tapped
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX

ButtonType = car.CarState.ButtonEvent.Type

OFF, ASK, AUTOMATIC = 0, 1, 2  # SpeedLimitCruise, and AstralpilotCruise.Mode
OFFSETS = (-15, -10, -5, 0, 5, 10, 15)  # by SpeedLimitOffset
MPH, PERCENT = 0, 1  # SpeedLimitOffsetUnit

HIGHEST = math.floor(V_CRUISE_MAX * CV.KPH_TO_MPH)  # mph
SETTLE_T = 1.0  # s a limit has to last
OLD_T = 1.5  # s without news from the map: then no limit is known
BIG_DROP = 10  # mph
FAST_LIMIT = 45  # mph. Some main roads through towns count as a road like a freeway
CALM_ANGLE = 20.0  # deg of the steering wheel
CALM_T = 1.0  # s
JUST_SET_T = 10.0  # s
REST_T = 1.0  # s since the last button, before anything changes or is asked
OFFER_T = 10.0  # s the question is on the screen
FORGET_T = 20.0  # s after which it is over even if something else has been there all along
NOTICED_T = 0.5  # s on the screen. A press sooner than that isn't an answer
ENGAGE_T = 0.5  # s: cruise comes on 0.06 s after the button
TAKEN_T = 0.6  # s until the car's number is there after that
LATE_T = 0.4  # s after SET has switched cruise on in which it may still be the old one

QUESTION = "astralpilotLimitQuestion"  # selfdrive.py's alert
SET, RES = -1, 1
BUTTONS = {ButtonType.decelCruise: SET, ButtonType.accelCruise: RES}
SEND_FRAMES = 5


@dataclasses.dataclass(frozen=True)
class Choice:
  mode: int = OFF
  offset: int = 0
  percent: bool = False

  @classmethod
  def read(cls, params: Params) -> "Choice":
    mode, which = params.get("SpeedLimitCruise", return_default=True), params.get("SpeedLimitOffset", return_default=True)
    if mode not in (ASK, AUTOMATIC) or params.get_bool("IsMetric"):
      mode = OFF
    return cls(mode, OFFSETS[which] if 0 <= which < len(OFFSETS) else 0, params.get("SpeedLimitOffsetUnit", return_default=True) == PERCENT)

  def set_speed(self, limit: float) -> int:
    wanted = limit * (100 + self.offset) / 100 if self.percent else limit + self.offset
    return min(max(math.floor(wanted + 0.5 + 1e-6), LOWEST), HIGHEST)


@dataclasses.dataclass(frozen=True)
class Limit:
  mph: float
  freeway: bool = False


class RoadLimit:
  """The limit that counts, None while it isn't known"""
  def __init__(self, dt: float = DT_CTRL):
    self.dt = dt
    self.limit: Limit | None = None
    self.next: Limit | None = None
    self.lasted_t = 0.0
    self.silent_t = OLD_T

  def update(self, news: Limit | None, is_new: bool) -> Limit | None:
    """news: what the map said last. is_new: just now"""
    self.silent_t = 0.0 if is_new else self.silent_t + self.dt
    now = news if self.silent_t < OLD_T else None
    self.lasted_t = self.lasted_t + self.dt if now is not None and self.next is not None and now.mph == self.next.mph else 0.0
    self.next = now
    if now is None or self.lasted_t >= SETTLE_T:
      self.limit = now
    return self.limit


@dataclasses.dataclass(frozen=True)
class Offer:
  number: int  # mph
  way: int  # which button takes it
  before: float  # the limit it was on before


class SetSpeed:
  """Which number is the set speed, in mph. One step every 10 ms"""
  def __init__(self, dt: float = DT_CTRL):
    self.dt = dt
    self.wanted = Choice()  # as in the settings
    self.choice = Choice()  # as it counts: nobody's car speeds up because somebody changes a setting
    self.most = OFF  # the mode cruise was switched on with
    self.engaged = False
    self.road: Limit | None = None
    self.button = 0  # the one that is down
    self.held = 0  # frames
    self.counts = False  # it changes the number
    self.pressed, self.pressed_t = 0, ENGAGE_T  # the last one, and s since it went down
    self.rest_t = REST_T  # s since it came up
    self.gas_frames = GAS_FRAMES + 1
    self.forget()

  def forget(self) -> None:
    self.number = 0  # 0: the car's own is the set speed
    self.taking_t = 0.0  # s left in which it goes by the car's
    self.late_t = 0.0  # s left in which that may still be the one from before SET
    self.by_map = False
    self.set_t, self.set_way = JUST_SET_T, 0  # s since the driver chose it, and whether by going up or down. 0: by SET, as it was
    self.limit = 0.0  # mph, the last one that was dealt with
    self.offer: Offer | None = None
    self.offer_t = self.shown_t = 0.0  # s since then, and s of it on the screen

  def update(self, available: bool, engaged: bool, cars: int, events: list[tuple[int, bool]], v_mph: float, gas: bool, calm: bool, road: Limit | None,
             shown: bool) -> int:
    """cars: its own number, 0 for none. events: SET or RES, and whether it went down. shown: the question is on the screen. Returns the set speed, or 0"""
    self.pressed_t += self.dt
    self.set_t += self.dt
    self.rest_t = 0.0 if self.button else self.rest_t + self.dt
    self.gas_frames = 0 if gas else self.gas_frames + 1
    self.road = road
    self.choose(engaged)
    if not available or (cars == 0 and not engaged):  # the car has forgotten its own
      self.forget()

    was_engaged, self.engaged = self.engaged, engaged
    for button, down in events:
      if down:
        self.press(button, was_engaged)
      elif button == self.button:
        self.release(v_mph)
    if self.button:
      self.hold()
    if engaged and not was_engaged:
      self.switched_on()
    elif was_engaged and not engaged:
      self.drop_offer()

    if self.choice.mode == OFF and self.taking_t <= 0.0 and self.number == cars and self.rest_t >= TAKEN_T:
      self.forget()  # back to the car's
    if not engaged or (self.choice.mode == OFF and self.number == 0 and self.taking_t <= 0.0):
      return self.number or cars
    if self.taking_t > 0.0 or self.number == 0:
      self.take(cars, v_mph)
    elif self.choice.mode != OFF:
      if self.offer is not None:
        self.offer_t += self.dt
        self.shown_t += self.dt if shown else 0.0
        if self.shown_t >= OFFER_T or self.offer_t >= FORGET_T:
          self.offer = None
      if road is not None and road.mph != self.limit and self.rest_t >= REST_T:
        self.follow(road, calm)
    return self.number

  def choose(self, engaged: bool) -> None:
    """With cruise on, a setting only counts at once if the car does less by itself then"""
    if not engaged:
      if self.wanted != self.choice:
        self.choice, self.limit = self.wanted, 0.0
      self.most = self.choice.mode
    elif (mode := min(self.wanted.mode, self.most)) != self.choice.mode:
      self.drop_offer()
      if mode > self.choice.mode and self.road is not None:
        self.limit = self.road.mph  # from the next one on
      self.choice = dataclasses.replace(self.choice, mode=mode)

  def switched_on(self) -> None:
    seen = self.pressed if self.pressed_t < ENGAGE_T else 0
    if self.number and seen != SET:
      return  # follow() looks at whether the limit is another one by now
    if not self.number and self.choice.mode == OFF:
      return
    self.number, self.taking_t, self.by_map, self.offer = 0, TAKEN_T, False, None
    self.late_t = LATE_T if seen == SET else 0.0
    if seen != RES:
      self.set_t, self.set_way = 0.0, 0
      if self.road is not None:
        self.limit = self.road.mph  # the driver has set this speed on this road

  def take(self, cars: int, v_mph: float) -> None:
    """The car's number, with whatever the buttons do to it for now"""
    self.number = min(cars, max(round(v_mph), FLOOR)) if self.late_t > 0.0 else cars
    self.late_t -= self.dt
    if not self.button:
      self.taking_t -= self.dt

  def drop_offer(self) -> None:
    """Not answered: it is asked again when it fits"""
    if self.offer is not None:
      self.limit, self.offer = self.offer.before, None

  def follow(self, road: Limit, calm: bool) -> None:
    """Another limit"""
    wanted, before = self.choice.set_speed(road.mph), self.limit
    if self.set_t < JUST_SET_T:
      way = self.set_way or (1 if road.mph > before else -1)  # SET fits both
      if not before and self.set_way == 0:
        wanted = self.number
      elif not before or way == (1 if road.mph > before else -1):
        wanted = max(wanted, self.number) if way > 0 else min(wanted, self.number)

    self.offer = None  # that was for the road before
    faster = wanted > self.number
    if faster and self.choice.mode == AUTOMATIC and not calm:
      return
    self.limit = road.mph
    if wanted == self.number:
      return
    asks = self.choice.mode == ASK if faster else road.freeway and road.mph >= FAST_LIMIT and self.number - wanted >= BIG_DROP
    if asks:
      self.offer, self.offer_t, self.shown_t = Offer(wanted, RES if faster else SET, before), 0.0, 0.0
    else:
      self.number, self.by_map = wanted, True

  # The driver's hand

  def press(self, button: int, engaged: bool) -> None:
    self.button, self.held = button, 0
    self.pressed, self.pressed_t, self.rest_t = button, 0.0, 0.0
    self.counts = engaged and self.number > 0 and self.taking_t <= 0.0
    if self.counts and self.offer is not None:
      if self.shown_t < NOTICED_T:
        self.drop_offer()
      elif button == self.offer.way:
        self.change(self.offer.number)
        self.counts = False
      self.offer = None

  def hold(self) -> None:
    if self.counts and self.held >= HOLD_FRAMES and (self.held - HOLD_FRAMES) % HOLD_STEP_FRAMES == 0:
      self.change(self.number + self.button)
    self.held += 1

  def release(self, v_mph: float) -> None:
    if self.counts and self.held <= HOLD_FRAMES:
      self.change(tapped(self.number, self.button, v_mph, self.gas_frames <= GAS_FRAMES))
    elif self.taking_t > 0.0:
      self.taking_t = TAKEN_T  # the car's number has to show this one, too
    self.button = 0

  def change(self, number: int) -> None:
    number = min(max(number, LOWEST), HIGHEST)
    if number < self.number and self.road is not None and self.road.mph != self.limit and self.choice.set_speed(self.road.mph) > number:
      self.limit = self.road.mph  # it only waited for a straight road, or for the buttons: this is a no to it
    self.set_way = self.button if number == self.number else 1 if number > self.number else -1
    self.set_t, self.by_map = 0.0, False
    self.number = number


class LimitCruise:
  """For card: the limit in, the set speed out"""
  def __init__(self, car_state):
    self.car_state = car_state  # the car's side, which knows the cluster's unit
    self.sm = messaging.SubMaster(['astralpilotMap', 'selfdriveState'])
    self.pm = messaging.PubMaster(['astralpilotCruise'])
    self.road = RoadLimit()
    self.set_speed = SetSpeed()
    self.wanted = Choice()
    self.calm_t = 0.0
    self.frame = 0
    self.told: tuple = ()

  def read_params(self, params: Params) -> None:
    self.wanted = Choice.read(params)

  def update(self, CS) -> None:
    self.set_speed.wanted = self.wanted if self.car_state.mph else Choice()
    self.sm.update(0)
    news = self.sm['astralpilotMap']
    limit = Limit(round(news.speedLimit * CV.MS_TO_MPH, 2), news.freeway) if 0.0 < news.speedLimit < 60.0 else None
    road = self.road.update(limit, self.sm.updated['astralpilotMap'])
    turning = CS.leftBlinker or CS.rightBlinker or abs(CS.steeringAngleDeg) > CALM_ANGLE
    self.calm_t = 0.0 if turning else self.calm_t + DT_CTRL

    cars = max(round(CS.cruiseState.speed * CV.MS_TO_MPH), 0)
    events = [(BUTTONS[b.type.raw], b.pressed) for b in CS.buttonEvents if b.type.raw in BUTTONS]
    number = self.set_speed.update(CS.cruiseState.available, CS.cruiseState.enabled, cars, events, CS.vEgo * CV.MS_TO_MPH, CS.gasPressed,
                                   self.calm_t >= CALM_T, road, self.sm['selfdriveState'].alertType == QUESTION)
    if number != cars:
      CS.vCruise = CS.vCruiseCluster = float(number * CV.MPH_TO_KPH)
    self.publish(number, road)

  def publish(self, number: int, road: Limit | None) -> None:
    """Before carState: whoever sees the new set speed there has to know whose it is"""
    choice, offer, by_map = self.set_speed.choice, self.set_speed.offer, self.set_speed.by_map
    now = (number, by_map, offer)
    if now != self.told or self.frame % SEND_FRAMES == 0:
      msg = messaging.new_message('astralpilotCruise', valid=True)
      out = msg.astralpilotCruise
      out.mode, out.offset, out.offsetIsPercent = choice.mode, choice.offset, choice.percent
      out.speedLimit = float((road.mph if road is not None else 0.0) * CV.MPH_TO_MS)
      out.setSpeed = float(number * CV.MPH_TO_MS)
      out.offered = float((offer.number if offer is not None else 0) * CV.MPH_TO_MS)
      out.byMap = by_map
      out.atLimit = road is not None and choice.mode != OFF and number == choice.set_speed(road.mph)
      self.pm.send('astralpilotCruise', msg)
      self.told = now
    self.frame += 1
