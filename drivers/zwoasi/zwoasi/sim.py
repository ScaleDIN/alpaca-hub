"""Simulated ZWO ASI cameras behind the same methods as the real SDK (asi.Sdk), for --simulate and the tests.

An exposure runs in real time, then the frame is a test pattern with noise (fast to make in pure Python: a few
noisy rows are made once and repeated, a little shifted). The cooler follows its target at a set rate, down to a
set difference below ambient, and the sensor drifts back to ambient with the cooler off.

Test hooks: unplug()/plug(), in_use (another program holds it), fail_next (the next exposure fails), ambient,
rate (°C a minute), pulses (the pulse-guide calls, for the tests).

Models read from the user's real cameras with tools/probe.py (REFACTOR.md "Cameras", step 5): the 2600MM Pro
(2026-11-25), the 2600MC Duo and its guide sensor, which the SDK lists as a separate ASI220MM Mini, and the 2600MC
Pro (2026-11-26). `small` is a made-up camera for quick tests.
"""
import array
import random
import threading
import time

from .asi import (ANTI_DEW_HEATER, AUTO_MAX_EXP, AUTO_MAX_GAIN, AUTO_TARGET_BRIGHTNESS, BANDWIDTHOVERLOAD, CAMERA_CLOSED, CAMERA_REMOVED, COOLER_ON, COOLER_POWER_PERC,
                  EXP_FAILED, EXP_IDLE, EXP_SUCCESS, EXP_WORKING, EXPOSURE, EXPOSURE_IN_PROGRESS, FAN_ADJUST, FAN_ON,
                  FLIP, GAIN, GAMMA, GENERAL_ERROR, HARDWARE_BIN, HIGH_SPEED_MODE, INVALID_CONTROL_TYPE, INVALID_ID,
                  INVALID_SIZE, MONO_BIN, NEVER_SET, OFFSET, OUTOF_BOUNDARY, PWRLED_BRIGNT, TARGET_TEMP,
                  TEMPERATURE, USBHUB_RESET, WB_B, WB_R, AsiError)

PID_2600 = 0x260A         # the user's 2600MC Pro (Windows, 2026-11-26)
PID_2600MM = 0x260E       # the user's 2600MM Pro (Windows, 2026-11-25)
PID_2600MC_DUO = 0x2602   # the user's 2600MC Duo (Windows, 2026-11-26)
PID_GUIDE = 0x2209        # the Duo's guide sensor, its own USB device "ZWO ASI220MM Mini Camera" (2026-11-26)


def _cap(name, lo, hi, default, writable=True):
    return {"name": name, "min": lo, "max": hi, "default": default, "writable": writable, "auto": False}


def _controls(color, cooler):
    c = {GAIN: _cap("Gain", 0, 700, 100), EXPOSURE: _cap("Exposure", 32, 2000000000, 10000),
         OFFSET: _cap("Offset", 0, 240, 50), BANDWIDTHOVERLOAD: _cap("BandWidth", 40, 100, 50),
         TEMPERATURE: _cap("Temperature", -500, 1000, 20, writable=False), FLIP: _cap("Flip", 0, 3, 0),
         HIGH_SPEED_MODE: _cap("HighSpeedMode", 0, 1, 0), HARDWARE_BIN: _cap("HardwareBin", 0, 1, 0),
         GAMMA: _cap("Gamma", 1, 100, 50)}
    if color:
        c.update({WB_R: _cap("WB_R", 1, 99, 52), WB_B: _cap("WB_B", 1, 99, 95), MONO_BIN: _cap("Mono bin", 0, 1, 0)})
    if cooler:
        c.update({TARGET_TEMP: _cap("TargetTemp", -40, 30, 0), COOLER_ON: _cap("CoolerOn", 0, 1, 0),
                  COOLER_POWER_PERC: _cap("CoolerPowerPerc", 0, 100, 0, writable=False),
                  ANTI_DEW_HEATER: _cap("AntiDewHeater", 0, 1, 0)})
    return c


