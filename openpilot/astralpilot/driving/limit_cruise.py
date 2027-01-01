"""Cruise that follows the speed limit: the set speed changes with it, plus or minus an offset the driver has chosen.

"Ask first" slows down by itself, and speeds up after a press on RES. "Automatic" does both by itself. Off, everything is as without this file.

The limit comes from the map (openpilot/astralpilot/maps), a second or two after the sign. Now and then it is wrong, and about one road in six has none. So
- a limit counts once it has lasted SETTLE_T. Without one, or without news from the map, the set speed stays
- it slows down by comma's cruise law, no harder than for a tap on SET
- a freeway doesn't often lose 10 mph: there it asks before it slows down by that much
- it speeds up by itself only on a straight road and without a turn signal

The car has a set speed of its own, and THE CAR MUST NEVER BE DRIVEN PAST IT: the engine computer switches cruise off when the car accelerates beyond that
number, and it stays off until the next ignition. So the car's number is the most this one can be at any moment. It is raised to wherever this one goes, with
taps on RES that openpilot makes itself (opendbc/car/subaru/impreza_2020/cruise_taps.py), and the number here follows as they arrive, in a second at most.

The buttons stay the driver's: a tap is 5 mph up or down, a hold goes by 1, past the limit as well, and what they set counts until the limit changes.

WITHOUT THE TAPS (self.raises is False: the car hasn't answered them, or its number isn't known) the car's number only goes by the driver's own presses, and all
of the following is about that. Where the limit allows more, the screen says to press RES, and each press gives some of it.

It may also be far too high for the road by now. So once this has a number, the car's is only that upper end until SET switches cruise on or the main switch
goes off, also after the setting was switched off: the taps are counted here, by the car's rules (opendbc/car/subaru/impreza_2020/low_set_speed.py), and the
number on the dash is this one. That works in mph, the unit those rules are known in.

A tap on RES goes up to the limit with its offset and no further. More of them only raise the car's number, for a faster road: with it at the most the driver
ever wants, the limit does the rest. Beyond the limit they get by holding RES, or with SET on the gas, and from there on the taps go on as usual. That and
what they set below the limit counts until the limit changes, also over a stop in between. If they had just gone slower for the new limit, a moment before the
sign, nothing takes that back. Nothing changes while they are at the buttons, and only a press after they can have noticed a question is an answer to it.
"""
import dataclasses
import math

import openpilot.cereal.messaging as messaging
from opendbc.car.structs import car
from opendbc.car.subaru.impreza_2020.cruise_taps import HIGHEST as CARS_HIGHEST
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
GONE_T = 0.5  # s without a number with cruise off, and the car has forgotten it. Any shorter is a slip
HELD_T = 3.0  # s the screen says how to get past the limit, after a tap that didn't

