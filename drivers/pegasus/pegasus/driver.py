"""Pegasus Astro power boxes: Alpaca Switch (every output) and ObservingConditions (the climate sensor), with a status
page. models.py knows the boxes. Their motor ports (a Focuser) aren't driven yet.

Decided for safety: power ports are on/off only (the v3 could dim them, but a camera or mount must not get a chopped
supply), and the adjustable outputs' voltages are read-only for Alpaca programs. They are set on the page, and only while
that output is off, where it can be switched off. SetSwitch(True) would otherwise mean "the highest voltage".
"""
import logging
import os
import threading
import time

from hub.api import Driver, Instance, unit_of
from hub.devserver import (DRIVER_ERROR, INVALID_VALUE, NOT_CONNECTED, NOT_IMPLEMENTED, VALUE_NOT_SET, AlpacaDevice,
                           AlpacaError, App, BadRequest, DeviceServer, History)

from . import VERSION
from .driver_ids import FTDI, V3
from .link import Link, NoAnswer, probe
from .models import MODELS, NINE_SIX, UltimatePowerbox3

log = logging.getLogger("pegasus")
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")


def _sim(name, usb, usb_serial, **kw):
    def make(i):
        from . import sim
        kws = {k: v(i) for k, v in kw.items()}
        return getattr(sim, name)(**kws), usb, f"{usb_serial}{i + 1}", "Simulated Pegasus power box"
    return make


class PegasusDriver(Driver):
    """The boxes behind an ordinary FTDI chip, which other makers use too. They say nothing unasked, so they are asked,
    after every other driver for these chips (NiteCrawler, Optec): those recognise theirs without hearing from this one.
    probe_baud is the NiteCrawler's speed, not theirs (9600): the hub listens at every probe_baud first, and one more
    would open a NiteCrawler's port twice. The probe changes the open port's speed instead.
    lines stays off: turning DTR/RTS on here would turn it on for the other makers' devices as well."""
    key = "pegasus"
    title = "Pegasus Pocket Powerbox / Ultimate Powerbox v1, v2"
    usb_ids = FTDI
    probe_baud = 57600
    probe_priority = 200
    models = NINE_SIX
    simulators = {"ppba": _sim("SimPPBA", (0x0403, 0x6015), "SIMPPBA"),
                  "ppb": _sim("SimPPB", (0x0403, 0x6015), "SIMPPB"),
                  "upb": _sim("SimUPB", (0x0403, 0x6015), "SIMUPB"),
                  "upb2": _sim("SimUPB2", (0x0403, 0x6015), "SIMUPBB")}

    def probe(self, ser):
        return probe(ser, self.models)

    def start(self, ctx, port, ident):
        return PegasusInstance(self, ctx, port, ident)


class PegasusV3Driver(PegasusDriver):
    """The v3 has its own USB product ID and speed, and needs DTR on (Pegasus)."""
    key = "upb3"
    title = "Pegasus Ultimate Powerbox v3"
    usb_ids = V3
    probe_baud = UltimatePowerbox3.baud
    probe_priority = 100
    lines = True
    models = (UltimatePowerbox3,)
    simulators = {"upb3": _sim("SimUPB3", (0x303A, 0x9005), "SIMUPV", serial=lambda i: f"51A0{i + 1:04X}")}


class PegasusInstance(Instance):
    def __init__(self, driver, ctx, port, ident):
        unit = unit_of(ident, port)              # the v3's own serial number, else the FTDI chip's
        n = ctx.unit_number()
        slug = driver.key if n == 0 else f"{driver.key}-{n + 1}"
        nth = "" if n == 0 else f" #{n + 1}"
        self.model = MODELS[ident["model"]](ident.get("firmware") or "")
        super().__init__(driver, port, ident, slug, self.model.title + nth)
        self.link = Link(ctx.opener_for(port, self.model.baud), port.device, self.model)
        self.box = Box(self.link)
        name = "Pegasus " + self.model.title + nth + (" SIMULATED" if ctx.simulated else "")
        info = f"Pegasus driver {VERSION}, box firmware {ident.get('firmware') or 'unknown'}"
        self.switch = SwitchDevice(self.box, ctx.uid(unit, "switch"), name + " outputs", info)
        self.sensors = SensorsDevice(self.box, ctx.uid(unit, "oc"), name + " sensors", info)
        self.app = PegasusApp(self)
        self.srv = DeviceServer([self.switch, self.sensors], self.app, VERSION, public_urls=ctx.public_urls,
                                simulated=ctx.simulated, is_local=ctx.is_local)
        self.srv.start()
        self.local_port = self.srv.port
        self.link.start()
        self.app.start_history()
        log.info("%s on %s (unit %s, firmware %s)", self.title, port.device, unit, ident.get("firmware"))

    def stop(self):
        """Leaves every output as it is: the equipment stays powered while the hub restarts or updates."""
        self.app.stop_history()
        self.srv.stop()
        self.link.stop()

    def up(self):
        return self.link.up()

    def summary(self):
        r = self.link.now
        if not self.up():
            return {"text": "no answer", "state": "bad"}
        amps = r.get("amps", r.get("amps_pa"))
        parts = [f"{r['volts']:.1f} V"] if r.get("volts") is not None else []
        if amps is not None:
            parts.append(f"{amps:.2f} A")
        if r.get("temp") is not None:
            parts.append(f"{r['temp']:.1f} °C")
        if r.get("fault"):
            parts.insert(0, "power warning" + (f": {r['fault_at']}" if r.get("fault_at") else ""))
        return {"text": " · ".join(parts) or "up", "state": "warn" if r.get("fault") else "ok"}


