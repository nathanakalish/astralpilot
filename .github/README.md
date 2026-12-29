# Astralpilot

Astralpilot is a driver assistance system for the comma four and the comma 3X. It is based on [openpilot](https://github.com/commaai/openpilot) 1.0 by comma.ai, and is
not affiliated with or endorsed by comma.ai.

It drives as openpilot does, with a look of its own. One car has more: on the Subaru Impreza 2020-22 and Crosstrek 2020-23 it steers, follows and stops in a way made
for that car. It can also keep to the middle of the lane, and keep steering after you brake, if you switch that on. Astralpilot's own settings are only on the comma
four's screen for now. [CHANGELOG.md](../CHANGELOG.md) says what each version brings.

> [!WARNING]
> This is a driver assistance system, not a self-driving car. You have to pay attention at all times and be ready to take over. You are responsible for following
> local laws and regulations.

## Help

- Something wrong with Astralpilot: open an issue here. Please don't post your device's Dongle ID.
- Broken hardware: [comma.ai/support](https://comma.ai/support). comma.ai looks into problems that also happen with their own software, so try that first.

## Safety

openpilot's safety model, driver monitoring and tests are part of Astralpilot. See openpilot's [SAFETY.md](../docs/SAFETY.md).

For the one car above there is more in the safety code, in our [opendbc](https://github.com/nathanakalish/opendbc) and [panda](https://github.com/nathanakalish/panda):

- Astralpilot can control gas and brakes, which openpilot offers for other cars. The limits depend on speed, and stand for 2 m/s² and -3.5 m/s². As in openpilot this
  is alpha, off until you switch it on, and switches the car's own emergency braking off.
- With the setting "steering without cruise", also off until you switch it on, the brake pedal ends gas and brakes but not the steering. The car's main switch ends both.
  The limits on steering stay the same, you can always steer against it, and driver monitoring runs as it does with cruise on.

All of openpilot's safety tests are still there and pass, along with new ones for this. For every other car the safety code behaves as openpilot's.

## User data

By default, Astralpilot uploads driving data to comma's servers, as openpilot does, where you can see it in [comma connect](https://connect.comma.ai/). openpilot's
README says about it:

> openpilot logs the road-facing cameras, CAN, GPS, IMU, magnetometer, thermal sensors, crashes, and operating system logs.
> The driver-facing camera and microphone are only logged if you explicitly opt-in in settings.
>
> By using openpilot, you agree to [our Privacy Policy](https://comma.ai/privacy). You understand that use of this software or its related services will generate certain types of user data, which may be logged and stored at the sole discretion of comma. By accepting this agreement, you grant an irrevocable, perpetual, worldwide right to comma for the use of this data.

To stop this, turn off **comma connect** in the network settings. Then nothing is uploaded to comma, and the device doesn't check in with your comma account. Turning it
back on only uploads drives from then on.

With the speed limit sign or the street name switched on, Astralpilot downloads the map of your area from
[astralpilot-maps](https://github.com/nathanakalish/astralpilot-maps) on GitHub, in squares of 2 by 2 degrees, and the next ones when you come within about 30 miles of
them. So GitHub can tell roughly which region you are in, or which states you load beforehand. Where exactly you are is worked out on the device.

## Licensing

The maps for the speed limit sign and the street name are made from [OpenStreetMap](https://www.openstreetmap.org/copyright): © OpenStreetMap contributors, under the Open Database License 1.0.

openpilot is released under the MIT license, and so are the changes made here. See [LICENSE](../LICENSE). openpilot's README says:

> openpilot is released under the MIT license. Some parts of the software are released under other licenses as specified.
>
> Any user of this software shall indemnify and hold harmless Comma.ai, Inc. and its directors, officers, employees, agents, stockholders, affiliates, subcontractors and customers from and against all allegations, claims, actions, suits, demands, damages, liabilities, obligations, losses, settlements, judgments, costs and expenses (including without limitation attorneys’ fees and costs) which arise out of, relate to or result from any use of this software by user.
>
> **THIS IS ALPHA QUALITY SOFTWARE FOR RESEARCH PURPOSES ONLY. THIS IS NOT A PRODUCT.
> YOU ARE RESPONSIBLE FOR COMPLYING WITH LOCAL LAWS AND REGULATIONS.
> NO WARRANTY EXPRESSED OR IMPLIED.**
