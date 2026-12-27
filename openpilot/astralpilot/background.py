"""For the processes that may never get in the way of driving. They call this before they load what they need: when memory runs out, the system ends them first,
manager starts them again right away, and then loading must not cost openpilot anything either.
"""
import contextlib
import os


def step_back() -> None:
  os.nice(10)
  with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as f:
    f.write("800")
  with contextlib.suppress(OSError, ValueError):  # not a comma
    os.sched_setaffinity(0, {0, 1, 2, 3})
