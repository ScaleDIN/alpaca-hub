"""ZWO ASI cameras as Alpaca Cameras (ICameraV4), with a status page (tab) per camera.

Transport "usb": the hub calls find() while a ZWO device (USB vendor 03C3) is plugged in; this driver lists the
cameras ZWO's camera SDK sees (the EAF and EFW are on their own SDKs, so they never show up here) and the hub starts
an AsiInstance for each new one. Two cameras (main and guide) are two devices of one process.

Who controls what (REFACTOR.md "Cameras"): the client owns exposures, gain, offset, binning, the frame area, the
readout mode and the cooler. The page shows all of it; with no client connected it can also run the cooler, and
Warm up / Cooler off stay on the page even while one is (someone at the rig packing up). The anti-dew heater, the
fan, USB bandwidth and the warm-up rate are this driver's settings per camera, kept by serial, applied when the
camera is opened, and also reachable through Action.

Frames are always RAW16. The SDK wants the frame's width a multiple of 8 and its height of 2; a client's area that
isn't is taken as the smallest SDK area around it and cut to size, so the client gets exactly what it asked for. Only
where no SDK area can hold it (the full width at a bin where width / bin isn't a multiple of 8: 3124 at bin 2 on a
6248-wide sensor), the few columns or the row the SDK can't deliver are sent as 0 and the page says so.

Stopping (the hub stopping, the driver turned off or updated): any exposure is stopped, every guide pulse switched
off, a cooled sensor warmed up at the warm-up rate before the cooler is switched off, then the camera is closed.
A client setting Connected false changes none of that (clients do their own warm-up).
"""
import array
import json
import logging
import math
import os
import threading
import time

from hub.api import Driver, Instance, unit_of
from hub.devserver import (DRIVER_ERROR, INVALID_OPERATION, INVALID_VALUE, NOT_CONNECTED, NOT_IMPLEMENTED,
                           VALUE_NOT_SET, AlpacaDevice, AlpacaError, App, BadRequest, DeviceServer, Frame, History)

from . import VERSION
from . import sim as _sim
from .asi import (ANTI_DEW_HEATER, BANDWIDTHOVERLOAD, CAMERA_CLOSED, CAMERA_REMOVED, COOLER_ON, COOLER_POWER_PERC,
                  EXP_FAILED, EXP_IDLE, EXP_SUCCESS, EXPOSURE, FAN_ON, GAIN, GENERAL_ERROR, HIGH_SPEED_MODE,
                  INVALID_ID, OFFSET, TARGET_TEMP, TEMPERATURE, VID, AsiError, Sdk)

log = logging.getLogger("zwoasi")
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")

POLL_S = 1.0                # temperatures and cooler
OFFSET_DEFAULT = 50         # the offset set when the camera is opened (ZWO's SDK starts at 1), changeable per camera
TEMP_SETTLE_S = 2.0        # a 0.0 °C read this soon after opening is the SDK's placeholder, not a reading
UP_S = 5.0
RELOCATE_S = 2.0
FAILS_TO_REOPEN = 3
EXP_LATE_S = 30.0           # an exposure not done this long after its end (plus 10 % of it) is called failed
WARMUP_RATE = 5.0           # °C a minute, the default
WARMUP_STEP_S = 10.0        # the target is raised this often
WARMUP_LIMIT_S = 840.0      # a warm-up gives up after this (the hub waits up to stop_s for a stop)
WARM_POWER = 3              # cooler power (%) at or below which the sensor may be warm (at ambient)...
WARMUP_FLAT_STEPS = 6       # ...once it has also warmed less than WARMUP_FLAT_C over this many steps (a minute)
WARMUP_FLAT_C = 0.5
WARMUP_LEAD = 1.0           # the warm-up's target stays at most this far above the sensor
PULSE_MAX_MS = 10000

# Alpaca CameraState
IDLE, WAITING, EXPOSING, READING, DOWNLOAD, ERROR = range(6)
STATE_NAMES = {IDLE: "idle", WAITING: "waiting", EXPOSING: "exposing", READING: "reading out", DOWNLOAD: "downloading",
               ERROR: "error"}
BAYER_OFFSETS = {"RGGB": (0, 0), "BGGR": (1, 1), "GRBG": (1, 0), "GBRG": (0, 1)}
DIRECTIONS = {0: "north", 1: "south", 2: "east", 3: "west"}


class ZwoAsiDriver(Driver):
    key = "zwoasi"
    title = "ZWO ASI camera"
    transport = "usb"
    usb_vendors = frozenset({VID})
    simulators = {
        "asi2600mc": lambda i: (_sim.mc(i), (VID, _sim.PID_2600), "", "Simulated ZWO ASI2600MC Pro"),
        "asi2600mm": lambda i: (_sim.mm(i), (VID, _sim.PID_2600MM),"", "Simulated ZWO ASI2600MM Pro"),
        "asi2600mcduo": lambda i: (_sim.duo(i), (VID, _sim.PID_2600MC_DUO), "", "Simulated ZWO ASI2600MC Duo"),
        "asiguide": lambda i: (_sim.guide(i), (VID, _sim.PID_GUIDE), "", "Simulated ZWO ASI220MM Mini (guide)"),
        "asitest": lambda i: (_sim.small(i), (VID, _sim.PID_GUIDE), "", "Simulated small ZWO camera"),
    }

    def __init__(self):
        self._real = None
        self._simsdk = None
        self.sdk = None
        self._lock = threading.RLock()
        self.held = {}              # unit -> AsiInstance (its camera is open)
        self._refused = set()
        self._load_error = None

    def _sdk_for(self, sims):
        if sims is not None:
            if self._simsdk is None:
                self._simsdk = _sim.SimSdk(sims)
            else:
                for s in sims:
                    if s not in self._simsdk.units:
                        self._simsdk.units.append(s)
            return self._simsdk
        if self._real is None:
            try:
                self._real = Sdk()
            except OSError as e:
                if self._load_error is None:
                    log.error("ZWO's camera SDK did not load: %s", e)
                self._load_error = str(e)
                return None
        return self._real

    def _identify(self, sdk, info):
        """Open (without ASIInitCamera, which would disturb a camera another program is using), read the serial and
        close one camera nobody here holds -> identity, or None."""
        id_ = info["id"]
        try:
            sdk.open(id_, init=False)
        except AsiError as e:
            if id_ not in self._refused:
                log.info("camera with SDK ID %d (%s) not opened (%s): in use by another program?", id_, info["name"], e)
                self._refused.add(id_)
            return None
        try:
            self._refused.discard(id_)
            serial = sdk.serial(id_)
            ident = {"serial": serial or f"{info['name'].replace(' ', '')}-ID{id_}", "name": info["name"], "id": id_,
                     "has_serial": bool(serial)}
            alias = sdk.custom_id(id_)
            if alias:
                ident["alias"] = alias        # ZWO's custom ID ("Device ID" in ZWO's driver); the hub shows it
            return ident
        except AsiError as e:
            log.info("camera with SDK ID %d: reading it failed (%s)", id_, e)
            return None
        finally:
            try:
                sdk.close(id_)
            except AsiError:
                pass

    def find(self, ctx, sims):
        sdk = self._sdk_for(sims)
        if sdk is None:
            return []
        with self._lock:
            self.sdk = sdk
            held = {i.id: i for i in self.held.values() if i.id is not None}
            out = []
            for info in sdk.cameras():
                inst = held.get(info["id"])
                if inst is not None:
                    out.append(dict(inst.ident))
                    continue
                ident = self._identify(sdk, info)
                if ident is not None:
                    out.append(ident)
            return out

    def locate(self, unit):
        """The SDK ID of unit if it is plugged in and nobody here holds that ID (a replugged camera), else None."""
        with self._lock:
            sdk = self.sdk
            if sdk is None:
                return None
            taken = {i.id for i in self.held.values() if i.id is not None}
            for info in sdk.cameras():
                if info["id"] in taken:
                    continue
                ident = self._identify(sdk, info)
                if ident is not None and ident["serial"] == unit:
                    return info["id"]
        return None

    def start(self, ctx, port, ident):
        if self.sdk is None and not ctx.simulated:
            self.sdk = self._sdk_for(None)
        return AsiInstance(self, ctx, port, ident)


