# Changes

What changed in each release of the Alpaca Hub and its drivers. Newest first. Each heading is
`## <Hub | driver key> <version> (<date>)`: `packaging/build.py release` takes each new version's notes from here
for the hub's update check, and refuses a release whose new versions have no entry.

## Hub 0.4.6 (2026-12-26)
- A device that never speaks first (the WandererCover V3) gets a COM port chooser on its driver's card on the
  Overview. The hub asks for that device only on the port chosen there, and never where another device is talking,
  so a device that acts on any byte it receives (the WandererBox) is never sent anything while the hub looks.
- Fixed: now and then after the hub started, a device could stay red ("not answering") on the Overview although it
  worked, until its driver or the hub was started again.

## wcoverv3 0.1.0 (2026-12-26)
- New driver: the WandererCover V3 as an Alpaca CoverCalibrator (open, close, light 0-255), with its own tab, "Flat
  panel V3". The V3 reports only open or closed: no angle, supply or heater.
- The V3 says nothing until asked, so choose its COM port once on its card on the Overview (under Drivers), as you
  choose its COM port and model in Wanderer Empire.
- Written from Wanderer's own V3 firmware (20241104) and tried on a real V3 with that firmware, from NINA and
  with ConformU. The cover takes about 17 seconds to open or close. Needs Alpaca Hub 0.4.6 or newer.

