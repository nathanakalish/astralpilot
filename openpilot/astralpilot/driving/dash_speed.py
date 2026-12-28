"""Cruise by the car's own speedometer.

openpilot takes the speed from the wheels. This car's speedometer shows 1% less, so with 70 set it stands at 69. With the setting on, the set speed is meant
as the speedometer shows it, and the speed on the screen is the speedometer's. Steering, distances and everything else go by the wheels as before.

Neither is the true speed: by GPS that is another 2% less.
"""
from openpilot.common.params import Params
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET

SHARE = 0.99  # of the wheels' speed: from the number the car takes when cruise is set at the present speed, 27 times on the road


class Speedometer:
  def __init__(self):
    self.on = False

  def read_params(self, params: Params) -> None:
    self.on = params.get_bool("MatchSpeedometer")

  def update(self, CS) -> None:
    if not self.on:
      return
    CS.vEgoCluster = float(CS.vEgoCluster * SHARE)
    if 0.0 < CS.vCruise < V_CRUISE_UNSET:  # vCruiseCluster stays the number on the dash
      CS.vCruise = float(CS.vCruise / SHARE)
