"""The speed limit of the road the car is on, from OpenStreetMap.

  build.py     makes the map files from an extract of OpenStreetMap. Not run on the device
  square.py    a map file: the roads of a square of 2 by 2 degrees, with their limits
  files.py     keeps the squares around the car on the device, and those of chosen regions
  choice.py    which regions those are
  matcher.py   which road the car is on
  daemon.py    puts them together: GPS in, astralpilotMap out
"""
