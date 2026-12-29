"""The speed limit of the road the car is on, from OpenStreetMap.

  build.py     makes the map files from an extract of OpenStreetMap. Not run on the device
  square.py    a map file: the roads of a square of 2 by 2 degrees, with their limits
  files.py     keeps the squares around the car on the device, and those of chosen regions
  choice.py    which regions those are
  matcher.py   which road the car is on
  daemon.py    puts them together: GPS in, astralpilotMap out
"""
from openpilot.common.params import Params


def is_needed(params: Params) -> bool:
  """Somebody wants to know about the road the car is on"""
  # cruise that follows the limit needs openpilot's gas and brakes, which are alpha on the car that has it, and mph
  by_cruise = params.get("SpeedLimitCruise", return_default=True) != 0 and params.get_bool("AlphaLongitudinalEnabled") and not params.get_bool("IsMetric")
  return params.get("SpeedLimitSign", return_default=True) != 0 or params.get_bool("StreetName") or by_cruise