# ------------------------------------------------------------------ the outputs, as numbered switches
class Box:
    """The box's outputs and gauges, numbered as its model lists them."""

    def __init__(self, link):
        self.link, self.model, self.items = link, link.model, link.model.items
        self._write_lock = threading.Lock()      # dew, voltages: commands that belong together
        self.by_key = {it.key: i for i, it in enumerate(self.items)}

    def label(self, it):
        name = self.link.names.get(it.key)
        return f"{it.label}: {name}" if name else it.label

    def reading(self, it):
        r = self.link.now
        v = r.get(it.key)
        return r.get(it.alt) if v is None and it.alt else v

    def blind_dew(self):
        """The dew heaters under automatic control while the box reads no temperature: [(name, level in %)]. Firmware
        2.11.1 of the Pocket Powerbox Advance then takes the air to be at its dew point and heats at its full setting.
        The reading must be there and empty: before the first report nothing is known."""
        r = self.link.now
        if not self.link.up() or r.get("temp", 0) is not None:
            return []
        return [(self.label(it), r.get(it.key)) for it in self.items
                if it.group == "dew" and r.get(self.model.auto_of(it.key))]

    def value(self, i):
        it = self.items[i]
        if not self.link.up():
            raise AlpacaError(DRIVER_ERROR, "The power box isn't answering" + self._why())
        v = self.reading(it)
        if v is None:
            raise AlpacaError(VALUE_NOT_SET, f"{it.label}: no reading from the box")
        return float(min(max(v, 0.0), it.max))

    def _why(self):
        return f" ({self.link.last_error})" if self.link.last_error else ""

    def _send(self, what, key, value):
        try:
            done = self.link.set(key, value)
        except (NoAnswer, OSError) as e:
            raise AlpacaError(DRIVER_ERROR, f"{what}: the power box isn't answering ({e})")
        if not done:
            raise AlpacaError(DRIVER_ERROR, f"{what}: the power box didn't take the change")

    def write(self, i, v):
        it = self.items[i]
        if not it.writable:
            raise AlpacaError(NOT_IMPLEMENTED, f"{it.label} is read-only")
        if not 0 <= v <= it.max:
            raise AlpacaError(INVALID_VALUE, f"{it.label}: 0 to {it.max:g}")
        with self._write_lock:
            if it.group == "dew":
                auto = self.model.auto_of(it.key)
                if self.link.now.get(auto) != 0:          # else the box would set the level itself again
                    self._send(it.label, auto, 0)
            self._send(it.label, it.key, round(v))

    def set_dew_max(self, percent):
        """The most automatic dew control heats, in %. The box keeps it. It switches nothing on or off."""
        if not self.model.has_dew_max:
            raise AlpacaError(NOT_IMPLEMENTED, "This box's automatic dew maximum can't be set here")
        if not 1 <= percent <= 100 or percent != int(percent):
            raise AlpacaError(INVALID_VALUE, "Automatic maximum: 1 to 100 %, a whole number")
        with self._write_lock:
            self._send("Automatic maximum", "dew_max", int(percent))

    def set_volts(self, key, volts):
        """An adjustable output's voltage, only while that output is off (unless it can't be switched off)."""
        a = next(a for a in self.model.adjustables if a.key == key)
        if volts not in a.choices:
            raise AlpacaError(INVALID_VALUE, "Voltages: " + ", ".join(map(str, a.choices)) + " V")
        with self._write_lock:
            if a.switch and self.value(self.by_key[a.switch]):
                raise AlpacaError(INVALID_VALUE, "Switch this output off before changing its voltage")
            self._send("Voltage", key, volts)
            if a.switch:                      # firmware 2.11.1 leaves it off; others not known
                try:
                    self.link.refresh()
                except (NoAnswer, OSError):
                    pass
                if self.link.now.get(a.switch) != 0:
                    self._send(a.label, a.switch, 0)