def sdk_area(sx, sy, nx, ny, sensor_w, sensor_h, binning=1):
    """The SDK frame for a client's area (all in binned pixels): (x, y, w, h) inside the sensor, holding the area
    where it can. Where it can't (w or h would pass the sensor's edge) the area's last columns or row are outside it
    and are sent as 0.

    The rules, measured on a real 2600MM Pro with SDK 1.41 (2026-11-25), are in sensor pixels: the width times the bin
    a multiple of 8 (else "invalid frame size"; bin 2 full width 3124 is fine, as ZWO's own ASCOM driver also gives),
    the binned height a multiple of 2, and the start x times the bin a multiple of 16 and the start y times the bin a
    multiple of 2. A start off those is silently rounded down, so the frame is placed on them here."""
    b = max(1, binning)
    ws, xs, ys = 8 // math.gcd(8, b), 16 // math.gcd(16, b), 2 // math.gcd(2, b)
    x, y = sx // xs * xs, sy // ys * ys
    w = min(-(-(sx + nx - x) // ws) * ws, sensor_w // ws * ws)
    h = min(-(-(sy + ny - y) // 2) * 2, sensor_h // 2 * 2)
    if x + w > sensor_w:              # narrower first (keeps the start), else moved back
        w2 = (sensor_w - x) // ws * ws
        if w2 > 0:
            w = w2
        else:
            x = max(0, (sensor_w - w) // xs * xs)
    if y + h > sensor_h:
        h2 = (sensor_h - y) // 2 * 2
        if h2 > 0:
            h = h2
        else:
            y = max(0, (sensor_h - h) // ys * ys)
    return x, y, w, h


def cut(buf, x, y, w, h, sx, sy, nx, ny):
    """The client's area out of an SDK frame (buf: w * h UInt16 row by row, starting at x, y) as array("H") of
    nx * ny values row by row; what the SDK frame doesn't hold is 0."""
    src = memoryview(buf).cast("H")
    if (x, y, w, h) == (sx, sy, nx, ny):
        return src
    out = array.array("H", bytes(nx * ny * 2))
    ox, oy = sx - x, sy - y
    have = max(0, min(nx, w - ox))
    for r in range(ny):
        sr = oy + r
        if sr >= h:
            break
        out[r * nx:r * nx + have] = array.array("H", src[sr * w + ox:sr * w + ox + have])
    return out


class AsiInstance(Instance):
    def __init__(self, driver, ctx, port, ident):
        self.unit = unit_of(ident, port)
        n = ctx.unit_number()
        slug = driver.key if n == 0 else f"{driver.key}-{n + 1}"
        model = ident.get("name") or "ZWO ASI camera"
        super().__init__(driver, port, ident, slug, model + ("" if n == 0 else f" #{n + 1}"))
        self.sdk = driver.sdk
        self.id = None
        self._lock = threading.RLock()
        self.info = {}
        self.caps = {}
        self.lost = None
        self.last_error = None
        self._ok_at = 0.0
        self._lost_at = 0.0
        self._fails = 0
        # sensor and cooler, read every POLL_S
        self.temperature = None
        self.target = None
        self.cooler_on = None
        self.cooler_power = None
        self.heater = None          # the anti-dew heater as the camera reports it (None: no heater, or not read yet)
        self.warmup = None         # {"t0", "from"} while warming up
        self.warmup_note = None     # how the last warm-up ended
        self._recool_to = None      # the target the cooler held when the camera was lost (for the "recool" setting)
        # the client's frame settings (binned pixels)
        self.bin = 1
        self.start_x = self.start_y = 0
        self.num_x = self.num_y = 0
        self.gain = self.offset = None
        self.readout = 0
        # exposures
        self.state = IDLE
        self.exp = None             # {"t0", "secs", "light", "area", "token"} while exposing or reading out
        self.frame = None           # Frame, the last one, kept until the next exposure starts
        self.frame_info = None      # for the page: size, bin, stats, how long the download took, edge note
        self.last_start = None      # ISO 8601 UTC
        self.last_duration = None
        self.exp_error = None
        self._token = 0
        # guiding
        self.pulses = {}            # direction -> end time (monotonic)
        self._pulse_lock = threading.Lock()
        self.settings_path = ctx.settings_path(self.unit)
        self.settings = self._load()
        self.stop_s = WARMUP_LIMIT_S + 30
        self._take(ident.get("id"))
        name = model + ("" if n == 0 else f" #{n + 1}")
        self.cam = AsiCamera(self, ctx.uid(self.unit, "camera"), name)
        devices = [self.cam]
        self.app = AsiApp(self)
        self.srv = DeviceServer(devices, self.app, VERSION, public_urls=ctx.public_urls,
                                simulated=ctx.simulated, is_local=ctx.is_local)
        self.srv.start()
        self.local_port = self.srv.port
        self._stop = threading.Event()
        threading.Thread(target=self._run, name=f"{slug}-poll", daemon=True).start()
        threading.Thread(target=self._sample, name=f"{slug}-history", daemon=True).start()
        log.info("%s: %s, serial %s, SDK ID %s, %sx%s", slug, model, self.unit, self.id, self.info.get("width"),
                 self.info.get("height"))

    # ---------------------------------------------------------------- this driver's settings
    def _load(self):
        try:
            with open(self.settings_path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        out = {"anti_dew": None, "fan": None, "bandwidth": None, "warmup_rate": WARMUP_RATE, "offset": OFFSET_DEFAULT,
               "recool": False}
        if isinstance(d.get("recool"), bool):
            out["recool"] = d["recool"]
        if isinstance(d.get("offset"), int) and not isinstance(d.get("offset"), bool):
            out["offset"] = d["offset"]
        if isinstance(d.get("anti_dew"), bool):
            out["anti_dew"] = d["anti_dew"]
        if isinstance(d.get("fan"), bool):
            out["fan"] = d["fan"]
        if isinstance(d.get("bandwidth"), int) and not isinstance(d.get("bandwidth"), bool):
            out["bandwidth"] = d["bandwidth"]
        if isinstance(d.get("warmup_rate"), (int, float)) and not isinstance(d.get("warmup_rate"), bool) \
                and 0.5 <= d["warmup_rate"] <= 20:
            out["warmup_rate"] = float(d["warmup_rate"])
        return out

    def save_setting(self, key, value):
        """From the page or Action: anti_dew / fan (bool), bandwidth (the control's range), warmup_rate (0.5-20 °C a
        minute), recool (bool: the cooler back on after a replug). Applied to the camera at once where it is a
        control, and kept for the next time it is opened."""
        if key == "recool":
            if COOLER_ON not in self.caps:
                raise ValueError("this camera has no cooler")
            value = bool(value)
        elif key in ("anti_dew", "fan"):
            control = ANTI_DEW_HEATER if key == "anti_dew" else FAN_ON
            if control not in self.caps:
                raise ValueError(f"this camera has no {'anti-dew heater' if key == 'anti_dew' else 'fan'} control")
            value = bool(value)
            self._set(control, 1 if value else 0)
        elif key == "bandwidth":
            cap = self.caps.get(BANDWIDTHOVERLOAD)
            if cap is None:
                raise ValueError("this camera has no USB bandwidth control")
            value = int(value)
            if not cap["min"] <= value <= cap["max"]:
                raise ValueError(f"USB bandwidth must be {cap['min']} to {cap['max']}")
            self._set(BANDWIDTHOVERLOAD, value)
        elif key == "warmup_rate":
            value = float(value)
            if not 0.5 <= value <= 20:
                raise ValueError("the warm-up rate must be 0.5 to 20 °C a minute")
        elif key == "offset":
            cap = self.caps.get(OFFSET)
            if cap is None:
                raise ValueError("this camera has no offset control")
            value = int(value)
            if not cap["min"] <= value <= cap["max"]:
                raise ValueError(f"the offset must be {cap['min']} to {cap['max']}")
            if not self.cam_connected():      # while a client is connected the offset is its: kept for next time
                self._set(OFFSET, value)
                self.offset = value
        else:
            raise ValueError(f"unknown setting {key!r}")
        self.settings[key] = value
        tmp = self.settings_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, indent=1)
        os.replace(tmp, self.settings_path)
        log.info("%s: %s = %s", self.slug, key, value)

    def _apply_settings(self):
        """The saved settings onto a camera just opened (only the controls it has)."""
        s = self.settings
        offset = s["offset"]
        cap = self.caps.get(OFFSET)
        if cap is not None:
            offset = max(cap["min"], min(cap["max"], offset))
        for key, control, value in (("anti_dew", ANTI_DEW_HEATER, s["anti_dew"]), ("fan", FAN_ON, s["fan"]),
                                    ("bandwidth", BANDWIDTHOVERLOAD, s["bandwidth"]), ("offset", OFFSET, offset)):
            if value is None or control not in self.caps:
                continue
            try:
                self.sdk.set(self.id, control, int(value))
                if key == "offset":
                    self.offset = int(value)     # the starting offset (ZWO's own default is 1); a client may change it
            except AsiError as e:
                log.warning("%s: %s not applied: %s", self.slug, key, e)

    def set_heater(self, on, by):
        """The anti-dew heater on or off (the page, the Switch, the camera's Action): sent now, kept for next time."""
        if ANTI_DEW_HEATER not in self.caps:
            raise AlpacaError(NOT_IMPLEMENTED, "This camera has no anti-dew heater")
        try:
            self.save_setting("anti_dew", bool(on))
        except ValueError as e:
            raise AlpacaError(INVALID_VALUE, str(e))
        self.heater = bool(on)
        log.info("%s: anti-dew heater %s (%s)", self.slug, "on" if on else "off", by)

    def cam_connected(self):
        cam = getattr(self, "cam", None)
        return bool(cam and cam.connected)

    # ---------------------------------------------------------------- holding the camera
    def _take(self, id_):
        if id_ is None or self.sdk is None:
            self.lost = self.lost or "not found yet"
            return False
        try:
            info = next((c for c in self.sdk.cameras() if c["id"] == id_), None)
            if info is None:
                raise AsiError(CAMERA_REMOVED, "ASIGetCameraProperty")
            self.sdk.open(id_)
            caps = self.sdk.controls(id_)
        except AsiError as e:
            self.lost = f"cannot open it ({e}): in use by another program?"
            log.warning("%s: %s", self.slug, self.lost)
            try:
                self.sdk.close(id_)
            except AsiError:
                pass
            return False
        with self._lock:
            first = not self.info
            self.info, self.caps, self.id = info, caps, id_
            if first or self.num_x == 0:
                self.bin = 1
                self.start_x = self.start_y = 0
                self.num_x, self.num_y = info["width"], info["height"]
            self.lost = None
            self._ok_at = time.monotonic()
            self._opened_at = self._ok_at
        try:
            self.gain = self.sdk.get(id_, GAIN) if GAIN in caps else None
            self.offset = self.sdk.get(id_, OFFSET) if OFFSET in caps else None
            if HIGH_SPEED_MODE in caps:
                self.readout = 1 if self.sdk.get(id_, HIGH_SPEED_MODE) else 0
        except AsiError as e:
            log.warning("%s: reading gain and offset failed: %s", self.slug, e)
        self._apply_settings()
        self._recool()
        with self.driver._lock:
            self.driver.held[self.unit] = self
        return True

    def _recool(self):
        """Back after an unplug that found the cooler on (and not warming up): the camera comes back with its cooler
        off (the real 2600MC Duo, 2026-11-26, 12 V or not). With the "recool" setting on (off by default: the user's
        choice per camera) the cooler goes back on to the target it held; otherwise it stays off and is reported so,
        for the client to decide."""
        target, self._recool_to = self._recool_to, None
        if target is None or COOLER_ON not in self.caps:
            return
        if not self.settings.get("recool"):
            log.info("%s: back with the cooler off (it was on at %s °C before; re-cool after a replug is off)",
                     self.slug, target)
            return
        try:
            if TARGET_TEMP in self.caps:
                cap = self.caps[TARGET_TEMP]
                self.sdk.set(self.id, TARGET_TEMP, max(cap["min"], min(cap["max"], round(target))))
            self.sdk.set(self.id, COOLER_ON, 1)
            self.cooler_on, self.target = True, target
            log.info("%s: cooler back on to %s °C after the replug (re-cool after a replug is on)", self.slug, target)
        except AsiError as e:
            log.warning("%s: re-cooling after the replug failed: %s", self.slug, e)

    def _lose(self, why):
        with self._lock:
            if self.exp is not None:
                self.exp_error = f"lost during the exposure: {why}"
                self.exp = None
                self.state = ERROR
            self.lost = why
            old, self.id = self.id, None
            if old is not None and self.cooler_on and self.warmup is None and self.target is not None:
                self._recool_to = self.target       # a warm-up in progress isn't resumed as cooling
            self.warmup = None
        with self._pulse_lock:
            self.pulses.clear()
        with self.driver._lock:
            self.driver.held.pop(self.unit, None)
        if old is not None:
            try:
                self.sdk.close(old)
            except AsiError:
                pass
        log.warning("%s: %s", self.slug, why)

    def _set(self, control, value):
        if self.id is None:
            raise AlpacaError(DRIVER_ERROR, f"The camera is {self.lost or 'not available'}")
        try:
            self.sdk.set(self.id, control, value)
        except AsiError as e:
            self._failed(e)
            raise AlpacaError(DRIVER_ERROR, str(e))

    def _failed(self, e):
        if e.code in (CAMERA_REMOVED, INVALID_ID, CAMERA_CLOSED):
            self._lose("not found: unplugged, or no power?")

    # ---------------------------------------------------------------- polling: temperatures and cooler
    def _run(self):
        while not self._stop.is_set():
            if self.id is None:
                if time.monotonic() - self._lost_at >= RELOCATE_S:
                    self._lost_at = time.monotonic()
                    self.sdk = self.sdk or self.driver.sdk
                    id_ = self.driver.locate(self.unit)
                    if id_ is not None and self._take(id_):
                        log.info("%s: back (SDK ID %d)", self.slug, id_)
                self._stop.wait(0.5)
                continue
            try:
                self.poll()
            except Exception:
                log.exception("%s: poll failed", self.slug)
            self._stop.wait(POLL_S)

    def poll(self):
        id_ = self.id
        if id_ is None:
            return
        caps = self.caps
        try:
            temp = self.sdk.get(id_, TEMPERATURE) / 10.0 if TEMPERATURE in caps else None
            on = bool(self.sdk.get(id_, COOLER_ON)) if COOLER_ON in caps else None
            target = self.sdk.get(id_, TARGET_TEMP) if TARGET_TEMP in caps else None
            power = self.sdk.get(id_, COOLER_POWER_PERC) if COOLER_POWER_PERC in caps else None
            heater = bool(self.sdk.get(id_, ANTI_DEW_HEATER)) if ANTI_DEW_HEATER in caps else None
        except AsiError as e:
            if e.code in (CAMERA_REMOVED, INVALID_ID):
                self._lose("not found: unplugged, or no power?")
                return
            self.last_error = str(e)
            self._fails += 1
            if self._fails >= FAILS_TO_REOPEN and self.exp is None:
                self._fails = 0
                self._lose(f"not answering ({e}): opening it again")
            return
        self._fails = 0
        if temp == 0.0 and time.monotonic() - getattr(self, "_opened_at", 0.0) < TEMP_SETTLE_S:
            temp = self.temperature          # a 2600MM Pro reads 0.0 °C once just after opening (2026-11-25)
        with self._lock:
            self._ok_at = time.monotonic()
            self.temperature, self.cooler_on, self.target, self.cooler_power = temp, on, target, power
            self.heater = heater

    # ---------------------------------------------------------------- exposures
    def area_problem(self):
        """Why the client's area can't be taken, or None."""
        i = self.info
        b = self.bin
        sw, sh = i["width"] // b, i["height"] // b
        if self.num_x < 1 or self.num_y < 1:
            return f"NumX and NumY must be at least 1 (are {self.num_x}, {self.num_y})"
        if self.start_x < 0 or self.start_y < 0:
            return "StartX and StartY can't be negative"
        if self.start_x + self.num_x > sw:
            return f"StartX + NumX = {self.start_x + self.num_x} passes the sensor's {sw} pixels at bin {b}"
        if self.start_y + self.num_y > sh:
            return f"StartY + NumY = {self.start_y + self.num_y} passes the sensor's {sh} pixels at bin {b}"
        return None

    def start_exposure(self, secs, light):
        self.ready()
        cap = self.caps.get(EXPOSURE) or {"min": 32, "max": 3600 * 10 ** 6}
        lo, hi = cap["min"] / 1e6, cap["max"] / 1e6
        if not lo - 1e-9 <= secs <= hi:
            raise AlpacaError(INVALID_VALUE, f"Duration {secs} s is outside {lo:g} to {hi:g} s")
        why = self.area_problem()
        if why:
            raise AlpacaError(INVALID_VALUE, why)
        with self._lock:
            if self.exp is not None:
                raise AlpacaError(INVALID_OPERATION, f"The camera is {STATE_NAMES[self.state]}: wait or abort first")
            if self.warmup is not None:
                raise AlpacaError(INVALID_OPERATION, "The camera is warming up")
            i = self.info
            b = self.bin
            area = (self.start_x, self.start_y, self.num_x, self.num_y, b)
            x, y, w, h = sdk_area(self.start_x, self.start_y, self.num_x, self.num_y, i["width"] // b, i["height"] // b,
                                  b)
            try:
                self.sdk.set_roi(self.id, w, h, b, x, y)
                rw, rh, rb, _, rx, ry = self.sdk.roi(self.id)     # the SDK moves a start it doesn't like, silently
                if (rw, rh, rb) != (w, h, b) or rx > self.start_x or ry > self.start_y:
                    raise AsiError(GENERAL_ERROR, f"ASISetROIFormat: asked {w}x{h} bin {b} at {x},{y}, the camera "
                                                  f"has {rw}x{rh} bin {rb} at {rx},{ry}")
                x, y = rx, ry
                self.sdk.set(self.id, EXPOSURE, max(cap["min"], round(secs * 1e6)))
                if HIGH_SPEED_MODE in self.caps:
                    self.sdk.set(self.id, HIGH_SPEED_MODE, self.readout)
                self.frame = None
                self.frame_info = None
                self.exp_error = None
                self.sdk.start_exposure(self.id, dark=not light)
            except AsiError as e:
                self._failed(e)
                self.state = ERROR
                self.exp_error = str(e)
                raise AlpacaError(DRIVER_ERROR, f"The exposure didn't start: {e}")
            self._token += 1
            self.exp = {"t0": time.monotonic(), "secs": secs, "light": light, "area": area, "sdk": (x, y, w, h),
                        "token": self._token}
            self.state = EXPOSING
            self.last_start = _now_iso()
            self.last_duration = secs
        log.info("%s: %s exposure %.3f s, %dx%d at %d,%d bin %d", self.slug, "light" if light else "dark", secs,
                 area[2], area[3], area[0], area[1], b)
        threading.Thread(target=self._expose, args=(self.exp,), name=f"{self.slug}-exposure", daemon=True).start()

    def _expose(self, exp):
        """Waits for the exposure, downloads it and cuts out the client's area. Ends quietly when it was aborted."""
        token = exp["token"]
        end = exp["t0"] + exp["secs"]
        late = end + EXP_LATE_S + exp["secs"] * 0.1
        while True:
            now = time.monotonic()
            if self._stop.is_set() or self.exp is None or self.exp["token"] != token:
                return
            if now < end - 0.5:
                time.sleep(min(0.5, end - 0.5 - now))
                continue
            try:
                st = self.sdk.exposure_status(self.id)
            except (AsiError, TypeError) as e:
                return self._exp_failed(token, f"status: {e}")
            if st == EXP_SUCCESS:
                break
            if st == EXP_FAILED:
                return self._exp_failed(token, "the camera reported the exposure failed")
            if st == EXP_IDLE and now > end + 2:
                return self._exp_failed(token, "the camera stopped exposing without a frame")
            if now > late:
                return self._exp_failed(token, f"not finished {now - end:.0f} s after it should have")
            time.sleep(0.02 if now < end + 1 else 0.1)
        with self._lock:
            if self.exp is None or self.exp["token"] != token:
                return
            self.state = READING
        x, y, w, h = exp["sdk"]
        sx, sy, nx, ny, b = exp["area"]
        t = time.monotonic()
        try:
            buf = bytearray(w * h * 2)
            self.sdk.download(self.id, buf)
        except (AsiError, TypeError) as e:
            if isinstance(e, AsiError):
                self._failed(e)
            return self._exp_failed(token, f"download: {e}")
        took = time.monotonic() - t
        data = cut(buf, x, y, w, h, sx, sy, nx, ny)
        del buf
        frame = Frame(data, nx, ny)
        edge = None
        if x + w < sx + nx or y + h < sy + ny:
            edge = (f"the last {sx + nx - x - w} column(s) and {sy + ny - y - h} row(s) are outside what the SDK can "
                    f"deliver at bin {b} and were sent as 0")
        info = {"width": nx, "height": ny, "bin": b, "x": sx, "y": sy, "secs": exp["secs"], "light": exp["light"],
                "download_s": round(took, 2), "edge": edge, "time": self.last_start}
        info.update(_stats(data))
        with self._lock:
            if self.exp is None or self.exp["token"] != token:
                return
            self.frame, self.frame_info = frame, info
            self.exp = None
            self.state = IDLE
        log.info("%s: frame %dx%d ready (download %.2f s)%s", self.slug, nx, ny, took, f"; {edge}" if edge else "")

    def _exp_failed(self, token, why):
        with self._lock:
            if self.exp is None or self.exp["token"] != token:
                return
            self.exp = None
            self.state = ERROR
            self.exp_error = why
        log.warning("%s: exposure failed: %s", self.slug, why)

    def abort(self, by):
        with self._lock:
            exp, self.exp = self.exp, None
            if exp is None:
                return
            self.state = IDLE
        try:
            self.sdk.stop_exposure(self.id)
        except (AsiError, TypeError) as e:
            log.warning("%s: ASIStopExposure: %s", self.slug, e)
        log.info("%s: exposure aborted (%s)", self.slug, by)

    def percent(self):
        with self._lock:
            exp, state = self.exp, self.state
        if exp is None:
            return 100 if self.frame is not None else 0
        if state == READING or exp["secs"] <= 0:
            return 100
        return max(0, min(100, int((time.monotonic() - exp["t0"]) / exp["secs"] * 100)))

    # ---------------------------------------------------------------- cooler and warm-up
    def cooler(self, on, by):
        if COOLER_ON not in self.caps:
            raise AlpacaError(NOT_IMPLEMENTED, "This camera has no cooler")
        if self.warmup is not None:
            self.warmup = None
            self.warmup_note = f"stopped ({by} switched the cooler {'on' if on else 'off'})"
        self._set(COOLER_ON, 1 if on else 0)
        self.cooler_on = on
        log.info("%s: cooler %s (%s)", self.slug, "on" if on else "off", by)

    def set_target(self, t, by):
        cap = self.caps.get(TARGET_TEMP)
        if cap is None:
            raise AlpacaError(NOT_IMPLEMENTED, "This camera has no cooler")
        if not cap["min"] <= t <= cap["max"]:
            raise AlpacaError(INVALID_VALUE, f"The target must be {cap['min']} to {cap['max']} °C")
        if self.warmup is not None:
            self.warmup = None
            self.warmup_note = f"stopped ({by} set a target)"
        self._set(TARGET_TEMP, round(t))
        self.target = round(t)
        log.info("%s: cooler target %d °C (%s)", self.slug, round(t), by)

    def start_warmup(self, by):
        if COOLER_ON not in self.caps:
            raise AlpacaError(NOT_IMPLEMENTED, "This camera has no cooler")
        if self.warmup is not None:
            return
        if not self.cooler_on:
            self.warmup_note = "nothing to do: the cooler is off"
            return
        self.warmup = {"t0": time.monotonic(), "from": self.temperature, "by": by}
        self.warmup_note = None
        log.info("%s: warming up from %s °C at %.1f °C a minute (%s)", self.slug, self.temperature,
                 self.settings["warmup_rate"], by)
        threading.Thread(target=self._warm, args=(self.warmup,), name=f"{self.slug}-warmup", daemon=True).start()

    def _warm(self, w):
        """Raises the target by the warm-up rate, never more than WARMUP_LEAD above the sensor, until the sensor is
        at ambient (the cooler hardly works and the sensor has stopped warming), then switches the cooler off.

        On the real 2600MM Pro (2026-11-25) the camera eases its cooler power down slowly, so the sensor lagged a
        target raised at the rate alone (target 28 °C, sensor 20 °C), the power fell to 0 % for that reason, and
        "power under 3 %" alone ended the warm-up 17 °C below ambient."""
        rate = self.settings["warmup_rate"]
        top = self.caps.get(TARGET_TEMP, {}).get("max", 30)
        # never below the target already set: the camera's regulation overshoots (a 2600MM held 12.6 °C for 15),
        # and a warm-up starting from the sensor lowered the target to 14 °C first (2026-11-26)
        known = [v for v in (self.temperature, self.target) if v is not None]
        target = max(known) if known else 0
        warm_reads = 0
        seen = []                    # (time, temperature) over the last flat_s
        flat_s = WARMUP_FLAT_STEPS * WARMUP_STEP_S
        while self.warmup is w and self.id is not None:
            now, temp = time.monotonic(), self.temperature
            if now - w["t0"] > WARMUP_LIMIT_S:
                self.warmup_note = f"gave up after {WARMUP_LIMIT_S / 60:.0f} minutes; cooler switched off"
                break
            if temp is not None:
                seen.append((now, temp))
                while seen and now - seen[0][0] > flat_s + WARMUP_STEP_S / 2:
                    seen.pop(0)
            flat = (temp is not None and seen and now - seen[0][0] >= flat_s - WARMUP_STEP_S / 2
                    and temp - seen[0][1] < WARMUP_FLAT_C)
            # at the highest target the camera takes (30 °C on a 2600) with ambient above it, the cooler holds there
            # with power to spare: nothing more for a warm-up to do
            at_top = temp is not None and target >= top and temp >= top - 0.5
            low = self.cooler_power is not None and self.cooler_power <= WARM_POWER
            if (low and flat) or at_top:
                warm_reads += 1
                if warm_reads >= 2:
                    self.warmup_note = f"done at {temp} °C"
                    break
            else:
                warm_reads = 0
            target = min(top, target + rate * WARMUP_STEP_S / 60)
            if temp is not None:
                target = min(target, max(temp + WARMUP_LEAD, self.target if self.target is not None else -99))
            try:
                self.sdk.set(self.id, TARGET_TEMP, round(target))
                self.target = round(target)
            except AsiError as e:
                if e.code in (CAMERA_REMOVED, INVALID_ID, CAMERA_CLOSED):
                    # unplugged mid-warm-up: lost as such, with the warm-up still marked, so "recool" doesn't turn
                    # an interrupted warm-up back into cooling after the replug
                    self.warmup_note = "stopped: the camera was unplugged"
                    self._lose("not found: unplugged, or no power?")
                    break
                self.warmup_note = f"failed: {e}"
                break
            self._stop_or(WARMUP_STEP_S)
        if self.warmup is w:
            self.warmup = None
            try:
                if self.id is not None:
                    self.sdk.set(self.id, COOLER_ON, 0)
                    self.cooler_on = False
            except AsiError as e:
                log.warning("%s: cooler off after the warm-up: %s", self.slug, e)
            log.info("%s: warm-up %s", self.slug, self.warmup_note)

    def _stop_or(self, secs):
        """Sleeps, but not past a stop (whose own warm-up then carries on in stop())."""
        end = time.monotonic() + secs
        while self.warmup is not None:
            left = end - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(0.2, left))

    # ---------------------------------------------------------------- guiding
    def pulse(self, direction, ms):
        if not self.info.get("st4"):
            raise AlpacaError(NOT_IMPLEMENTED, "This camera has no guide port")
        if direction not in DIRECTIONS:
            raise AlpacaError(INVALID_VALUE, f"Direction {direction} is not 0-3")
        if not 0 <= ms <= PULSE_MAX_MS:
            raise AlpacaError(INVALID_VALUE, f"Duration {ms} ms is outside 0 to {PULSE_MAX_MS} ms")
        self.ready()
        end = time.monotonic() + ms / 1000.0
        try:
            self.sdk.pulse_on(self.id, direction)
        except AsiError as e:
            self._failed(e)
            raise AlpacaError(DRIVER_ERROR, f"PulseGuide: {e}")
        with self._pulse_lock:
            self.pulses[direction] = end
        threading.Thread(target=self._pulse_end, args=(self.id, direction, end), daemon=True,
                         name=f"{self.slug}-pulse").start()

    def _pulse_end(self, id_, direction, end):
        while True:
            left = end - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(left, 0.05))
            with self._pulse_lock:
                if self.pulses.get(direction) != end:
                    return          # replaced by a newer pulse in the same direction (it ends that one)
        with self._pulse_lock:
            if self.pulses.get(direction) == end:
                del self.pulses[direction]
        try:
            self.sdk.pulse_off(id_, direction)
        except AsiError as e:
            log.warning("%s: ASIPulseGuideOff %s: %s", self.slug, DIRECTIONS[direction], e)

    def pulsing(self):
        with self._pulse_lock:
            now = time.monotonic()
            return any(t > now for t in self.pulses.values())

    def _all_pulses_off(self):
        with self._pulse_lock:
            self.pulses.clear()
        if self.id is None or not self.info.get("st4"):
            return
        for d in DIRECTIONS:
            try:
                self.sdk.pulse_off(self.id, d)
            except AsiError:
                pass

    # ---------------------------------------------------------------- what the hub asks
    def ready(self):
        if self.id is None:
            raise AlpacaError(DRIVER_ERROR, f"The camera is {self.lost or 'not available'}")

    def up(self):
        return self.id is not None and time.monotonic() - self._ok_at < UP_S

    def status_text(self):
        if self.id is None:
            return self.lost or "not available", "bad"
        if self.state == ERROR:
            return f"exposure failed: {self.exp_error}", "bad"
        if self.warmup is not None:
            return f"warming up: {_t(self.temperature)}", "warn"
        if self.exp is not None:
            return f"{STATE_NAMES[self.state]} ({self.percent()} %)", "warn"
        if self.cooler_on:
            return f"cooling: {_t(self.temperature)} (target {_t(self.target)}, {self.cooler_power} %)", "ok"
        return "idle" + (f", {_t(self.temperature)}" if self.temperature is not None else ""), "ok"

    def summary(self):
        text, st = self.status_text()
        return {"text": text, "state": st}

    def _sample(self):
        while not self._stop.wait(1.0):
            if self.up():
                self.app.history.add(time.time(), {"temp": self.temperature, "power": self.cooler_power,
                                                   "target": self.target if self.cooler_on else None})

    def stop(self):
        """Stops what runs, warms a cooled sensor up, then lets go of the camera (REFACTOR.md "Cameras", Safety). The
        page keeps answering meanwhile, so it shows the warm-up."""
        id_ = self.id
        if id_ is not None:
            self.abort("stopping")
            self._all_pulses_off()
            if self.cooler_on and (self.cooler_power or 0) > WARM_POWER:
                w = self.warmup
                if w is None:
                    self.start_warmup("stopping")
                    w = self.warmup
                end = time.monotonic() + WARMUP_LIMIT_S + 10
                while self.warmup is not None and self.warmup is w and time.monotonic() < end:
                    try:
                        self.poll()
                    except Exception:
                        pass
                    time.sleep(0.5)
            elif self.cooler_on:
                try:
                    self.sdk.set(id_, COOLER_ON, 0)
                except AsiError:
                    pass
        self._stop.set()
        self.srv.stop()
        if self.id is not None:
            try:
                self.sdk.close(self.id)
            except AsiError:
                pass
        with self.driver._lock:
            if self.driver.held.get(self.unit) is self:
                self.driver.held.pop(self.unit, None)
        self.id = None


def _t(v):
    return "?" if v is None else f"{v:.1f} °C"


def _now_iso():
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t % 1 * 1000):03d}Z"


def _stats(data):
    """Min, max and mean of a frame, from a sample (every 97th value) so it stays quick on 26 MP."""
    step = 97 if len(data) > 100000 else 1
    s = data[::step]
    if not len(s):
        return {}
    return {"min": min(s), "max": max(s), "mean": round(sum(s) / len(s))}


# ---------------------------------------------------------------- Alpaca Camera
def _float(p, name):
    try:
        return float(str(p.get(name.lower(), "")).strip())
    except ValueError:
        raise BadRequest(f"Missing or invalid {name}")


def _int(p, name):
    try:
        return int(str(p.get(name.lower(), "")).strip())
    except ValueError:
        raise BadRequest(f"Missing or invalid {name}")


def _bool(p, name):
    v = str(p.get(name.lower(), "")).strip().lower()
    if v not in ("true", "false"):
        raise BadRequest(f"{name} must be true or false")
    return v == "true"


class AsiCamera(AlpacaDevice):
    type, type_name, interface_version = "camera", "Camera", 4
    driver_version = VERSION
    driver_info = "ZWO ASI camera through ZWO's ASI camera SDK, alpaca-hub"
    PUT = {"binx", "biny", "cooleron", "fastreadout", "gain", "numx", "numy", "offset", "readoutmode",
           "setccdtemperature", "startx", "starty", "subexposureduration", "abortexposure", "pulseguide",
           "startexposure", "stopexposure"}

    def __init__(self, inst, uid, name):
        super().__init__(uid, name, "ZWO ASI camera")
        self.inst = inst

    @property
    def actions(self):
        c = self.inst.caps
        return [a for a, ctl in (("AntiDewHeater", ANTI_DEW_HEATER), ("Fan", FAN_ON), ("USBBandwidth",
                                                                                         BANDWIDTHOVERLOAD),
                                 ("RecoolAfterReplug", COOLER_ON)) if ctl in c]

    def set_connected(self, on):
        i = self.inst
        if on and i.id is None:
            raise AlpacaError(DRIVER_ERROR, f"The camera is {i.lost or 'not available'}")
        if on and not self.connected:
            # A client connecting when none was starts clean: the last client's frame and exposure aren't its own
            # (ConformU, 2026-11-25: ImageReady and LastExposureDuration before its first exposure). Not while an
            # exposure runs (a client reconnecting after a hub restart wants that one). The page keeps its summary.
            with i._lock:
                if i.exp is None:
                    i.frame = None
                    i.last_start = i.last_duration = None
                    if i.state == ERROR:
                        i.state = IDLE
        self.connected = on

    def action(self, name, parameters):
        if (name or "").lower() == "recoolafterreplug" and COOLER_ON in self.inst.caps:
            # a setting of this driver, not a camera control: on / off sets it, empty reads it
            v = (parameters or "").strip().lower()
            if v:
                if v not in ("on", "true", "1", "off", "false", "0"):
                    raise AlpacaError(INVALID_VALUE, f"{name}: on or off")
                self.inst.save_setting("recool", v in ("on", "true", "1"))
            return "on" if self.inst.settings.get("recool") else "off"
        keys = {"antidewheater": ("anti_dew", ANTI_DEW_HEATER), "fan": ("fan", FAN_ON),
                "usbbandwidth": ("bandwidth", BANDWIDTHOVERLOAD)}
        k = keys.get((name or "").lower())
        if k is None or k[1] not in self.inst.caps:
            return super().action(name, parameters)
        key, control = k
        v = (parameters or "").strip()
        if v and key == "anti_dew":
            # NINA reaches the camera's window heater this way (its Device Actions and Commands plugin; NINA's camera
            # panel shows a heater only for native drivers): kept on the camera, not as a separate device
            if v.lower() not in ("on", "true", "1", "off", "false", "0"):
                raise AlpacaError(INVALID_VALUE, f"{name}: on or off")
            self.inst.set_heater(v.lower() in ("on", "true", "1"), "Action")
        elif v:
            try:
                if key == "bandwidth":
                    self.inst.save_setting(key, int(v))
                elif v.lower() in ("on", "true", "1", "off", "false", "0"):
                    self.inst.save_setting(key, v.lower() in ("on", "true", "1"))
                else:
                    raise ValueError("on or off")
            except ValueError as e:
                raise AlpacaError(INVALID_VALUE, f"{name}: {e}")
        try:
            value = self.inst.sdk.get(self.inst.id, control)
        except (AsiError, TypeError) as e:
            raise AlpacaError(DRIVER_ERROR, str(e))
        return str(value) if key == "bandwidth" else ("on" if value else "off")

    # ---------------------------------------------------------------- GET
    def get(self, m, p):
        i = self.inst
        info, caps = i.info, i.caps
        if not self.connected:
            if m in _GET_MEMBERS:
                raise AlpacaError(NOT_CONNECTED, "Not connected")
            raise KeyError(m)
        i.ready()
        color = info.get("color")
        cooled = COOLER_ON in caps
        fast = HIGH_SPEED_MODE in caps and caps[HIGH_SPEED_MODE]["writable"]
        exp = caps.get(EXPOSURE) or {"min": 32, "max": 3600 * 10 ** 6}

        def ni(what):
            raise AlpacaError(NOT_IMPLEMENTED, f"{what} is not available on this camera")

        simple = {
            "binx": lambda: i.bin, "biny": lambda: i.bin,
            "camerastate": lambda: i.state,
            "cameraxsize": lambda: info["width"], "cameraysize": lambda: info["height"],
            "canabortexposure": lambda: True, "canasymmetricbin": lambda: False,
            "canfastreadout": lambda: bool(fast), "cangetcoolerpower": lambda: COOLER_POWER_PERC in caps,
            "canpulseguide": lambda: bool(info.get("st4")), "cansetccdtemperature": lambda: TARGET_TEMP in caps,
            "canstopexposure": lambda: False,
            "electronsperadu": lambda: info.get("e_per_adu") or ni("ElectronsPerADU"),
            "exposuremin": lambda: exp["min"] / 1e6, "exposuremax": lambda: exp["max"] / 1e6,
            "exposureresolution": lambda: 1e-6,
            "hasshutter": lambda: bool(info.get("shutter")),
            "imageready": lambda: i.frame is not None,
            "ispulseguiding": lambda: i.pulsing(),
            "maxadu": lambda: 65535,
            "maxbinx": lambda: max(info["bins"]), "maxbiny": lambda: max(info["bins"]),
            "numx": lambda: i.num_x, "numy": lambda: i.num_y,
            "startx": lambda: i.start_x, "starty": lambda: i.start_y,
            "percentcompleted": lambda: i.percent(),
            "pixelsizex": lambda: info["pixel_um"], "pixelsizey": lambda: info["pixel_um"],
            "readoutmodes": lambda: ["Normal", "High speed"] if fast else ["Normal"],
            "readoutmode": lambda: i.readout if fast else 0,
            "sensortype": lambda: 2 if color else 0,
        }
        if m in simple:
            return simple[m]()
        if m in ("bayeroffsetx", "bayeroffsety"):
            if not color:
                ni("BayerOffset")
            off = BAYER_OFFSETS.get(info.get("bayer"), (0, 0))
            return off[0] if m == "bayeroffsetx" else off[1]
        if m == "ccdtemperature":
            if TEMPERATURE not in caps:
                ni("CCDTemperature")
            if i.temperature is None:
                raise AlpacaError(VALUE_NOT_SET, "No temperature read yet")
            return i.temperature
        if m == "cooleron":
            if not cooled:
                ni("CoolerOn")
            return bool(i.cooler_on)
        if m == "coolerpower":
            if COOLER_POWER_PERC not in caps:
                ni("CoolerPower")
            return float(i.cooler_power or 0)
        if m == "setccdtemperature":
            if TARGET_TEMP not in caps:
                ni("SetCCDTemperature")
            return float(i.target if i.target is not None else 0)
        if m == "fastreadout":
            if not fast:
                ni("FastReadout")
            return i.readout == 1
        if m in ("gain", "gainmin", "gainmax"):
            cap = caps.get(GAIN) or ni("Gain")
            return {"gain": i.gain, "gainmin": cap["min"], "gainmax": cap["max"]}[m]
        if m in ("offset", "offsetmin", "offsetmax"):
            cap = caps.get(OFFSET) or ni("Offset")
            return {"offset": i.offset, "offsetmin": cap["min"], "offsetmax": cap["max"]}[m]
        if m == "sensorname":
            return ""           # mandatory in ICameraV4 (ConformU); ZWO's SDK names the camera, not the sensor chip
        if m in ("gains", "offsets", "fullwellcapacity", "heatsinktemperature", "subexposureduration"):
            ni({"gains": "Gains (gain is numeric)", "offsets": "Offsets (offset is numeric)",
                "fullwellcapacity": "FullWellCapacity (not in ZWO's SDK)",
                "heatsinktemperature": "HeatSinkTemperature (not in ZWO's SDK)",
                "subexposureduration": "SubExposureDuration"}[m])
        if m in ("lastexposurestarttime", "lastexposureduration"):
            if i.last_start is None:
                raise AlpacaError(VALUE_NOT_SET, "No exposure taken yet")
            return i.last_start if m == "lastexposurestarttime" else i.last_duration
        if m in ("imagearray", "imagearrayvariant"):
            f = i.frame
            if f is None:
                raise AlpacaError(INVALID_OPERATION, "No image: take an exposure first")
            return f
        if m == "devicestate":
            out = [{"Name": "CameraState", "Value": i.state}, {"Name": "ImageReady", "Value": i.frame is not None},
                   {"Name": "IsPulseGuiding", "Value": i.pulsing()}, {"Name": "PercentCompleted", "Value": i.percent()}]
            if i.temperature is not None:
                out.append({"Name": "CCDTemperature", "Value": i.temperature})
            if COOLER_POWER_PERC in caps:
                out.append({"Name": "CoolerPower", "Value": float(i.cooler_power or 0)})
            out.append({"Name": "TimeStamp", "Value": _now_iso()})
            return out
        raise KeyError(m)

    # ---------------------------------------------------------------- PUT
    def put(self, m, p):
        if m not in self.PUT:
            raise KeyError(m)
        if not self.connected:
            raise AlpacaError(NOT_CONNECTED, "Not connected")
        i = self.inst
        i.ready()
        caps, info = i.caps, i.info
        if m in ("binx", "biny"):
            b = _int(p, "BinX" if m == "binx" else "BinY")
            if b not in info["bins"]:
                raise AlpacaError(INVALID_VALUE, f"Bin {b} is not one of {info['bins']}")
            i.bin = b
            return None
        if m in ("numx", "numy", "startx", "starty"):
            v = _int(p, {"numx": "NumX", "numy": "NumY", "startx": "StartX", "starty": "StartY"}[m])
            setattr(i, {"numx": "num_x", "numy": "num_y", "startx": "start_x", "starty": "start_y"}[m], v)
            return None
        if m == "gain":
            cap = caps.get(GAIN)
            if cap is None:
                raise AlpacaError(NOT_IMPLEMENTED, "No gain control")
            v = _int(p, "Gain")
            if not cap["min"] <= v <= cap["max"]:
                raise AlpacaError(INVALID_VALUE, f"Gain must be {cap['min']} to {cap['max']}")
            i._set(GAIN, v)
            i.gain = v
            return None
        if m == "offset":
            cap = caps.get(OFFSET)
            if cap is None:
                raise AlpacaError(NOT_IMPLEMENTED, "No offset control")
            v = _int(p, "Offset")
            if not cap["min"] <= v <= cap["max"]:
                raise AlpacaError(INVALID_VALUE, f"Offset must be {cap['min']} to {cap['max']}")
            i._set(OFFSET, v)
            i.offset = v
            return None
        if m in ("readoutmode", "fastreadout"):
            fast = HIGH_SPEED_MODE in caps and caps[HIGH_SPEED_MODE]["writable"]
            if m == "fastreadout":
                if not fast:
                    raise AlpacaError(NOT_IMPLEMENTED, "FastReadout is not available on this camera")
                i.readout = 1 if _bool(p, "FastReadout") else 0
                return None
            v = _int(p, "ReadoutMode")
            if not 0 <= v < (2 if fast else 1):
                raise AlpacaError(INVALID_VALUE, f"ReadoutMode {v} is not one of the ReadoutModes")
            i.readout = v
            return None
        if m == "cooleron":
            i.cooler(_bool(p, "CoolerOn"), "Alpaca")
            return None
        if m == "setccdtemperature":
            i.set_target(_float(p, "SetCCDTemperature"), "Alpaca")
            return None
        if m == "subexposureduration":
            raise AlpacaError(NOT_IMPLEMENTED, "SubExposureDuration is not available on this camera")
        if m == "startexposure":
            secs = _float(p, "Duration")
            light = _bool(p, "Light")
            i.start_exposure(secs, light)
            return None
        if m == "abortexposure":
            i.abort("Alpaca")
            if i.state == ERROR:
                i.state = IDLE
            return None
        if m == "stopexposure":
            raise AlpacaError(NOT_IMPLEMENTED, "StopExposure: ZWO's SDK can't keep a partial frame (use AbortExposure)")
        if m == "pulseguide":
            i.pulse(_int(p, "Direction"), _int(p, "Duration"))
            return None
        raise KeyError(m)


_GET_MEMBERS = {
    "bayeroffsetx", "bayeroffsety", "binx", "biny", "camerastate", "cameraxsize", "cameraysize", "canabortexposure",
    "canasymmetricbin", "canfastreadout", "cangetcoolerpower", "canpulseguide", "cansetccdtemperature",
    "canstopexposure", "ccdtemperature", "cooleron", "coolerpower", "electronsperadu", "exposuremax", "exposuremin",
    "exposureresolution", "fastreadout", "fullwellcapacity", "gain", "gainmax", "gainmin", "gains", "hasshutter",
    "heatsinktemperature", "imagearray", "imagearrayvariant", "imageready", "ispulseguiding", "lastexposureduration",
    "lastexposurestarttime", "maxadu", "maxbinx", "maxbiny", "numx", "numy", "offset", "offsetmax", "offsetmin",
    "offsets", "percentcompleted", "pixelsizex", "pixelsizey", "readoutmode", "readoutmodes", "sensorname",
    "sensortype", "setccdtemperature", "startx", "starty", "subexposureduration", "devicestate"}


# ---------------------------------------------------------------- the page
class AsiApp(App):
    ui_dir = UI

    def __init__(self, inst):
        self.inst = inst
        self.history = History(["temp", "power", "target"], held=("target",))

    def status(self):
        i = self.inst
        text, st = i.status_text()
        caps = i.caps
        exp = i.exp
        return {
            "name": i.title, "model": i.ident.get("name"), "serial": i.unit, "has_serial": i.ident.get("has_serial", True),
            "sdk_id": i.id, "sdk": _sdk_version(i.sdk), "up": i.up(), "lost": i.lost, "state": text, "state_class": st,
            "sensor": {k: i.info.get(k) for k in ("width", "height", "pixel_um", "color", "bayer", "bins", "bit_depth",
                                                   "e_per_adu", "st4", "cooler", "usb3", "shutter")},
            "camera_state": STATE_NAMES.get(i.state), "percent": i.percent(),
            "exposure": None if exp is None else {"secs": exp["secs"], "light": exp["light"],
                                                  "area": list(exp["area"])},
            "exp_error": i.exp_error, "frame": i.frame_info,
            "area": {"bin": i.bin, "x": i.start_x, "y": i.start_y, "w": i.num_x, "h": i.num_y},
            "gain": i.gain, "offset": i.offset, "readout": i.readout,
            "temperature": i.temperature, "target": i.target, "cooler_on": i.cooler_on, "cooler_power": i.cooler_power,
            "cooled": COOLER_ON in caps,
            "target_range": [caps[TARGET_TEMP]["min"], caps[TARGET_TEMP]["max"]] if TARGET_TEMP in caps else None,
            "warmup": None if i.warmup is None else {"since": round(time.monotonic() - i.warmup["t0"]),
                                                     "from": i.warmup["from"]},
            "warmup_note": i.warmup_note,
            "settings": dict(i.settings),
            "has": {"anti_dew": ANTI_DEW_HEATER in caps, "fan": FAN_ON in caps, "bandwidth": BANDWIDTHOVERLOAD in caps},
            "bandwidth_range": [caps[BANDWIDTHOVERLOAD]["min"], caps[BANDWIDTHOVERLOAD]["max"]]
            if BANDWIDTHOVERLOAD in caps else None,
            "offset_range": [caps[OFFSET]["min"], caps[OFFSET]["max"]] if OFFSET in caps else None,
            "heater": i.heater, "alias": i.ident.get("alias"),
            "pulsing": i.pulsing(), "error": i.last_error, "connected": i.cam.connected, "uid": i.cam.uid,
        }

    def control(self, form):
        """Page controls (the page sends override=1: the checks are here). While a client is connected the cooler
        belongs to it, apart from Warm up and Cooler off (someone at the rig packing up); this driver's own settings
        (anti-dew, fan, USB bandwidth, warm-up rate) can be changed at any time."""
        i = self.inst
        op = form.get("op", "")
        v = form.get("value", "")
        log.info("%s page: %s %s", i.slug, op, v)
        client = i.cam.connected
        try:
            if op == "warmup":
                i.start_warmup("page")
                return 200, "Warming up" if i.warmup else (i.warmup_note or "Nothing to do")
            if op == "cooler" and v == "off":
                i.cooler(False, "page")
                return 200, "Cooler off"
            if client and op in ("cooler", "target"):
                return 409, "An Alpaca client is connected: it controls the cooler"
            if op == "cooler" and v == "on":
                i.cooler(True, "page")
                return 200, "Cooler on"
            if op == "target":
                try:
                    t = float(v)
                except ValueError:
                    return 400, "The target is a number of °C"
                i.set_target(t, "page")
                return 200, f"Target {round(t)} °C"
            if op == "heater":
                i.set_heater(v in ("on", "true", "1"), "page")
                return 200, f"Dew heater {'on' if i.heater else 'off'}"
            if op in ("anti_dew", "fan", "recool"):
                i.save_setting(op, v in ("on", "true", "1"))
                return 200, "Saved"
            if op in ("bandwidth", "warmup_rate", "offset"):
                try:
                    i.save_setting(op, float(v) if op == "warmup_rate" else int(v))
                except ValueError as e:
                    return 400, str(e)
                return 200, "Saved"
        except AlpacaError as e:
            return 409, e.message
        except ValueError as e:
            return 400, str(e)
        return 400, "op: warmup, cooler, target, anti_dew, fan, bandwidth, warmup_rate, offset or recool"


def _sdk_version(sdk):
    try:
        return sdk.sdk_version() if sdk is not None else None
    except Exception:
        return None


DRIVERS = [ZwoAsiDriver]