## pegasus 0.1.1 (2026-12-26)
- The page now says that switching automatic dew control off can leave the heaters on at their last power (a Pocket
  Powerbox Advance does, with Pegasus' own software too): set each to 0 to stop heating. Nothing else has changed.
- Tried with a real dew heater and the temperature and humidity sensor on a Pocket Powerbox Advance: the heater's
  powers, automatic control and its maximum.

## Hub 0.4.5 (2026-12-26)
- A driver that changes an open serial port's speed now reaches the real port. Before, the change was lost, so a
  device behind a shared USB chip and with a speed of its own (the Pegasus power boxes) wasn't recognised.

## pegasus 0.1.0 (2026-12-26)
- New driver: Pegasus Astro power boxes. Pocket Powerbox, Pocket Powerbox Advance and Micro, Ultimate Powerbox v1, v2
  and v3; the hub tells which one is plugged in. Tried on a Pocket Powerbox Advance (first generation, firmware
  2.11.1): every output switched and measured, the USB cable pulled and put back, and used from NINA. The other models so far on
  simulated boxes only. Needs Alpaca Hub 0.4.5 or newer.
- Each is a Switch with the outputs that model has (power, dew heaters and their automatic control, adjustable output,
  relay, USB ports) and its input voltage and current, and an ObservingConditions with temperature, humidity and dew
  point.
- Power outputs are on or off. An adjustable output's voltage is set on the page, only while that output is off (the
  Ultimate Powerbox v2's is always on); imaging programs can read it and switch the output, not change the voltage.
- On a Pocket Powerbox Advance with firmware 2.9 or later, the page also sets how much automatic dew control heats at
  most (Pegasus' "aggressiveness").
- The page warns when automatic dew control is on but the box reads no temperature: a Pocket Powerbox Advance then
  heats at its full automatic setting.
- A Pocket Powerbox Advance's power warning means it has cut its 12 V outputs (overload, or too high an input voltage), but
  it can also come on after you switch them off with very little connected. Switching them on again clears it.
- A focuser on the box's motor port isn't supported yet.

## Hub 0.4.4 (2026-12-22)
- Available drivers on the Overview, under Drivers: the published drivers that aren't on this PC, each with its
  version, date, size and notes, to install (on the hub's PC) or download. They come from the same list as the
  updates, read once a day or with Check now; nothing more is sent, and nothing is installed unless you ask.

## zwoasi 0.1.0 (2026-11-29)
- New driver: ZWO ASI cameras as Alpaca Cameras, through ZWO's own camera SDK (1.41). Tried on an ASI2600MM Pro
  (frames in NINA, the cooler and Warm up), an ASI2600MC Duo, whose guide sensor appears as a camera of its own,
  and an ASI2600MC Pro; frames from all three line up pixel for pixel with ZWO's own driver's. Other models so far on
  simulated cameras only.
- A camera unplugged and plugged back in comes back by itself. An exposure in progress is lost and reported as an
  error, so the imaging program can take it again. A camera that stops cooling while unplugged (the 2600MC Duo
  does) is reported with its cooler off, for the imaging program to switch on again; or, with "Re-cool after a
  replug" turned on in the camera's settings, the hub switches it back on to the same target itself.
- Frames are 16-bit, sent as ImageBytes when the imaging program asks for it (NINA does), else as the usual JSON.
  Any frame area and binning the program asks for is delivered exactly as asked, from the right place on the sensor
  (ZWO's SDK quietly moves a frame's start; the driver allows for it). A full frame at bin 2 has the same size as
  with ZWO's own driver (3124 x 2088 on a 2600), so existing calibration frames still fit.
- The cooler, its target and cooler power for imaging programs; with none connected, the page can run the cooler too.
  Warm up raises the target step by step, keeping it just above the sensor, and switches the cooler off once the
  sensor has reached the room's temperature (or the camera's highest target); it runs by itself when the hub stops
  or the driver is turned off or updated while the sensor is cold.
- The dew heater (the camera's window heater): on and off on the camera's page, and for imaging programs through
  the camera's AntiDewHeater action (in NINA, with the Device Actions and Commands plugin).
- The offset is set to 50 each time the camera is opened (ZWO's SDK starts at 1), changeable per camera on the
  page; an imaging program can still set its own.
- The camera's custom ID, set with ZWO's own tools, names its tab.
- Guiding through the camera's guide port (ST-4) where it has one.
- The fan and USB bandwidth are kept per camera on its page (where the camera has them) and set each time it is
  opened; imaging programs can reach them through Alpaca's Action.
- Needs Alpaca Hub 0.4.3 or newer.

## Hub 0.4.3 (2026-11-29)
- Download the logs (.zip) on the Overview, under Drivers: the hub's and its drivers' logs in one file, to send
  with a bug report. No settings and no saved history.
- A driver may take up to 2 minutes to start, not 30 s: on a slow PC, or with antivirus scanning each file it loads,
  a driver could fail with "the driver process did not connect" although nothing was wrong with it.
  If one still doesn't start in time, the message suggests adding the hub's folder to the antivirus's exceptions.
- Large replies such as camera frames are passed on in pieces as they arrive, not held whole first, so a
  26-megapixel frame goes through the hub in a fraction of a second without a large amount of memory.
- A driver can take longer to stop when it needs to (a camera warming its sensor up first).
- A USB device whose maker's SDK doesn't report its USB product ID (ZWO cameras) is shown with its own ID, matched
  by its name in Windows, not with another device of the same maker's.

## zwoefw 0.1.2 (2026-11-25)
- A filter wheel that keeps answering with an error (one ZWO's software doesn't explain, seen after the driver was
  updated) is closed and opened again by itself after three tries, as after an unplug, instead of staying stuck
  until the driver is turned off and on.

## zwoeaf 0.1.4 (2026-11-25)
- The same for the focuser: one that keeps answering with an error is closed and opened again by itself.

## zwoefw 0.1.1 (2026-11-25)
- Choosing a filter answers at once, as imaging programs expect, while the wheel turns: on a USB hub shared with a
  busy USB serial adapter, ZWO's call to start a turn can take over a second, and the program had to wait for it.
- Choosing the filter that is already in place answers at once without asking the wheel.

## Hub 0.4.2 (2026-11-25)
- With two or more units of a kind (two filter wheels, two focusers), each keeps the tab name it got the first time:
  "ZWO EFW" and "ZWO EFW #2" no longer swap depending on which one the hub finds first.
- A unit that is gone keeps its number for when it comes back, so a new one gets the next free number. Renumber tabs
  on the driver's card on the Overview forgets the units that aren't plugged in and numbers the rest 1, 2, 3 again
  (not while an imaging program is connected to them). Alpaca numbers and settings don't change.
- Renumber Alpaca numbers on the Overview does the same for the Alpaca numbers (Focuser #0, #1 …), with a warning
  first: the devices here are numbered 0, 1, 2 per kind and numbers kept for devices that are gone are forgotten.
  Imaging programs that chose a device by its number must choose it again.
- Rename on a device's card on the Overview gives it a name of your own, shown on its tab, its card and in Saved
  history; empty brings back its usual name. Without one, a name stored in the device itself is shown (the custom
  ID set with ZWO's software, for the ZWO focuser and filter wheel).
- Saved history lists each device by its name ("ZWO EFW #2", or the one you gave it), also once it's unplugged.
- Charts draw positions and set levels (a focuser's position, a filter slot, a panel's brightness) as the values the
  device really had, in steps, instead of averages it never had; the saved day files take each minute's last value
  for them. The drivers use this from their next versions.

## nitecrawler 1.0.4 (2026-11-25)
- The chart draws the focuser, rotator and aux positions as the steps they really took, not averages. Needs Alpaca
  Hub 0.4.2 or newer.

## optec 1.0.4 (2026-11-25)
- The chart draws the focusers' and rotator's positions as the steps they really took, not averages. Needs Alpaca
  Hub 0.4.2 or newer.

## wcover 1.0.5 (2026-11-25)
- The chart draws the light's brightness and the heater level as the values they were set to, not averages (the
  cover's angle, a sensor reading, is still averaged). Needs Alpaca Hub 0.4.2 or newer.

## zwoeaf 0.1.3 (2026-11-25)
- The focuser's custom ID (set with ZWO's software) is shown as its name when you haven't named it in the hub
  (needs Alpaca Hub 0.4.2 to show).
- The page says the custom ID, like maximum step and backlash, is set with ZWO's own drivers or tools.
- Its chart draws the position as the steps it really took, not averages. Needs Alpaca Hub 0.4.2 or newer.

## zwoefw 0.1.0 (2026-11-25)
- New driver: the ZWO EFW filter wheel as an Alpaca FilterWheel, through ZWO's own EFW SDK (1.8.6). Tried on two
  7-slot EFWs at once: ConformU's FilterWheel test passes on each.
- Its page shows the slot and the filter in it, with a button per slot (locked while an imaging program is
  connected), and the filters' names and focus offsets, kept in the hub for that wheel so every program sees the
  same ones.
- A turn the hub didn't start (another program with the wheel open) and a turn that doesn't finish are shown; the
  SDK can't stop a turn.
- Needs Alpaca Hub 0.4.2 or newer.

## zwoeaf 0.1.2 (2026-11-24)
- The page says when the focuser was moved by another program (or the hand controller), and from where to where:
  the EAF can be opened by two programs at once, for example ZWO's own ASCOM driver while the hub holds it.

## zwoeaf 0.1.1 (2026-11-24)
- At the end of a move an imaging program could briefly read a position short of the target (for example 7506 for
  7570) while the focuser was already reported stopped, when the focuser answers slowly. It now always reads the
  final position.
- A move starts sooner: one call to the focuser instead of two.
- If the EAF answers slowly (hundreds of milliseconds a call), check that it isn't on the same USB hub as a USB
  serial adapter (FTDI) that is in use: moving it to another port fixed that on a test setup.

## Hub 0.4.1 (2026-11-24)
- A hub started for testing with only some drivers (`--drivers`) now keeps to them when one of its driver
  programs restarts; before, it took every other device it could find too.
- A request the hub refused (for example one not sent from its own page) could leave the connection unusable for
  the next request from the same program; the hub now reads it to the end first.

## zwoeaf 0.1.0 (2026-11-24)
- New driver: the ZWO EAF focuser as an Alpaca Focuser, through ZWO's own EAF SDK (1.8.5). Tried on a standard EAF
  (firmware 3.2.2): ConformU's Focuser test passes. The EAF 5V uses the same SDK but hasn't been tried yet.
- Its page shows the position, temperature (the probe when plugged in, else the EAF's own) and the settings stored
  in the focuser (read-only, set with ZWO's software), with Go to, Step and Halt, locked while an imaging program is
  connected.
- An imaging program asking for a position beyond either end gets that end.
- A motor stall reported by the focuser (E5, where its firmware has it) and a move that doesn't finish in time are
  shown, and the second is stopped.
- Needs Alpaca Hub 0.4.0 or newer.

## Hub 0.4.0 (2026-11-24)
- The device tabs keep the same order, by device type and unit, whatever COM port each device is on and whichever
  is found first. Drag a tab to move it, or press Ctrl+Shift+← / → on it: the hub keeps that order for every
  browser, and an unplugged device's tab comes back in its place. Reset order on the Overview goes back to the usual
  order.
- The hub can run drivers for USB devices that are reached through their maker's own software rather than a serial
  port (for the coming ZWO EAF driver).

## nitecrawler 1.0.3 (2026-11-24)
- The page names the focuser, rotator and aux motor by the numbers your imaging program sees (Focuser #2 …), not
  always #0 and #1.

## optec 1.0.3 (2026-11-24)
- The page's Hub card names each focuser and rotator by the number your imaging program sees (Focuser #1 …), not
  the driver's own 0.

## Hub 0.3.1 (2026-11-24)
- The hub looks for new versions online once a day and shows them on the Overview, with what's new. It sends nothing
  but its own version number; the Overview's Updates setting turns it off (then it sends nothing at all).
- On the hub's PC, Install downloads an update, checks it against the published list and runs its installer (Windows
  asks for administrator rights). After a hub update the hub starts again by itself.
- Drivers can state the oldest hub they work with; the hub and the driver installers refuse a driver for a newer hub.
- First public release of the source (MIT licence).

## optec 1.0.2 (2026-11-24)
- Needs Alpaca Hub 0.3.0 or newer, and says so (its installer refuses an older hub).

## wcover 1.0.4 (2026-11-24)
- Needs Alpaca Hub 0.3.0 or newer, and says so (its installer refuses an older hub).

## wbox 1.0.2 (2026-11-24)
- Needs Alpaca Hub 0.3.0 or newer, and says so (its installer refuses an older hub).

## nitecrawler 1.0.2 (2026-11-24)
- Needs Alpaca Hub 0.3.0 or newer, and says so (its installer refuses an older hub).

## Hub 0.3.0 (2026-11-24)
- Saved history: every device's 1-minute averages, with their lowest and highest readings, go to one file per day.
  One setting on the Overview keeps them for 1 to 365 days, and Open folder shows them on the hub's PC.
- The Overview has a chart of every device on one time axis. It reads the day files back up to 7 days, and can plot
  a CSV file saved earlier.
- Charts keep 10-second steps with each value's lowest and highest reading, drawn as a band around the line when
  one or two values are shown (the Range button switches it). A picker grouped by device chooses the values.
- Install this hub before this release's drivers: their pages need its new charts.

## optec 1.0.1 (2026-11-24)
- Gemini / Hercules: a late "END" left over from setting the reverse direction no longer upsets the next command
  (firmware 1.3.1 and 2.0.1).
- The page has Step (in/out, −/+) and Center for every focuser and rotator, and shows the values stored in the
  device, read-only, under Hub.
- The new charts and saved history. Needs Alpaca Hub 0.3.0 or newer.

## wcover 1.0.3 (2026-11-24)
- The new charts and saved history. Needs Alpaca Hub 0.3.0 or newer.

## wbox 1.0.1 (2026-11-24)
- The box's tab starts with an empty chart and keeps 24 hours, like the other devices; its history files follow
  the Overview's one setting.
- The new charts and saved history. Needs Alpaca Hub 0.3.0 or newer.

## nitecrawler 1.0.1 (2026-11-24)
- The new charts and saved history. Needs Alpaca Hub 0.3.0 or newer.

## wcover 1.0.2 (2026-11-23)
- A cover move that stops short of open or closed (something in the way) now reports Error, with the angle it
  stopped at, instead of Open or Closed.

## Hub 0.2.2 (2026-11-23)
- Just after a driver stops unexpectedly, Alpaca calls get "not connected" instead of an HTTP 502 error.
- A longer listen queue, so many programs connecting at once aren't refused.
