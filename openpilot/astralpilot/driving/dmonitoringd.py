"""Runs comma's driver monitoring, and tells it that openpilot is engaged while it only steers as well.

dmonitoringd asks selfdriveState for that, which means cruise. Its own code stays as it is: it gets a SubMaster whose answer to that question also counts the
steering. For every other car, and with cruise on, the answers are the messages' own.

And the gas is no sign of an attentive driver then. comma takes it for one, because with cruise on it is a moment's override; with cruise off the driver's foot
is on it nearly all the time, and without a face to see nothing would ever ask for a hand on the wheel.
"""
from types import SimpleNamespace

from openpilot.cereal import messaging
from openpilot.selfdrive.monitoring import dmonitoringd as commas


class WithoutGas:
  """The car's state, with nobody on the gas"""
  gasPressed = False

  def __init__(self, carstate):
    self._carstate = carstate

  def __getattr__(self, name):
    return getattr(self._carstate, name)


class SubMaster(messaging.SubMaster):
  def __init__(self, services, poll=None):
    # it isn't there for other cars, so it is never waited for
    super().__init__([*services, 'astralpilotState'], poll=poll, ignore_alive=['astralpilotState'], ignore_avg_freq=['astralpilotState'],
                     ignore_valid=['astralpilotState'])

  def __getitem__(self, s):
    message = super().__getitem__(s)
    if s in ('selfdriveState', 'carState') and self.steers_alone():
      return SimpleNamespace(enabled=True) if s == 'selfdriveState' else WithoutGas(message)
    return message

  def steers_alone(self) -> bool:
    return self.alive['astralpilotState'] and super().__getitem__('astralpilotState').steeringAlone and not super().__getitem__('selfdriveState').enabled


def main():
  commas.messaging = SimpleNamespace(PubMaster=messaging.PubMaster, SubMaster=SubMaster, new_message=messaging.new_message)  # ty: ignore[invalid-assignment]
  commas.dmonitoringd_thread()


if __name__ == '__main__':
  main()