class SimCamera:
    def __init__(self, name="ZWO ASI2600MC Pro", serial="ASI2600SIM000001", width=6248, height=4176, pixel_um=3.76,
                 color=True, bayer="RGGB", cooler=True, st4=False, bins=(1, 2, 3, 4), e_per_adu=0.78,
                 bit_depth=16, sdk_id=0, pid=PID_2600, ambient=20.0, rate=6.0, max_delta=35.0, fan=False,
                 slew=None):
        self.info = {"name": name, "id": sdk_id, "width": width, "height": height, "color": color,
                     "bayer": bayer if color else "RGGB", "bins": list(bins), "pixel_um": pixel_um,
                     "shutter": False, "st4": st4, "cooler": cooler, "usb3_host": True, "usb3": True,
                     "e_per_adu": e_per_adu, "bit_depth": bit_depth}
        self.serial_no, self.sdk_id, self.pid = serial, sdk_id, pid
        self.caps = _controls(color, cooler)
        if fan:
            self.caps[FAN_ON] = _cap("FanOn", 0, 1, 1)
        self.values = {k: v["default"] for k, v in self.caps.items()}
        self.ambient, self.rate, self.max_delta = ambient, rate, max_delta
        self.slew = slew             # cooler power % a second (None: the power follows at once)
        self.custom_id = None        # ZWO's custom ID (ASIGetID), e.g. "Rig2MM"
        self._pw = 0.0
        self.present = True
        self.in_use = False
        self.is_open = False
        self.inits = 0               # ASIInitCamera calls (finding a camera must not make any)
        self.fail_next = False
        self.pulses = []             # (direction, "on"/"off", time) for the tests
        self.exposures = []          # (width, height, bin, x, y, µs, dark) started, for the tests
        self._lock = threading.Lock()
        self._temp = ambient
        self._temp_t = time.monotonic()
        self._temp_zero = False
        self._roi = (width, height, 1, 0, 0)
        self._exp = None             # (t0, seconds, failed)
        self._stopped = False

    # ---------------------------------------------------------------- test hooks
    def unplug(self):
        with self._lock:
            self.present = self.is_open = False
            self._exp = None

    def plug(self):
        with self._lock:
            self._settle_temp()
            # the real 2600MC Duo came back from an unplug with its cooler off, 12 V connected or not (2026-11-26)
            if COOLER_ON in self.values:
                self.values[COOLER_ON] = 0
            self._pw = 0.0
            self.present = True

    # ---------------------------------------------------------------- cooler
    def _settle_temp(self):
        now = time.monotonic()
        dt, self._temp_t = now - self._temp_t, now
        step = self.rate / 60.0 * dt
        if self.slew is not None:
            self._settle_slewed(dt, step)
            return
        if self.values.get(COOLER_ON):
            goal = max(float(self.values.get(TARGET_TEMP, 0)), self.ambient - self.max_delta)
        else:
            goal = self.ambient
        if self._temp > goal:
            self._temp = max(goal, self._temp - step)
        else:
            self._temp = min(goal, self._temp + step)

    def _settle_slewed(self, dt, step):
        """Like the real 2600MM Pro (2026-11-25): a feedback regulator whose power eases toward what it wants by at
        most `slew` % a second, and a sensor heading for the temperature that power holds. A target raised faster
        than the power can ease off leaves the sensor behind it, with the power at 0 well below ambient."""
        if self.values.get(COOLER_ON):
            target = float(self.values.get(TARGET_TEMP, 0))
            hold = (self.ambient - target) / self.max_delta * 100
            want = max(0.0, min(100.0, hold + 10.0 * (self._temp - target)))
        else:
            want = 0.0
        d = max(-self.slew * dt, min(self.slew * dt, want - self._pw))
        self._pw = want if not self.values.get(COOLER_ON) else self._pw + d
        goal = self.ambient - self._pw / 100 * self.max_delta
        if self._temp > goal:
            self._temp = max(goal, self._temp - step)
        else:
            self._temp = min(goal, self._temp + step)

    def _power(self):
        if not self.values.get(COOLER_ON):
            return 0
        if self.slew is not None:
            return max(0, min(100, round(self._pw)))
        return max(0, min(100, round((self.ambient - self._temp) / self.max_delta * 100)))

    # ---------------------------------------------------------------- SDK
    def check(self, need_open=True):
        if not self.present:
            raise AsiError(CAMERA_REMOVED)
        if need_open and not self.is_open:
            raise AsiError(CAMERA_CLOSED)

    def open(self, init=True):
        if not self.present:
            raise AsiError(CAMERA_REMOVED)
        if self.in_use:
            raise AsiError(GENERAL_ERROR)
        self.is_open = True
        self._temp_zero = True       # the real 2600MM Pro's first TEMPERATURE read after opening is 0
        if init:
            self.inits += 1

    def close(self):
        self.is_open = False

    def get(self, control):
        self.check()
        if control not in self.caps:
            raise AsiError(INVALID_CONTROL_TYPE)
        with self._lock:
            self._settle_temp()
            if control == TEMPERATURE:
                if self._temp_zero:
                    self._temp_zero = False
                    return 0
                return round(self._temp * 10)
            if control == COOLER_POWER_PERC:
                return self._power()
            return int(self.values[control])

    def set(self, control, value):
        if control in NEVER_SET:
            raise ValueError(f"control {control} is never set by this driver (asi.NEVER_SET)")
        self.check()
        cap = self.caps.get(control)
        if cap is None or not cap["writable"]:
            raise AsiError(INVALID_CONTROL_TYPE)
        with self._lock:
            self._settle_temp()
            self.values[control] = max(cap["min"], min(cap["max"], int(value)))

    def set_roi(self, width, height, binning, x, y):
        self.check()
        i = self.info
        # as the real 2600MM Pro does (SDK 1.41, 2026-11-25): width * bin a multiple of 8, height a multiple of 2;
        # the start is silently rounded down to x * bin a multiple of 16 and y * bin a multiple of 2 (sensor pixels)
        if binning not in i["bins"] or (width * binning) % 8 or height % 2 or width <= 0 or height <= 0 \
                or width > i["width"] // binning or height > i["height"] // binning:
            raise AsiError(INVALID_SIZE)
        if x < 0 or y < 0 or x + width > i["width"] // binning or y + height > i["height"] // binning:
            raise AsiError(OUTOF_BOUNDARY)
        x = x * binning // 16 * 16 // binning
        y = y * binning // 2 * 2 // binning
        self._roi = (width, height, binning, x, y)

    def start_exposure(self, dark):
        self.check()
        with self._lock:
            if self._exp is not None and self._status() == EXP_WORKING:
                raise AsiError(EXPOSURE_IN_PROGRESS)
            secs = self.values[EXPOSURE] / 1e6
            self._exp = (time.monotonic(), secs, self.fail_next)
            self.fail_next = False
            self.exposures.append(self._roi + (self.values[EXPOSURE], dark))

    def _status(self):
        if self._exp is None:
            return EXP_IDLE
        t0, secs, failed = self._exp
        if time.monotonic() - t0 < secs:
            return EXP_WORKING
        return EXP_FAILED if failed else EXP_SUCCESS

    def stop_exposure(self):
        self.check()
        with self._lock:
            self._exp = None

    def exposure_status(self):
        self.check()
        with self._lock:
            return self._status()

    def download(self, buf):
        self.check()
        with self._lock:
            if self._status() != EXP_SUCCESS:
                raise AsiError(GENERAL_ERROR)
            w, h, b, x, y = self._roi
            if len(buf) != w * h * 2:
                raise AsiError(GENERAL_ERROR)
            secs = self._exp[1]
            self._exp = None
        pattern(buf, w, h, x, y, b, self.values[GAIN], self.values[OFFSET], secs, self.info["width"] // b)

    def pulse_on(self, direction):
        self.check()
        if not self.info["st4"]:
            raise AsiError(GENERAL_ERROR)
        self.pulses.append((direction, "on", time.monotonic()))

    def pulse_off(self, direction):
        self.check()
        self.pulses.append((direction, "off", time.monotonic()))


_NOISE = {}


def pattern(buf, w, h, x0, y0, binning, gain, offset, secs, sensor_w=None):
    """A test frame into buf: a gentle gradient, an offset pedestal, a signal growing with exposure and gain, noise,
    and stars on a grid, all fixed to the sensor's pixels (the same pixel reads the same in a full frame and in a
    cut-out). 64 noisy rows are made per frame and copied as bytes: a full 26 MP frame takes a fraction of a second."""
    sw = max(sensor_w or 0, x0 + w)
    noise = _NOISE.get(sw)
    if noise is None:
        rnd = random.Random(sw)
        noise = _NOISE[sw] = [[rnd.randint(0, 600) for _ in range(sw)] for _ in range(64)]
    level = min(30000, int(offset * 16 + 200 + secs * (gain + 10) * 20))
    base = [level + ((x0 + k) * binning) // 8 for k in range(w)]
    rows = [array.array("H", (min(65535, a + b) for a, b in zip(base, n[x0:x0 + w]))).tobytes() for n in noise]
    out = memoryview(buf).cast("B")
    rb = w * 2
    step = max(1, 200 // binning)
    for r in range(h):
        line = rows[((y0 + r) * 37) % 64]
        if (y0 + r) * binning % 200 == 100:
            a = array.array("H", line)
            for c in range((-x0 - 100 // binning) % step, w, step):
                a[c] = 60000
            line = a.tobytes()
        out[r * rb:(r + 1) * rb] = line


class SimSdk:
    """asi.Sdk's methods over simulated cameras."""

    def __init__(self, units):
        self.units = list(units)

    def _u(self, id_):
        for u in self.units:
            if u.sdk_id == id_ and u.present:
                return u
        raise AsiError(INVALID_ID)

    def sdk_version(self):
        return "sim"

    def cameras(self):
        return [dict(u.info) for u in self.units if u.present]

    def open(self, id_, init=True):
        self._u(id_).open(init)

    def close(self, id_):
        self._u(id_).close()

    def serial(self, id_):
        u = self._u(id_)
        u.check()
        return u.serial_no

    def custom_id(self, id_):
        u = self._u(id_)
        u.check()
        return u.custom_id

    def controls(self, id_):
        u = self._u(id_)
        u.check()
        return {k: dict(v) for k, v in u.caps.items()}

    def get(self, id_, control):
        return self._u(id_).get(control)

    def set(self, id_, control, value):
        self._u(id_).set(control, value)

    def set_roi(self, id_, width, height, binning, x, y):
        self._u(id_).set_roi(width, height, binning, x, y)

    def roi(self, id_):
        u = self._u(id_)
        u.check()
        w, h, b, x, y = u._roi
        return w, h, b, 2, x, y

    def start_exposure(self, id_, dark=False):
        self._u(id_).start_exposure(dark)

    def stop_exposure(self, id_):
        self._u(id_).stop_exposure()

    def exposure_status(self, id_):
        return self._u(id_).exposure_status()

    def download(self, id_, buf):
        self._u(id_).download(buf)

    def pulse_on(self, id_, direction):
        self._u(id_).pulse_on(direction)

    def pulse_off(self, id_, direction):
        self._u(id_).pulse_off(direction)


def mc(index):
    """The 2600MC Pro as the user's real one reported (tools/probe.py, 2026-11-26): PID 260A, RGGB, 18 controls: the
    2600MM's plus WB_R/B and MONO_BIN; no fan."""
    c = SimCamera(serial=f"ASI2600MC0000{index + 1:03X}", sdk_id=index, e_per_adu=0.0768, slew=0.25)
    c.info["usb3_host"] = False
    c.caps.pop(GAMMA, None)
    c.caps[GAIN] = _cap("Gain", -25, 700, 200)
    c.caps[OFFSET] = _cap("Offset", 0, 240, 1)
    c.caps.update({AUTO_MAX_GAIN: _cap("AutoExpMaxGain", -25, 700, 337),
                   AUTO_MAX_EXP: _cap("AutoExpMaxExpMS", 1, 60000, 100),
                   AUTO_TARGET_BRIGHTNESS: _cap("AutoExpTargetBrightness", 50, 160, 100)})
    c.values = {k: v["default"] for k, v in c.caps.items()}
    return c


def mm(index):
    """The 2600MM Pro as the user's real one reported (tools/probe.py, 2026-11-25): PID 260E, gain -25..700."""
    c = SimCamera(name="ZWO ASI2600MM Pro", serial=f"ASI2600MM0000{index + 1:03X}", color=False, sdk_id=index,
                  pid=PID_2600MM, slew=0.25)
    c.caps.pop(GAMMA, None)
    c.caps[GAIN] = _cap("Gain", -25, 700, 200)
    c.caps[OFFSET] = _cap("Offset", 0, 240, 1)
    c.caps.update({AUTO_MAX_GAIN: _cap("AutoExpMaxGain", -25, 700, 337),
                   AUTO_MAX_EXP: _cap("AutoExpMaxExpMS", 1, 60000, 100),
                   AUTO_TARGET_BRIGHTNESS: _cap("AutoExpTargetBrightness", 50, 160, 100)})
    c.values = {k: v["default"] for k, v in c.caps.items()}
    return c


def duo(index):
    """The 2600MC Duo's main sensor as the user's real one reported (tools/probe.py, 2026-11-26): PID 2602, RGGB,
    gain -25..700, offset 0..240, no FAN_ON but FAN_ADJUST, PWRLED_BRIGNT and USBHUB_RESET (never sent: the guide
    sensor sits behind that hub). Its guide sensor is a separate SDK camera: `guide`."""
    c = SimCamera(name="ZWO ASI2600MC Duo", serial=f"ASI2600DUO00{index + 1:03X}", sdk_id=index,
                  pid=PID_2600MC_DUO, e_per_adu=0.0768, slew=0.25)
    c.info["usb3_host"] = False
    c.caps.pop(GAMMA, None)
    c.caps[GAIN] = _cap("Gain", -25, 700, 200)
    c.caps[OFFSET] = _cap("Offset", 0, 240, 1)
    c.caps[BANDWIDTHOVERLOAD] = _cap("BandWidth", 40, 100, 50)
    c.caps.update({AUTO_MAX_GAIN: _cap("AutoExpMaxGain", -25, 700, 337),
                   AUTO_MAX_EXP: _cap("AutoExpMaxExpMS", 1, 60000, 100),
                   AUTO_TARGET_BRIGHTNESS: _cap("AutoExpTargetBrightness", 50, 160, 100),
                   FAN_ADJUST: _cap("FanAdjust", 0, 255, 255), PWRLED_BRIGNT: _cap("PWRLEDBright", 0, 255, 255),
                   USBHUB_RESET: _cap("USBHubReset", 0, 1, 255)})
    c.values = {k: v["default"] for k, v in c.caps.items()}
    c.values[USBHUB_RESET] = 1
    return c


def guide(index):
    """A guide camera: the 2600MC Duo's guide sensor as the user's real one reported (tools/probe.py, 2026-11-26),
    which the SDK lists as a camera of its own, "ZWO ASI220MM Mini" with its own serial: 1920 x 1080, 4.0 µm, 12 bit
    (scaled to 16), bins 1-2, ST-4, no cooler, exposure at most 10 s, offset 0..1500."""
    c = SimCamera(name="ZWO ASI220MM Mini", serial=f"ASI220MMMINI{index + 1:03X}", width=1920, height=1080,
                  pixel_um=4.0, color=False, cooler=False, st4=True, bins=(1, 2), e_per_adu=0.6925, bit_depth=12,
                  sdk_id=index, pid=PID_GUIDE)
    c.info.update({"usb3_host": False, "usb3": False})
    for k in (GAMMA, HIGH_SPEED_MODE, HARDWARE_BIN):
        c.caps.pop(k, None)
    c.caps.update({GAIN: _cap("Gain", 0, 600, 100), EXPOSURE: _cap("Exposure", 32, 10000000, 10000),
                   OFFSET: _cap("Offset", 0, 1500, 100),
                   AUTO_MAX_GAIN: _cap("AutoExpMaxGain", 0, 600, 300),
                   AUTO_MAX_EXP: _cap("AutoExpMaxExpMS", 1, 10000, 100),
                   AUTO_TARGET_BRIGHTNESS: _cap("AutoExpTargetBrightness", 50, 160, 100)})
    c.values = {k: v["default"] for k, v in c.caps.items()}
    return c


def small(index):
    """A small, fast camera for the tests (cooled, colour, ST-4)."""
    return SimCamera(name="ZWO ASI test", serial=f"ASITEST000000{index + 1:03X}", width=64, height=48, pixel_um=4.0,
                     st4=True, bins=(1, 2), sdk_id=index)
