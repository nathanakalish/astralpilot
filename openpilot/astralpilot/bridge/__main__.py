"""Starts the link: python -m openpilot.astralpilot.bridge

First it steps back behind everything that drives, before it loads what it needs: when memory runs out, the system ends this process, manager starts it again
right away, and then loading must not cost openpilot anything either.
"""
import contextlib
import os
import time


def step_back() -> None:
  os.nice(10)
  with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as f:
    f.write("800")
  with contextlib.suppress(OSError, ValueError):  # not a comma
    os.sched_setaffinity(0, {0, 1, 2, 3})


if __name__ == "__main__":
  step_back()
  time.sleep(2)
  from openpilot.astralpilot.bridge.link import main
  main()
