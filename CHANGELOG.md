Astralpilot 0.1 (2026-12-26)
========================
* The first version, on openpilot 1.0 and what comma has added since. It drives as openpilot does, but on the Subaru Impreza 2020-22 and Crosstrek 2020-23 it has more:
* Steering made for this car's wheel and its friction, without jerks. It lets go in time where the power steering would fault, and tells you when a turn is too tight for it. One lane change per signal. It pauses while you signal for a turn under 25 mph
* Lane centering: a light pull to the middle of the lane and off its lines, where the driving model picks its own place. Off until you switch it on
* Gas and brakes, as alpha longitudinal: closer following at low speed, early and even braking, soft stops, and set speeds from 5 mph. Off until you switch it on, and the car's own emergency braking is off with it
* Match the speedometer: the set speed goes by the car's own speedometer, and so does the speed on the screen. Off until you switch it on
* Cruise at the speed limit: the set speed changes when the limit does, up to 15 mph or 15% above or below it. Ask first slows down by itself, and asks before it speeds up. Automatic does both by itself. Both ask before they slow down by 10 mph or more on a freeway. You answer with RES or SET on the steering wheel. It never goes above the car's own set speed, because the car would switch cruise off: when the limit is higher, the screen tells you to press RES. Taps on RES stop at the limit, but extra ones count for later, when the limit goes up. Holding RES goes faster than the limit. The limits are from OpenStreetMap, which can be wrong, and it only works in mph. Off until you switch it on
* Steering without cruise: it stays on after you brake, and a tap on the wheel on the screen switches only the steering. Off until you switch it on
* A name, a star and a version of its own
* Pleiades, a theme for the comma four: a star cluster behind the home screen, and its color, between blue and purple, in place of green while driving
* The road stays in color while Astralpilot drives
* Path colors on the comma four, for cars whose gas and brakes Astralpilot controls: amber where it means to slow down, red while it brakes hard or for a stop, white while you have the gas
* A speed limit sign on the comma four, with the limits from OpenStreetMap, in the USA and Canada: never, when it changes, or always. It looks like the signs along the road, SPEED LIMIT in mph or MAXIMUM in km/h. Never until you choose
* The name of the street on the comma four, for a moment when it changes, in the USA and Canada. Off until you switch it on
* Maps for drives without a signal: the map around the car loads by itself, and in the settings you can load states, provinces or a whole country beforehand
* Tailscale in the network settings: a private network for your own devices, to reach the comma over SSH from anywhere. Off until you switch it on
* A bridge in the network settings: scan the code of an Astralpilot Bridge, a program for your own server, and it keeps all your drives, and lets you change settings, choose maps and update the comma from its page. Off until you do
* More on the bridge: where the car is, how the device is doing, and what the road cameras see right now. While the car is off, it can also restart the device and reset its calibration. Full-quality video is sent when you ask for a minute of it
* Cabin camera view: see inside your car live from the bridge, only while parked or always. It's off until you turn it on, which only works on the comma itself, and the video isn't saved
* A comma connect switch in the network settings. When it's off, nothing is uploaded to comma, and the device doesn't check in with your comma account. It's on by default, as in openpilot
* Quiet mode: no chimes when Astralpilot engages or disengages. Warnings stay at full volume, and so does the chime when the car turns cruise off by itself
* An update that doesn't start is taken back by itself, and in the software settings you can go back to the version from before the last update
* An About page at the end of the settings
* Three mistakes in openpilot put right: video you bookmark is now really deleted last, the car's own location recovers within seconds after a sensor was wrong for a moment, and a setting saved by another version can't keep the screen from starting
* All settings of its own are only on the comma four's screen for now

