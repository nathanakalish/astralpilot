Astralpilot 0.1 (2026-12-26)
========================
* The first version, on openpilot 1.0. It drives as openpilot does, but on the Subaru Impreza 2020-22 and Crosstrek 2020-23 it has more:
* Steering with openpilot's torque controller, which lets go in time where the power steering would fault and tells you when a turn is too tight for it. One lane change per signal. It pauses while you signal for a turn under 25 mph
* Gas and brakes, as alpha longitudinal: closer following at low speed, early and even braking, soft stops, and set speeds from 5 mph. Off until you switch it on, and the car's own emergency braking is off with it
* Steering without cruise: it stays on after you brake, and a tap on the wheel on the screen switches only the steering. Off until you switch it on
* A name, a star and a version of its own
* Pleiades, a theme for the comma four: a star cluster behind the home screen, and blue in place of green while driving
* The road stays in color while Astralpilot drives
* Tailscale in the network settings: a private network for your own devices, to reach the comma over SSH from anywhere. Off until you switch it on
* A bridge in the network settings: scan the code of an Astralpilot Bridge, a program for your own server, and it keeps all your drives, and lets you change settings and update the comma from its page. Off until you do
* An About page at the end of the settings