QUESTION = "astralpilotLimitQuestion"  # selfdrive.py's alert, also for the two hints
NO_HINT, PRESS, HOLD = 0, 1, 2  # AstralpilotCruise.Hint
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
  in_a_gap: bool = False  # as it was then
  more: bool = False  # not a question: the limit allows this much, the car's own number doesn't, and any press on RES brings it closer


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
    self.cars = 0  # the car's own number, and the most there can be. 0: not known
    self.raises = False  # openpilot can raise it
    self.raised = False  # it could, a moment ago
    self.engines = 0  # then: the engine computer's, which under 20 mph is another one (low_set_speed.py)
    self.gone_t = GONE_T  # s without one
    self.forget()

  def forget(self) -> None:
    self.number = 0  # 0: the car's own is the set speed
    self.past = 0.0  # mph, the limit the driver has meant to go past. 0: none
    self.held_t = 0.0  # s left to tell them how
    self.taking_t = 0.0  # s left in which it goes by the car's
    self.taken_at = 0  # what it must be then, before it shows
    self.late_t = 0.0  # s left in which that may still be the one from before SET
    self.by_map = False
    self.set_t, self.set_way = JUST_SET_T, 0  # s since the driver chose it, and whether by going up or down. 0: by SET, as it was
    self.limit = 0.0  # mph, the last one that was dealt with
    self.in_a_gap = False  # the driver has gone up while no limit was known
    self.offer: Offer | None = None
    self.offer_t = self.shown_t = 0.0  # s since then, and s of it on the screen

  def update(self, available: bool, engaged: bool, cars: int, events: list[tuple[int, bool]], v_mph: float, gas: bool, calm: bool, road: Limit | None,
             shown: bool) -> int:
    """cars: its own number, 0 for none. events: SET or RES, and whether it went down. shown: the question is on the screen. Returns the set speed, or 0"""
    self.pressed_t += self.dt
    self.set_t += self.dt
    self.held_t -= self.dt
    self.gone_t = 0.0 if cars else self.gone_t + self.dt
    self.rest_t = 0.0 if self.button else self.rest_t + self.dt
    self.gas_frames = 0 if gas else self.gas_frames + 1
    self.road = road
    if self.past and ((road is not None and road.mph != self.past) or self.number <= self.choice.set_speed(self.past)):
      self.past = 0.0  # another limit, or back under it
    self.choose(engaged)
    if self.raised and not self.raises and self.number > (self.engines or cars):
      self.limit, self.set_t = 0.0, JUST_SET_T  # this limit wants another look: what the car doesn't allow now takes a press on RES
    self.raised = self.raises
    if not available or (self.gone_t >= GONE_T and not engaged):  # the car has forgotten its own
      self.forget()
      self.cars = 0
    self.cars = cars or self.cars  # it can be missing for a moment

    was_engaged, self.engaged = self.engaged, engaged
    if was_engaged and not engaged:
      self.drop_offer()
      self.taking_t, self.counts = 0.0, False  # what is on the dash now is what RES comes back to
    for button, down in events:
      if down:
        self.press(button, was_engaged and engaged)
      elif button == self.button:
        self.release(v_mph)
    if self.button:
      self.hold()
    if engaged and not was_engaged:
      self.switched_on(v_mph)

    if not self.raises and self.taking_t <= 0.0 and self.rest_t >= TAKEN_T and self.number > (most := self.at_most_the_cars()):
      self.number = most  # it didn't count a press that this did, or by another rule
      if self.past and self.by_limit is not None and most <= self.by_limit:
        self.past, self.held_t = 0.0, HELD_T
    if self.choice.mode == OFF and self.taking_t <= 0.0 and self.number == cars and self.rest_t >= TAKEN_T and (not self.raises or self.engines == cars):
      self.forget()  # back to the car's
    if not engaged or (self.choice.mode == OFF and self.number == 0 and self.taking_t <= 0.0):
      return self.at_most_the_cars() if self.number else cars
    if self.taking_t > 0.0 or self.number == 0:
      self.take(cars, v_mph)
      return self.at_most_the_cars()
    if self.choice.mode != OFF:
      if self.offer is not None:
        self.offer_t += self.dt
        self.shown_t += self.dt if shown else 0.0
        if self.shown_t >= OFFER_T or self.offer_t >= FORGET_T:
          self.offer = None
      if road is not None and self.rest_t >= REST_T:
        if self.in_a_gap and road.mph == self.limit:  # it is back: only what is over it has to go
          self.in_a_gap, self.limit = False, 0.0 if not self.beyond and self.number > self.choice.set_speed(road.mph) else self.limit
        if road.mph != self.limit:
          self.follow(road, calm)
    return self.at_most_the_cars()

  def at_most_the_cars(self) -> int:
    most = self.engines if self.raises else self.cars
    return min(self.number, most) if most else self.number

  def shown(self, number: int) -> int:
    """What stands on the dash: where it is going, also in the moment until the car's number is there. number: what update() gave"""
    return self.needs or number

  @property
  def needs(self) -> int:
    """What the car's own number must be at least, 0 while it is the set speed itself. The driver's presses don't reach the car then"""
    return self.number if self.raises and self.engaged and self.taking_t <= 0.0 else 0

  @property
  def by_limit(self) -> int | None:
    """What the limit allows, None without one"""
    return self.choice.set_speed(self.road.mph) if self.road is not None and self.choice.mode != OFF else None

  @property
  def beyond(self) -> bool:
    """The driver has taken it past this limit, or in a gap past the last one, and it is there still"""
    return self.past > 0.0

  @property
  def hint(self) -> int:
    if not self.engaged or self.by_limit is None or self.raises:
      return NO_HINT
    if self.offer is not None:
      return PRESS if self.offer.more and self.number < self.by_limit else NO_HINT
    return HOLD if self.held_t > 0.0 and self.number >= self.by_limit else NO_HINT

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

  def switched_on(self, v_mph: float) -> None:
    seen = self.pressed if self.pressed_t < ENGAGE_T else 0
    if self.number and seen != SET:
      return  # follow() looks at whether the limit is another one by now
    if not self.number and self.choice.mode == OFF:
      return
    self.number, self.taking_t, self.by_map, self.offer = 0, TAKEN_T, False, None
    self.past, self.held_t = 0.0, 0.0
    v = round(v_mph)
    self.taken_at = self.cars if seen == RES and self.cars else v if v >= LOWEST else FLOOR  # as low_set_speed.py does
    self.late_t = LATE_T if seen == SET else 0.0
    if seen != RES:
      self.set_t, self.set_way = 0.0, 0
      if self.road is not None:
        self.limit = self.road.mph  # the driver has set this speed on this road

  def take(self, cars: int, v_mph: float) -> None:
    """The car's number, until it shows what the press that switched cruise on has made of it"""
    self.number = (min(cars, max(round(v_mph), FLOOR)) if self.late_t > 0.0 else cars) or self.taken_at or self.cars
    self.late_t -= self.dt
    if not self.button:
      self.taking_t -= self.dt

  def drop_offer(self) -> None:
    """Not answered: it is asked again when it fits"""
    if self.offer is not None:
      self.limit, self.in_a_gap, self.offer = self.offer.before, self.offer.in_a_gap or self.in_a_gap, None

  def follow(self, road: Limit, calm: bool) -> None:
    """Another limit"""
    wanted, before = self.choice.set_speed(road.mph), self.limit
    if self.set_t < JUST_SET_T and self.set_way <= 0:  # what they get by going faster only counts for the limit before
      higher = road.mph > before
      if self.set_way == 0:  # SET means this speed, on both sides of the sign
        wanted = self.number if not before else max(wanted, self.number) if higher else min(wanted, self.number)
      elif not before or not higher:
        wanted = min(wanted, self.number)

    self.offer = None  # that was for the road before
    faster = wanted > self.number
    if faster and self.choice.mode == AUTOMATIC and not calm:
      return
    gap, self.in_a_gap = self.in_a_gap, False
    self.limit, self.held_t = road.mph, 0.0
    now = wanted if self.raises else min(wanted, self.cars or wanted)
    if self.choice.mode == ASK and self.number < now < wanted and now < tapped(self.number, RES, 0.0, False):
      now = self.number  # not a question for 1 mph: a press as any other gives more
    if now != self.number:
      if self.choice.mode == ASK if faster else road.freeway and road.mph >= FAST_LIMIT and self.number - now >= BIG_DROP:
        self.make_offer(Offer(now, RES if faster else SET, before, gap))
        return
      self.number, self.by_map = now, True
    if self.number < wanted:
      self.make_offer(Offer(wanted, RES, before, gap, more=True))

  def make_offer(self, offer: Offer) -> None:
    self.offer, self.offer_t, self.shown_t = offer, 0.0, 0.0

  # The driver's hand

  def press(self, button: int, engaged: bool) -> None:
    self.button, self.held = button, 0
    self.pressed, self.pressed_t, self.rest_t = button, 0.0, 0.0
    if engaged and self.taking_t > 0.0:  # another one so soon: from here on they are counted as always. The car's own number has no limit
      self.number, self.taking_t = self.taken_at if self.late_t > 0.0 or not self.number else self.number, 0.0
    self.counts = engaged and self.number > 0
    if self.counts and button == SET and self.raises:
      self.number = self.at_most_the_cars()  # down from what is on the dash, if it was still going up
    if self.counts and self.offer is not None and not (self.offer.more and button == RES):
      if not self.offer.more and self.shown_t < NOTICED_T:
        self.drop_offer()
      elif button == self.offer.way:
        self.change(self.offer.number)
        self.counts = False
        if button == RES and self.by_limit is not None and self.number < self.by_limit:
          self.make_offer(dataclasses.replace(self.offer, number=self.by_limit, more=True))
          return
      self.offer = None

  def hold(self) -> None:
    if self.counts and self.held >= HOLD_FRAMES and (self.held - HOLD_FRAMES) % HOLD_STEP_FRAMES == 0:
      self.change(self.number + self.button, beyond=True)
    self.held += 1

  def release(self, v_mph: float) -> None:
    if self.counts and self.held <= HOLD_FRAMES:
      number, most = tapped(self.number, self.button, v_mph, self.gas_frames <= GAS_FRAMES), self.by_limit
      if self.button == RES and most is not None and number > most and not self.beyond and not self.raises:
        number = max(most, self.number)
      if number != self.number or self.button == SET:
        self.change(number, beyond=self.button == SET or self.raises)  # on the gas SET can take it up, too
      else:
        self.held_t = HELD_T
    elif self.taking_t > 0.0:
      self.taking_t = TAKEN_T  # the car's number has to show this one, too
    self.button = 0

  def change(self, number: int, beyond: bool = False) -> None:
    """beyond: if that is past the limit, it is meant"""
    number = min(max(number, LOWEST), HIGHEST)
    slower = number < self.number or self.button == SET
    if slower and self.road is not None and self.road.mph != self.limit and self.choice.set_speed(self.road.mph) > number:
      self.limit = self.road.mph  # it only waited for a straight road, or for the buttons: this is a no to it
    self.set_way = self.button if number == self.number else 1 if number > self.number else -1
    self.set_t, self.by_map = 0.0, False
    if self.road is not None and (most := self.by_limit) is not None:
      if beyond and number > max(most, self.number):
        self.past = self.road.mph
    elif number > self.number and self.choice.mode != OFF:
      self.in_a_gap = True
    self.number = number
    self.held_t = 0.0
    if self.offer is not None and self.offer.more:
      if self.button == SET or number >= self.offer.number:
        self.offer = None
      else:
        self.offer_t = self.shown_t = 0.0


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
    engines = self.car_state.engine_set_speed
    self.set_speed.raises, self.set_speed.engines = self.car_state.mph and 0 < engines <= CARS_HIGHEST and not self.car_state.cruise_taps.failed, engines
    number = self.set_speed.update(CS.cruiseState.available, CS.cruiseState.enabled, cars, events, CS.vEgo * CV.MS_TO_MPH, CS.gasPressed,
                                   self.calm_t >= CALM_T, road, self.sm['selfdriveState'].alertType == QUESTION)
    self.car_state.wanted_set_speed = self.set_speed.needs
    shown = self.set_speed.shown(number)
    if number != cars:
      CS.vCruise = float(number * CV.MPH_TO_KPH)
    if shown != cars:
      CS.vCruiseCluster = float(shown * CV.MPH_TO_KPH)
    self.publish(shown, road)

  def publish(self, number: int, road: Limit | None) -> None:
    """Before carState: whoever sees the new set speed there has to know whose it is"""
    choice, offer, by_map, hint = self.set_speed.choice, self.set_speed.offer, self.set_speed.by_map, self.set_speed.hint
    now = (number, by_map, offer, hint)
    if now != self.told or self.frame % SEND_FRAMES == 0:
      msg = messaging.new_message('astralpilotCruise', valid=True)
      out = msg.astralpilotCruise
      out.mode, out.offset, out.offsetIsPercent = choice.mode, choice.offset, choice.percent
      out.speedLimit = float((road.mph if road is not None else 0.0) * CV.MPH_TO_MS)
      out.setSpeed = float(number * CV.MPH_TO_MS)
      out.offered = float((offer.number if offer is not None and not offer.more else 0) * CV.MPH_TO_MS)
      out.hint = hint
      out.byMap = by_map
      out.atLimit = road is not None and choice.mode != OFF and number == choice.set_speed(road.mph)
      out.carSetSpeed = float((self.set_speed.engines if self.set_speed.raises else self.set_speed.cars) * CV.MPH_TO_MS)
      self.pm.send('astralpilotCruise', msg)
      self.told = now
    self.frame += 1
