"""Astralpilot's own driving, for one car: SUBARU_IMPREZA_2020 (Impreza 2020-22, Crosstrek 2020-23).

It was made and measured on that car, so nothing in this folder may act on another one. comma's files ask the functions below which class to use, and for every
other car the answer is comma's own. tests/test_other_cars.py holds them to it. The car's side of it is in opendbc/car/subaru/impreza_2020/.

  planner.py       follows, stops and pulls away. The list of its helpers is at the top of the file
  longcontrol.py   from the planner's request to the acceleration asked of the car
  steer_control.py from the turn it wants to the torque on the wheel
  lane_change.py   one lane change per signal
  lane_center.py   keeps the car in the middle of its lane
  turn_limit.py    tells the driver when a turn is too tight for the power steering
  dash_speed.py    cruise by the car's own speedometer
  limit_cruise.py  a set speed that follows the speed limit
  steering.py      steering that stays on without cruise, and that can be switched off with it
"""
from openpilot.common.params import Params

FINGERPRINT = "SUBARU_IMPREZA_2020"


def is_ours(CP) -> bool:
  return CP.carFingerprint == FINGERPRINT and not CP.passive


# comma's files import this one, some of them early and in every process: so the rest is only imported where it is used

def longitudinal_planner(CP):
  if is_ours(CP) and CP.openpilotLongitudinalControl:
    from openpilot.astralpilot.driving.planner import LongitudinalPlanner
  else:
    from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  return LongitudinalPlanner(CP)


def long_control(CP):
  if is_ours(CP) and CP.openpilotLongitudinalControl:
    from openpilot.astralpilot.driving.longcontrol import LongControl
  else:
    from openpilot.selfdrive.controls.lib.longcontrol import LongControl
  return LongControl(CP)


def torque_control(CP, CI, dt):
  if is_ours(CP):
    from openpilot.astralpilot.driving.steer_control import SteerControl as LatControl
  else:
    from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque as LatControl
  return LatControl(CP, CI, dt)


def desire_helper(CP):
  if is_ours(CP):
    from openpilot.astralpilot.driving.lane_change import DesireHelper
  else:
    from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
  return DesireHelper()


def lane_centering(CP):
  """None for other cars: where they are in the lane is up to the model"""
  if not is_ours(CP):
    return None
  from openpilot.astralpilot.driving.lane_center import LaneCenter
  return LaneCenter()


def speedometer(CP):
  """None for other cars: theirs may show what the wheels say"""
  if not (is_ours(CP) and CP.openpilotLongitudinalControl):
    return None
  from openpilot.astralpilot.driving.dash_speed import Speedometer
  return Speedometer()


def limit_follower(CP, CI):
  """None for other cars: their set speed is the car's or comma's"""
  if not (is_ours(CP) and CP.openpilotLongitudinalControl):
    return None
  from openpilot.astralpilot.driving.limit_cruise import LimitCruise
  return LimitCruise(CI.CS)


def set_safety_param(CP, params: Params) -> None:
  """Tells the panda whether steering without cruise is wanted. It is fixed from here until the car is off again."""
  if is_ours(CP) and params.get_bool("SteeringWithoutCruise"):
    from opendbc.car.subaru.values import SubaruSafetyFlags
    CP.safetyConfigs[0].safetyParam |= SubaruSafetyFlags.STEERING_ALONE.value


def is_steering(CP, sm) -> bool:
  """Whether openpilot is to steer now, for controlsd."""
  if not is_ours(CP):
    return sm['selfdriveState'].active
  # with cruise on, a selfdrived that is gone is the panda's and comma's to deal with
  return sm['astralpilotState'].steering and (sm['selfdriveState'].enabled or sm.alive['astralpilotState'])


def is_engaged(sm) -> bool:
  """Whether openpilot has any of the car: cruise, or the steering alone. For the screen and the sounds."""
  return sm['selfdriveState'].enabled or sm['astralpilotState'].steeringAlone


STEERING_TIMEOUT = 0.5  # s


def selfdrive_timeout(sm, commas: float) -> float:
  """s without a word from selfdrived until the driver is told. With cruise on, the car goes on for a while. Steering alone doesn't, so that can't wait"""
  if 'astralpilotState' in sm.data and sm['astralpilotState'].steeringAlone and not sm['selfdriveState'].enabled:
    return STEERING_TIMEOUT
  return commas


def is_partly_engaged(sm) -> bool:
  """Cruise without the steering, or the steering without cruise. Not for other cars, which have no astralpilotState"""
  return is_engaged(sm) and sm['selfdriveState'].enabled != sm['astralpilotState'].steering
