# Device pages

[Guide](README.md) › Device pages

Each device that is present has a tab. Every device page has the same layout:

- **The header:** the device's name, its firmware, and two status pills. *Link* is the serial connection between
  the PC and the device. *Client* says whether an imaging program is connected to it.
- **Tiles:** the main readings at a glance.
- **A chart** of its readings, with the same time ranges, views, band, PNG and CSV as the
  [Overview's chart](3-overview.md#the-chart-of-everything).
- **Controls:** the same motors and outputs your imaging program uses. While a program is connected they lock, so a
  click on the page can't spoil an exposure; *Unlock* lets you change something deliberately.
- **Settings** that belong to the device, and **Open on a phone** with a QR code.

Settings are saved per device, by its serial number where it has one. They come back when you plug it in again.

## Moonlite NiteCrawler

![The NiteCrawler's page](img/nitecrawler.png)

- **Focuser and rotator:** go to a position or angle, or step by ±1 to ±5000 steps (±1 to ±90° for the rotator, on
  a dial). *Set position* and *Sync to this angle* tell the NiteCrawler where it is without moving; *Find home…*
  homes the motors. **Stop** and *Stop all motors* halt them, also while homing, and are never locked.
- **The aux motor** has the same controls, and can be served as a second focuser (Alpaca Focuser #1).
- **Motion settings:** the focus maximum, backlash for each motor, and the rotator's direction (*Reverse* turns the
  angle the other way for your imaging program; the sky angle stays where it is).
- **The NiteCrawler's display:** backlight brightness while in use and after it dims (keep that low at night).
- Readings: focuser, rotator and aux positions, the NiteCrawler's temperature probe, supply voltage, limit and home
  switches.

## WandererBox Plus V3 power box

![The WandererBox's page](img/box.png)

- **Outputs:** the USB ports' power, DC2 (on/off and its voltage) and DC4–6. Your imaging program sees these as
  switches. *Ask before switching off* guards against cutting power to a camera by accident.
- **Dew heater** (on the DC3 jack), in one of these modes:

  | Mode | What it does |
  |---|---|
  | Off | No heating. |
  | Manual | A fixed power you choose. |
  | Constant temperature | Holds the lens at a temperature you choose (needs the lens probe). |
  | Dew point offset | Holds the lens a number of degrees above the dew point (needs the lens probe and the ambient sensor). |
  | DC3 as a 12 V output | The jack as a plain on/off 12 V output, no heating control. |

  A maximum power applies to every mode. Small automatic changes aren't sent to the box, to spare its memory.
- **Readings:** input voltage, current and power, lens temperature, ambient temperature, humidity, dew point, and how
  far the lens is above the dew point. Your imaging program sees the weather readings as ObservingConditions. Choose
  which readings the box serves, and what it reports when a probe is missing.
- **History files:** download, open the folder, or clear them.

## WandererCover V4-EC flat panel

![The flat panel's page](img/panel.png)

- **Cover:** open, close, or jog it a step (1 to several degrees) either way. A move that stops short (something in
  the way) is reported as an error with the angle it stopped at, not as open or closed.
- **Light:** on with a brightness (0 to 255), or off, for flats. The panel lights only while the cover is closed.
  Your imaging program sees cover and light as a CoverCalibrator.
- **Positions:** the closed and open angles, stored on the panel with *Set*.
- **Heater:** the panel's own dew heater, four levels.
- Readings: cover angle, light, heater, supply voltage.

## WandererCover V3 flat panel

Choose its COM port once, on its driver's card on the [Overview](3-overview.md#drivers): this panel doesn't announce
itself. The driver was written from Wanderer's own firmware and hasn't been tried on a real V3 yet.

- **Cover:** open or close. The panel moves to the positions stored on it; set those once with Wanderer's own
  software, or the cover won't move.
- **Light:** on with a brightness (1 to 255), or off. Opening the cover switches the light off.
- The V3 reports only open or closed: no angle, supply voltage or heater.

## Optec Gemini / Hercules and FocusLynx / ThirdLynx

![The Optec page](img/optec.png)

- **Focuser and rotator:** go to a position or angle, *Halt*, step in and out (− and + for the rotator) by a step
  size you choose, or go to the centre (the middle of the focuser's travel, the rotator's mechanical zero). *Home*
  homes a motor; *Sync* tells it where it is without moving. Your imaging program sees a Focuser and a Rotator
  (FocusLynx: one or two Focusers).
- **Readings:** positions, temperature (with Optec's temperature probe plugged in).
- **Stored settings, read-only:** device type, maximum travel, backlash, home at power-up and temperature
  compensation are shown under *Hub* as Optec's own software set them. The hub never changes them.

## Pegasus Astro power boxes

The Pocket Powerbox, its Advance and Micro, and the Ultimate Powerbox v1, v2 and v3. The hub tells which one is
plugged in, and the page shows what that model has. Tried on a Pocket Powerbox Advance; the others so far on simulated boxes.

- **Outputs:** power, dew heaters, USB ports or relay, on or off. Your imaging program sees them as switches. The
  hub leaves every output as it is when it stops.
- **Adjustable output:** choose its voltage on the page, only while it's off (the Ultimate Powerbox v2's is always
  on). An imaging program can switch it and read the voltage, not change it. What comes out can be a little higher
  than the setting: check that your device accepts that.
- **Dew heaters:** a power you choose, or the box's automatic control, which heats more the closer the air is to its
  dew point. Setting a power yourself switches automatic control off.
- **Switching automatic control off doesn't stop the heaters:** a Pocket Powerbox Advance keeps them at their last power,
  with Pegasus' own software too. Set each to 0 to stop heating.
- **Automatic control needs the temperature and humidity sensor.** The page warns when it's on without a reading: a
  Pocket Powerbox Advance then heats at its full automatic setting.
- **Automatic maximum** (Pocket Powerbox Advance with firmware 2.9 or later; Pegasus calls it aggressiveness): how
  much automatic control heats at most. The box remembers it.
- **Power warning:** the box has switched outputs off because of an overload or, on an Advance, too high an input voltage.
  An Advance can also show it after you switch its 12 V outputs off with very little connected; switching them on
  again clears it.
- **Readings:** input voltage, current, temperature, humidity and dew point. An Advance's current is rough
  below about half an amp and takes up to half a minute to settle.
- A focuser on the box's motor port isn't supported yet. Close Pegasus' own software while the hub runs.

## ZWO ASI cameras

- **Frames are taken by your imaging program.** The page shows the last frame and its details (size, binning,
  when it was taken) until the next exposure starts.
- **Cooler:** on or off, its target temperature, and *Warm up*, which raises the target step by step and switches
  the cooler off once the sensor has reached the room's temperature. While an imaging program is connected it owns
  the cooler: only *Warm up* and *Off* stay on the page, for packing up. When the hub stops, or the driver is turned
  off or updated, a cooled sensor is warmed up first.
- **Dew heater** (the camera's window heater): on and off here at any time, and for imaging programs through the
  camera's *AntiDewHeater* Action (in NINA, with the Device Actions and Commands plugin).
- **A chart** of the sensor temperature, cooler power and target.
- **Camera settings**, kept per camera by its serial number and set each time it is opened: the offset at opening
  (50 unless you change it; an imaging program can still set its own), the fan and USB bandwidth (where the camera
  has them), the warm-up rate, and *Re-cool after a replug* (off unless you turn it on: a camera that was unplugged
  and plugged back in gets its cooler switched on again to the same target).
- A camera with a second sensor for guiding (the ASI2600MC Duo) shows it as a camera of its own. The custom ID set
  with ZWO's tools names the tab.
- Don't use ZWO's own ASCOM camera driver for the same camera at the same time.

Next: [Imaging programs](5-alpaca-programs.md)
