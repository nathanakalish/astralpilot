"""Starts the daemon: python -m openpilot.astralpilot.maps"""
import time

from openpilot.astralpilot.background import step_back

if __name__ == "__main__":
  step_back()
  time.sleep(2)
  from openpilot.astralpilot.maps.daemon import main
  main()
