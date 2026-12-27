#!/usr/bin/env python3
"""Runs while Tailscale is switched on: installs it, starts it, and writes what the screen shows into TailscaleState.

A daemon, as athenad: it outlives a restart of openpilot, and openpilot drives on without it.
"""
import os
import subprocess
import time
import urllib.error
from collections.abc import Callable

from openpilot.astralpilot.tailscale.client import Tailscale
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.time_helpers import system_time_valid

NEW_LINK = 20 * 60  # s: a sign-in link doesn't last forever
GONE = 15  # s without a tailscaled before we start one: whoever runs it may be restarting it
RETRY = (5, 15, 60, 300)  # s after a failed download or start
NO_INTERNET_RETRY = 10  # s
FIRST_UPDATE = 5 * 60  # s after the start, when nothing else is going on any more
UPDATE = 24 * 60 * 60  # s between two looks for an update
UPDATE_RETRY = 60 * 60  # s


class Daemon:
  def __init__(self, params: Params, tailscale: Tailscale, clock: Callable[[], float] = time.monotonic):
    self.params, self.tailscale, self.clock = params, tailscale, clock
    self.shown: dict | None = None
    self.failures = 0
    self.next_start = 0.0
    self.next_update = clock() + FIRST_UPDATE
    self.updater: tuple[subprocess.Popen, tuple[int, int]] | None = None  # while it runs, and which program was there before
    self.last_seen: float | None = None  # when a tailscaled last ran
    self.asked: float | None = None  # when for a sign-in link
    self.reconnected = False

  def enabled(self) -> bool:
    return self.params.get_bool("TailscaleEnabled")

  def show(self, state: str, **more) -> None:
    new = {"state": state, **more}
    if new != self.shown:
      self.shown = new
      self.params.put("TailscaleState", new, block=True)

  def failed(self, what: str) -> None:
    cloudlog.exception(f"tailscale: {what}")
    self.next_start = self.clock() + RETRY[min(self.failures, len(RETRY) - 1)]
    self.failures += 1
    self.show("error", error=what)

  def step(self) -> None:
    now = self.clock()
    if self.tailscale.find() is None:
      self.asked = None
      if now >= self.next_start and (self.last_seen is None or now - self.last_seen > GONE):
        if self.tailscale.installed():
          self.start()
        else:
          self.install()
      return
    self.last_seen = now

    status = self.tailscale.status() or {}
    backend, me = status.get("BackendState"), status.get("Self") or {}
    online = me.get("Online", True)

    # without internet a sign-out would fail and leave the device on the tailnet: it waits
    if self.params.get_bool("TailscaleSignOut") and (backend != "Running" or online):
      self.params.remove("TailscaleSignOut")
      self.asked = None
      if not self.tailscale.sign_out():  # the connection was just lost: it is still on the tailnet, but only comes back after a restart
        cloudlog.error("tailscale: sign out failed")
        self.tailscale.connect()
        self.tailscale.stop()
        self.last_seen = None
      return

    if backend == "Running":
      self.failures, self.asked = 0, None
      self.show("on", name=(me.get("DNSName") or "").rstrip("."), ip=next(iter(status.get("TailscaleIPs") or []), ""), expires=(me.get("KeyExpiry") or "")[:10],
                online=online)
      self.update()
    elif backend == "NeedsLogin":
      link = status.get("AuthURL") or ""
      if self.asked is None or now - self.asked > (NEW_LINK if link else 30):
        self.asked = now
        self.tailscale.sign_in()
      self.show("sign_in", url=link)
    elif backend == "NeedsMachineAuth":
      self.show("approval")
    elif backend == "Stopped":
      if not self.reconnected:  # switched on here means on; after that `tailscale down` is respected
        self.reconnected = True
        self.tailscale.connect()
      self.show("stopped")
    else:
      self.show("starting")

  def start(self) -> None:
    self.show("starting")
    try:
      self.tailscale.start()
      self.next_start = self.clock() + 5
    except Exception:
      self.failed("could not start")

  def install(self) -> None:
    if not system_time_valid():  # it comes from the internet, and without it no download can be trusted
      self.show("waiting")
      return
    self.show("downloading", progress=0)
    try:
      if self.tailscale.install(lambda percent: self.show("downloading", progress=percent // 5 * 5), self.enabled):
        self.failures = 0
    except (urllib.error.URLError, TimeoutError, ConnectionError):
      self.next_start = self.clock() + NO_INTERNET_RETRY
      self.show("waiting")
    except Exception:
      self.failed("download failed")

  def update(self) -> None:
    """Tailscale updates itself. Only the restart into the new version is up to us: its updater doesn't know how ours is started"""
    if self.updater is not None:
      process, before = self.updater
      if process.poll() is None:
        return
      self.updater = None
      if self.tailscale.build() != before:
        cloudlog.event("tailscale updated")
        self.tailscale.stop()
        self.last_seen = None  # start the new one right away
      elif process.returncode != 0:
        cloudlog.error(f"tailscale: the updater ended with {process.returncode}")
        self.next_update = self.clock() + UPDATE_RETRY
    elif self.clock() >= self.next_update and self.params.get_bool("IsOffroad") and self.tailscale.ours():
      self.next_update = self.clock() + UPDATE
      self.updater = self.tailscale.update(), self.tailscale.build()

  def run(self) -> None:
    while self.enabled():
      try:
        self.step()
      except Exception:
        self.failed("unexpected error")
      time.sleep(1)
    if self.updater is not None:
      self.updater[0].terminate()
    self.tailscale.stop()
    self.params.remove("TailscaleState")


def main() -> None:
  os.nice(5)
  Daemon(Params(), Tailscale()).run()


if __name__ == "__main__":
  main()