# ------------------------------------------------------------------ Alpaca
def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _number(p, name):
    try:
        v = float((p.get(name.lower()) or "").strip())
    except ValueError:
        raise BadRequest(f"Missing or invalid {name}")
    if v != v or abs(v) == float("inf"):
        raise BadRequest(f"Invalid {name}")
    return v


class _Device(AlpacaDevice):
    driver_version = VERSION

    def __init__(self, box, uid, name, info):
        super().__init__(uid, name, f"Pegasus Astro {box.model.title}")
        self.box, self.driver_info = box, info

    def set_connected(self, on):
        if on and not self.box.link.up():
            raise AlpacaError(DRIVER_ERROR, "The power box isn't answering" + self.box._why())
        self.connected = on

    def need_connected(self):
        if not self.connected:
            raise AlpacaError(NOT_CONNECTED, "Not connected")


class SwitchDevice(_Device):
    type, type_name, interface_version = "switch", "Switch", 3
    GET = {"maxswitch", "devicestate", "canwrite", "canasync", "getswitchname", "getswitchdescription",
           "minswitchvalue", "maxswitchvalue", "switchstep", "statechangecomplete", "getswitch", "getswitchvalue"}
    PUT = {"setswitch", "setswitchvalue", "setswitchname", "setasync", "setasyncvalue", "cancelasync"}

    def _id(self, p):
        try:
            i = int((p.get("id") or "").strip())
        except ValueError:
            raise BadRequest("Missing or invalid Id")
        if not 0 <= i < len(self.box.items):
            raise AlpacaError(INVALID_VALUE, "Switch Id out of range")
        return i

    def get(self, m, p):
        if m not in self.GET:
            raise KeyError(m)
        self.need_connected()
        box = self.box
        if m == "maxswitch":
            return len(box.items)
        if m == "devicestate":
            out = []
            for i, it in enumerate(box.items):
                try:
                    v = box.value(i)
                except AlpacaError:
                    continue
                out += [{"Name": f"GetSwitch{i}", "Value": v > 0}, {"Name": f"GetSwitchValue{i}", "Value": v}]
            return out + [{"Name": "TimeStamp", "Value": _now_iso()}]
        i = self._id(p)
        it = box.items[i]
        if m == "statechangecomplete":
            raise AlpacaError(NOT_IMPLEMENTED, "Switches are synchronous")
        if m == "getswitch":
            return box.value(i) > 0
        if m == "getswitchvalue":
            return box.value(i)
        return {"canwrite": it.writable, "canasync": False, "getswitchname": box.label(it),
                "getswitchdescription": it.desc, "minswitchvalue": 0.0, "maxswitchvalue": it.max,
                "switchstep": it.step}[m]

    def put(self, m, p):
        if m not in self.PUT:
            raise KeyError(m)
        self.need_connected()
        i = self._id(p)
        it = self.box.items[i]
        if m == "setswitch":
            state = (p.get("state") or "").strip().lower()
            if state not in ("true", "false"):
                raise BadRequest("Missing or invalid State")
            self.box.write(i, it.max if state == "true" else 0.0)
        elif m == "setswitchvalue":
            self.box.write(i, _number(p, "Value"))
        elif m == "setswitchname":
            raise AlpacaError(NOT_IMPLEMENTED, "Names can't be set here")
        else:
            raise AlpacaError(NOT_IMPLEMENTED, "Switches are synchronous")


SENSORS = ("CloudCover", "DewPoint", "Humidity", "Pressure", "RainRate", "SkyBrightness", "SkyQuality",
           "SkyTemperature", "StarFWHM", "Temperature", "WindDirection", "WindGust", "WindSpeed")
CLIMATE = {"temperature": 0, "humidity": 1, "dewpoint": 2}


class SensorsDevice(_Device):
    type, type_name, interface_version = "observingconditions", "ObservingConditions", 2
    GET = {"averageperiod", "devicestate", "sensordescription", "timesincelastupdate"} | {s.lower() for s in SENSORS}

    def _climate(self):
        r = self.box.link.now
        if not self.box.link.up() or r.get("temp") is None:
            raise AlpacaError(VALUE_NOT_SET, "No reading from the box's temperature and humidity sensor")
        return r["temp"], r["hum"], r["dewpoint"]

    def get(self, m, p):
        if m not in self.GET:
            raise KeyError(m)
        self.need_connected()
        if m == "averageperiod":
            return 0.0
        if m in CLIMATE:
            return self._climate()[CLIMATE[m]]
        if m == "devicestate":
            try:
                t, rh, dp = self._climate()
            except AlpacaError:
                return []
            return [{"Name": "Temperature", "Value": t}, {"Name": "Humidity", "Value": rh},
                    {"Name": "DewPoint", "Value": dp}, {"Name": "TimeStamp", "Value": _now_iso()}]
        if m in ("sensordescription", "timesincelastupdate"):
            n = p.get("sensorname")
            if n is None:
                raise BadRequest("Missing SensorName")
            if n and n.lower() not in {s.lower() for s in SENSORS}:
                raise AlpacaError(INVALID_VALUE, "Unknown sensor name")
            if n and n.lower() not in CLIMATE:
                raise AlpacaError(NOT_IMPLEMENTED, "Sensor not available on this device")
            if m == "timesincelastupdate":
                age = self.box.link.climate_age()
                if age is None:
                    raise AlpacaError(VALUE_NOT_SET, "No reading yet")
                return round(age, 2)
            if not n:
                raise AlpacaError(INVALID_VALUE, "SensorName required")
            return f"The {self.box.model.title}'s temperature and humidity sensor"
        raise AlpacaError(NOT_IMPLEMENTED, "Sensor not available on this device")

    def put(self, m, p):
        if m not in ("averageperiod", "refresh"):
            raise KeyError(m)
        self.need_connected()
        if m == "averageperiod" and _number(p, "AveragePeriod") != 0:
            raise AlpacaError(INVALID_VALUE, "Only an average period of 0 is supported")


# ------------------------------------------------------------------ the status page
class PegasusApp(App):
    ui_dir = UI
    KEYS = ("volts", "amps", "temp", "hum", "dewpoint", "dew1", "dew2", "dew3")

    def __init__(self, inst):
        self.inst = inst
        self.history = History(self.KEYS, held=("dew1", "dew2", "dew3"))
        self._stop = threading.Event()

    def start_history(self):
        threading.Thread(target=self._sample, name="pegasus-history", daemon=True).start()

    def stop_history(self):
        self._stop.set()

    def _sample(self):
        while not self._stop.wait(1.0):
            if self.inst.up():
                r = dict(self.inst.link.now)
                r.setdefault("amps", r.get("amps_pa"))
                self.history.add(time.time(), {k: r.get(k) for k in self.KEYS})

    def status(self):
        i, link, box = self.inst, self.inst.link, self.inst.box
        up = link.up()
        r = dict(link.now) if up else {}
        r.setdefault("amps", r.get("amps_pa"))
        items = [{"key": it.key, "group": it.group, "name": box.label(it), "desc": it.desc, "max": it.max,
                  "value": box.reading(it) if up else None} for it in box.items]
        return {"up": up, "port": i.port.device, "title": i.title, "firmware": i.ident.get("firmware"),
                "serial": i.ident.get("serial") or i.port.serial, "revision": i.ident.get("revision"), "baud": i.model.baud,
                "items": items, "blind_dew": box.blind_dew(), "now": r,
                "has_dew_max": box.model.has_dew_max, "error": link.last_error, "stats": dict(link.stats),
                "adjustables": [{"key": a.key, "label": a.label, "choices": a.choices, "switch": a.switch}
                                for a in i.model.adjustables],
                "names": [i.switch.name, i.sensors.name], "uids": [i.switch.uid, i.sensors.uid]}

    def control(self, form):
        """op=set (key, value) or op=volts (an adjustable output's key, value) or op=dewmax (value). Refused by DeviceServer while a client is
        connected, unless unlocked on the page."""
        box, key = self.inst.box, form.get("key") or ""
        try:
            v = float(form.get("value") or "")
        except ValueError:
            return 400, "value: a number"
        if v != v or abs(v) == float("inf"):
            return 400, "value: a number"
        try:
            if form.get("op") == "volts" and key in [a.key for a in box.model.adjustables]:
                box.set_volts(key, v)
                return 200, f"Set to {v:g} V"
            if form.get("op") == "dewmax":
                box.set_dew_max(v)
                return 200, f"Automatic maximum: {v:g} %"
            if form.get("op") == "set" and key in box.by_key:
                n = box.by_key[key]
                box.write(n, v)
                return 200, f"{box.label(box.items[n])}: done"
        except AlpacaError as e:
            return 400, e.message
        return 400, "Unknown control"


DRIVERS = [PegasusDriver, PegasusV3Driver]
