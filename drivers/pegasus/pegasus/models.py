"""The Pegasus Astro power boxes this driver knows: what each one is asked, what its answers mean, what it can switch.

Sources: Pegasus Astro's own command tables (pegasusastro.com):
- Pocket Powerbox (firmware 1.1+, 2019), Pocket Powerbox Micro & Advance (2.5+, 2021; Advance 2.9+, 2023),
  Ultimate Powerbox (1.4+, 2018), Ultimate Powerbox v2 (2.4+, 2021), "Command List for Ultimate Powerbox v3" (web page).
- The v3 page lost most field names (typed as <name>, which browsers drop): their order was checked against how INDI's
  (pegasus_upb3.cpp) and INDIGO's (indigo_aux_upb3) drivers read the same answers. No code copied.
- Pocket Powerbox Advance: also its firmware 2.11.1, read out of a gen 1 box (2026-12-25). Commands, field order, scales and
  voltages agree with the table; what the table leaves out is noted at the class. Its answers to
  the questions checked on that box; every output switched there too.

All: a command ends with a newline, so does its answer; nothing is sent unasked. 9600 baud, the v3 115200.

Never sent, and refused by Model.encode(): PF / PQ (reboot: every output drops), PZ (everything at once), PE, PS on the
v3, US, DS, DSTR (power-on states), EE / EF (erase), the WiFi commands, PCUR, and an aggressiveness value (PD:nnn) except to an Advance from firmware 2.9: in the 2021 table, for older ones
and the Micro, DA:nnn sets it instead, so those are never sent DA either.
"""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    """One Alpaca switch of a model. key names its reading, alt a second reading used while the first is missing."""
    key: str
    label: str
    group: str                 # power, dew, auto, adjustable, relay, usb: can be switched; gauge: read-only
    desc: str = ""
    max: float = 1.0
    step: float = 1.0
    alt: str = ""

    @property
    def writable(self):
        return self.group != "gauge"


@dataclass(frozen=True)
class Adjustable:
    """An output whose voltage can be chosen. switch: the item that turns it on and off, "" when it is always on."""
    key: str                   # the reading with its voltage
    label: str
    choices: tuple
    switch: str = ""


# ------------------------------------------------------------------ reading answers
def num(s, lo=-1e9, hi=1e9):
    """A number in range, else None (nan, inf and text too)."""
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


def flags(s, n=None):
    s = s.strip()
    return [c == "1" for c in s] if re.fullmatch(r"[01]+", s) and n in (None, len(s)) else None


def climate(t, rh, dp):
    """The sensor's three readings, each None unless all make sense (no sensor plugged in)."""
    v = num(t, -60, 100), num(rh, 0.1, 100), num(dp, -100, 100)
    return dict(zip(("temp", "hum", "dewpoint"), v if None not in v else (None,) * 3))


def pct(raw):
    """A duty cycle of 0-255 in whole percent; duty() undoes it exactly for every percent."""
    return round(raw * 100 / 255)


def duty(percent):
    return round(percent * 255 / 100)


def version(text):
    return tuple(int(x) for x in re.findall(r"\d+", text or "")[:3])


def _numbers(f):
    v = [num(x) for x in f]
    return None if None in v else v


def volt_gauges():
    return [Item("volts", "Input voltage", "gauge", "Volts", 30.0, 0.01)]


class Model:
    id = ""
    title = ""
    baud = 9600
    identity = ""              # regular expression for the whole answer to P#
    reports = {}               # question -> (what its answer looks like, name of the method that reads it)
    fast = ("PA",)             # asked every second; the first one says the box is there
    slow = ()
    names = {}                 # question -> (what its answer starts with, item keys): names the user gave the outputs
    sets = ()                  # what may be sent to change something
    dew_ports = 2
    has_dew_max = False        # the most automatic dew control heats can be read (dew_max, in %) and set
    PV = r"(PV:)?\d+(\.\d+)*\w*"

    def __init__(self, firmware=""):
        self.firmware = firmware
        self.items = self.make_items()
        self.adjustables = self.make_adjustables()

    def make_items(self):
        """In Alpaca switch number order: only ever add at the end of a model's list."""
        raise NotImplementedError

    def make_adjustables(self):
        return []

    @classmethod
    def encode(cls, cmd):
        """The bytes for a command. ValueError for one this driver doesn't send to this model."""
        if (cmd not in ("P#", "PV") and cmd not in cls.reports and cmd not in cls.names
                and not any(re.fullmatch(p, cmd) for p in cls.sets)):
            raise ValueError(f"not a command this driver sends to a {cls.title}: {cmd!r}")
        return cmd.encode("ascii") + b"\n"

    @classmethod
    def is_answer(cls, cmd, line):
        if cmd == "P#":
            return bool(re.fullmatch(cls.identity, line))
        if cmd == "PV":
            return bool(re.fullmatch(cls.PV, line))
        if cmd in cls.reports:
            return bool(re.match(cls.reports[cmd][0], line))
        if cmd in cls.names:
            return line.startswith(cls.names[cmd][0])
        return line.startswith(cmd.split(":")[0] + ":")

    def read(self, cmd, line):
        """{reading: value} from the answer to a report question, or None if it can't be understood."""
        return getattr(self, self.reports[cmd][1])(line)

    def read_names(self, cmd, line):
        starts, keys = self.names[cmd]
        for s in starts:
            if line.startswith(s):
                got = [re.sub(r"[^\x20-\x7e]", "", x).strip()[:24] for x in line[len(s):].split(",")]
                return dict(zip(keys, got)) if len(got) == len(keys) else None
        return None

    def command(self, key, value, now):
        """(command, the report that shows it) for setting item or voltage key; now: the current readings."""
        raise ValueError(key)

    def auto_of(self, dew_key):
        """The automatic control that owns a dew heater's level."""
        return "auto"


def _overcurrent(got, power=4):
    """Overcurrent flags, power ports first and then dew heaters -> the readings."""
    named = [f"Power {i + 1}" if i < power else f"Dew heater {i + 1 - power}" for i, x in enumerate(got) if x]
    return {"fault": int(any(got)), "fault_at": ", ".join(named)}


# ------------------------------------------------------------------ Pocket Powerbox
class PocketPowerbox(Model):
    """PPB:voltage:current:temp:humidity:dewpoint:quad:dslr:dew1:dew2:autodew"""
    id, title = "ppb", "Pocket Powerbox"
    identity = r"PPB_OK"
    reports = {"PA": (r"PPB:", "_pa")}
    sets = (r"P[12]:[01]", r"P[34]:(\d|[1-9]\d|1\d\d|2[0-4]\d|25[0-5])", r"PD:[01]")
    fields = 10

    def make_items(self):
        return self._outputs(Item("dslr", "DSLR output, 8 V", "power", "8 V output, on or off")) + volt_gauges() + [
            Item("amps", "Current of the 12 V outputs", "gauge", "Amps, without the dew heaters", 50.0, 0.01)]

    def _outputs(self, second):
        return [Item("power1", "Power, 4 x 12 V", "power", "The four 12 V outputs, switched together"), second,
                Item("dew1", "Dew heater A", "dew", "Power in %. Setting it switches automatic dew control off", 100.0),
                Item("dew2", "Dew heater B", "dew", "Power in %. Setting it switches automatic dew control off", 100.0),
                Item("auto", "Automatic dew control", "auto",
                     "The box sets both dew heaters from its temperature and humidity sensor")]

    def _pa(self, line):
        f = line.split(":")[1:]
        if len(f) < self.fields:
            return None
        v = _numbers([f[0], f[1]] + f[5:10])
        if v is None or not all(0 <= x <= 255 for x in v[4:6]):
            return None
        out = {"volts": v[0], "power1": int(v[2] > 0), self.second: int(v[3] > 0), "dew1": pct(v[4]),
               "dew2": pct(v[5]), "auto": int(v[6] > 0), self.pa_amps: round(v[1] / 65, 2)}   # raw: 65 per amp
        out.update(climate(*f[2:5]))
        return out

    second, pa_amps = "dslr", "amps"

    def command(self, key, value, now):
        on = int(value > 0)
        if key in ("dew1", "dew2"):
            return f"P{2 + int(key[3])}:{duty(value)}", "PA"
        cmd = {"power1": "P1", self.second: "P2", "auto": "PD"}.get(key)
        if cmd is None:
            raise ValueError(key)
        return f"{cmd}:{on}", "PA"


class PocketPowerboxAdvance(PocketPowerbox):
    """As the Pocket Powerbox, then :power_warning:adjustable_volts. The Micro answers with the same table.

    In firmware 2.11.1: PA's current is the total one; PC's have one decimal; the warning means the box has cut the 12 V
    outputs (too much current, or an input above 14.5 V) and stays until P1:1; choosing a voltage doesn't switch the
    output on; setting a dew heater leaves automatic control on, which then sets it again."""
    id, title = "ppba", "Pocket Powerbox Advance"
    identity = r"PPBA_OK"
    reports = {"PA": (r"PPB[AM]?:", "_pa_advance"), "PC": (r"PC:", "_pc"), "PS": (r"PS:", "_ps"),
               "DA": (r"DA:\d+$", "_da")}
    fast, slow = ("PA", "PC"), ("PS",)
    sets = (r"P1:[01]", r"P2:([01]|3|5|7|8|9|12)", *PocketPowerbox.sets[1:],
            r"PD:([3-9]|[1-9]\d|1\d\d|2[0-4]\d|25[0-4])")
    fields = 12
    second, pa_amps = "adj", "amps_pa"

    def __init__(self, firmware=""):
        super().__init__(firmware)
        self.has_dew_max = "DA" in self.reports and version(firmware) >= (2, 9)
        if self.has_dew_max:
            self.slow = (*self.slow, "DA")

    def make_items(self):
        return self._outputs(Item("adj", "Adjustable output", "adjustable",
                                  "On or off, at the voltage set on the status page")) + volt_gauges() + [
            Item("amps", "Total current", "gauge", "Amps", 50.0, 0.01, alt="amps_pa"),
            Item("amps_12v", "Current of the 12 V outputs", "gauge", "Amps", 50.0, 0.01, alt="amps_pa"),
            Item("amps_dew1", "Current of dew heater A", "gauge", "Amps", 20.0, 0.01),
            Item("amps_dew2", "Current of dew heater B", "gauge", "Amps", 20.0, 0.01),
            Item("adj_v", "Adjustable output setting", "gauge", "Volts, read-only: set on the status page", 12.0, 0.1),
            Item("fault", "Power warning", "gauge", "On when the box has cut its 12 V outputs: overload, or input voltage too high. "
                 "It can also come on after they were switched off with very little connected. Switching them on "
                 "again clears it")]

    def make_adjustables(self):
        seven = (7,) if version(self.firmware) >= (2, 9) else ()      # in the 2023 table only
        return [Adjustable("adj_v", "Adjustable output", tuple(sorted((3, 5, 8, 9, 12) + seven)), "adj")]

    def _pa_advance(self, line):
        out = self._pa(line)
        f = line.split(":")[1:]
        if out is None or _numbers(f[10:12]) is None:
            return None
        out.update({"fault": int(num(f[10]) > 0), "fault_at": "", "adj_v": num(f[11])})
        return out

    def _pc(self, line):
        v = _numbers(line.split(":")[1:5])
        return dict(zip(("amps", "amps_12v", "amps_dew1", "amps_dew2"), v)) if v and len(v) == 4 else None

    def _ps(self, line):
        v = _numbers(line.split(":")[1:4])
        return dict(zip(("avg", "ah", "wh"), v)) if v and len(v) == 3 else None

    def _da(self, line):
        raw = num(line.split(":")[1], 0, 255)
        return None if raw is None else {"dew_max": pct(raw)}

    def command(self, key, value, now):
        if key == "adj_v":
            return f"P2:{int(value)}", "PA"
        if key == "dew_max" and self.has_dew_max and 1 <= value <= 100:      # PD:0 and PD:1 switch automatic dew
            return f"PD:{min(254, duty(value))}", "DA"
        return super().command(key, value, now)


class PocketPowerboxMicro(PocketPowerboxAdvance):
    id, title = "ppbm", "Pocket Powerbox Micro"
    identity = r"PPBM_OK"
    reports = {k: v for k, v in PocketPowerboxAdvance.reports.items() if k != "DA"}
    sets = PocketPowerboxAdvance.sets[:-1]


# ------------------------------------------------------------------ Ultimate Powerbox v1 and v2
class UltimatePowerbox(Model):
    """UPB:voltage:current:power:temp:humidity:dewpoint:ports:usb:dew x2:port currents x4:dew currents x2:overcurrent:
    autodew. The currents' scale differs between sources, so only the total (in amps) is used."""
    id, title = "upb", "Ultimate Powerbox"
    identity = r"UPB_OK"
    reports = {"PA": (r"UPB2?:", "_pa"), "PC": (r"(PC:)?\d+(\.\d+)?(:\d+(\.\d+)?){2,3}$", "_pc")}
    slow = ("PC",)
    sets = (r"P[1-4]:[01]", r"P[56]:(\d|[1-9]\d|1\d\d|2[0-4]\d|25[0-5])", r"PU:[01]", r"PD:[01]")
    fields = 18

    def make_items(self):
        return ([Item(f"power{i}", f"Power {i}", "power", "12 V output, on or off") for i in range(1, 5)]
                + self._dew() + self._usb() + volt_gauges()
                + [Item("amps", "Total current", "gauge", "Amps", 50.0, 0.01)] + self._gauges()
                + [Item("fault", "Overcurrent", "gauge", "On when an output has switched itself off on too much current")])

    def _dew(self):
        d = "Power in %. Setting it switches automatic dew control off"
        return [Item("dew1", "Dew heater A", "dew", d, 100.0), Item("dew2", "Dew heater B", "dew", d, 100.0),
                Item("auto", "Automatic dew control", "auto",
                     "The box sets both dew heaters from its temperature and humidity sensor")]

    def _usb(self):
        return [Item("usb1", "USB hub, ports 1-5", "usb", "Ports 1 to 5 together; port 6 is always on")]

    def _gauges(self):
        return []

    def _pa(self, line):
        f = line.split(":")[1:]
        n = self.dew_ports
        if len(f) < self.fields:
            return None
        v = _numbers(f[:3] + f[8:8 + n] + f[-1:])
        ports, trip = flags(f[6], 4), flags(f[-2])
        usb = self._read_usb(f[7])
        if v is None or ports is None or usb is None or trip is None or not all(0 <= x <= 255 for x in v[3:3 + n]):
            return None
        auto = self._read_auto(int(v[-1]))
        if auto is None:
            return None
        out = {"volts": v[0], "amps": v[1], "watts": v[2], **usb, **auto, **climate(*f[3:6]), **_overcurrent(trip)}
        out.update({f"power{i + 1}": int(x) for i, x in enumerate(ports)})
        out.update({f"dew{i + 1}": pct(v[3 + i]) for i in range(n)})
        return out

    def _read_usb(self, text):
        x = flags(text, 1)
        return None if x is None else {"usb1": int(not x[0])}          # 0 is on: a reversed flag

    def _read_auto(self, n):
        return {"auto": int(n > 0)}

    def _pc(self, line):
        v = _numbers(line.removeprefix("PC:").split(":")[:3])
        return dict(zip(("avg", "ah", "wh"), v)) if v else None

    def command(self, key, value, now):
        on = int(value > 0)
        if re.fullmatch(r"power[1-4]", key):
            return f"P{key[5]}:{on}", "PA"
        if re.fullmatch(r"dew[1-3]", key) and int(key[3]) <= self.dew_ports:
            return f"P{4 + int(key[3])}:{duty(value)}", "PA"
        if key == "usb1":
            return f"PU:{on}", "PA"
        if key == "auto":
            return f"PD:{on}", "PA"
        raise ValueError(key)


class UltimatePowerbox2(UltimatePowerbox):
    """As v1 with six USB ports, three dew heaters, and automatic dew as one number for all three."""
    id, title = "upb2", "Ultimate Powerbox v2"
    identity = r"UPB2_OK"
    reports = {**UltimatePowerbox.reports, "PS": (r"PS:", "_ps")}
    slow = ("PC", "PS")
    sets = (r"P[1-4]:[01]", r"P[5-7]:(\d|[1-9]\d|1\d\d|2[0-4]\d|25[0-5])", r"P8:([3-9]|1[0-2])", r"U[1-6]:[01]",
            r"PD:[0-7]")
    fields, dew_ports = 20, 3
    AUTO = ((), (1, 2, 3), (1,), (2,), (3,), (1, 2), (1, 3), (2, 3))      # PD value -> heaters under automatic control

    def _dew(self):
        d = "Power in %. Setting it switches this heater's automatic control off"
        return ([Item(f"dew{i}", f"Dew heater {i}", "dew", d, 100.0) for i in (1, 2, 3)]
                + [Item(f"auto{i}", f"Dew heater {i} automatic", "auto",
                        "The box sets this heater from its temperature and humidity sensor") for i in (1, 2, 3)])

    def _usb(self):
        return [Item(f"usb{i}", f"USB {i}", "usb", "USB port, on or off") for i in range(1, 7)]

    def _gauges(self):
        return [Item("adj_v", "Adjustable output setting", "gauge",
                     "Volts, read-only: set on the status page. This output is always on", 12.0, 0.1)]

    def make_adjustables(self):
        return [Adjustable("adj_v", "Adjustable output, always on", tuple(range(3, 13)))]

    def _read_usb(self, text):
        x = flags(text, 6)
        return None if x is None else {f"usb{i + 1}": int(on) for i, on in enumerate(x)}

    def _read_auto(self, n):
        return {f"auto{i}": int(i in self.AUTO[n]) for i in (1, 2, 3)} if 0 <= n <= 7 else None

    def _ps(self, line):
        """PS:1111:8 -> power-on states and the adjustable output's voltage."""
        f = line.split(":")
        v = num(f[2], 0, 15) if len(f) > 2 else None
        return None if v is None else {"adj_v": v}

    def auto_of(self, dew_key):
        return "auto" + dew_key[3]

    def command(self, key, value, now):
        on = int(value > 0)
        if re.fullmatch(r"usb[1-6]", key):
            return f"U{key[3]}:{on}", "PA"
        if re.fullmatch(r"auto[1-3]", key):
            want = {i for i in (1, 2, 3) if (on if f"auto{i}" == key else now.get(f"auto{i}"))}
            return f"PD:{self.AUTO.index(tuple(sorted(want)))}", "PA"
        if key == "adj_v":
            return f"P8:{int(value)}", "PS"
        if key in ("usb1", "auto"):
            raise ValueError(key)
        return super().command(key, value, now)


# ------------------------------------------------------------------ Ultimate Powerbox v3
class UltimatePowerbox3(Model):
    """Where INDI and INDIGO disagree, Pegasus' page and INDIGO agree: dew levels are 0-100 %, automatic dew is set
    per heater ("ADW1:1")."""
    id, title = "upb3", "Ultimate Powerbox v3"
    baud = 115200
    identity = r"UPBv3_[0-9A-Za-z]+(_[0-9A-Za-z]+)?"
    reports = {"PA": (r"PA:", "_pa"), "VR": (r"VR:", "_vr"), "UA": (r"UA:", "_ua"), "AJ": (r"AJ:", "_aj"),
               "PD": (r"PDS?:", "_pd"), "IS": (r"IS:", "_is"), "ES": (r"ES:", "_es"), "PC": (r"PC:", "_pc")}
    fast, slow = ("PA", "VR"), ("UA", "AJ", "PD", "IS", "ES", "PC")
    names = {"PNL": (("PNL:", "PLN:"), tuple(f"power{i}" for i in range(1, 7))),
             "UNL": (("UNL:", "ULN:"), tuple(f"usb{i}" for i in range(1, 9))),
             "DNL": (("DNL:", "DLN:", "ULN:"), tuple(f"dew{i}" for i in range(1, 4)))}
    sets = (r"P[1-6]:(0|100)", r"D[1-3]:(100|[1-9]?\d)", r"ADW[1-3]:[01]", r"U[1-8]:[01]", r"RL:[01]",
            r"PJ:([01]|[3-9]|1[0-2])", r"PB:([01]|1[2-9]|2[0-4])")
    dew_ports = 3

    def make_items(self):
        at = "On or off, at the voltage set on the status page"
        ro = "Volts, read-only: set on the status page"
        return ([Item(f"power{i}", f"Power {i}", "power", "12 V output, on or off") for i in range(1, 7)]
                + UltimatePowerbox2._dew(self)
                + [Item("buck", "Adjustable 3-12 V output", "adjustable", at),
                   Item("boost", "Adjustable 12-24 V output", "adjustable", at),
                   Item("relay", "Relay", "relay", "Relay contact, closed or open")]
                + [Item(f"usb{i}", f"USB {i}", "usb", "USB port, on or off") for i in range(1, 9)]
                + [Item("buck_v", "Adjustable 3-12 V setting", "gauge", ro, 12.0, 0.1),
                   Item("boost_v", "Adjustable 12-24 V setting", "gauge", ro, 24.0, 0.1)]
                + volt_gauges()
                + [Item("amps", "Total current", "gauge", "Amps", 50.0, 0.01),
                   Item("fault", "Overcurrent", "gauge", "On when a power port has switched itself off on too much "
                        "current. Switching that port on again clears it")])

    def make_adjustables(self):
        return [Adjustable("buck_v", "Adjustable 3-12 V output", tuple(range(3, 13)), "buck"),
                Adjustable("boost_v", "Adjustable 12-24 V output", tuple(range(12, 25)), "boost")]

    @staticmethod
    def _f(line, n):
        v = _numbers(line.split(":")[1:n + 1])
        return v if v and len(v) == n else None

    def _pa(self, line):
        v = self._f(line, 12)
        if v is None or not all(0 <= x <= 100 for x in v):
            return None
        out = {f"power{i + 1}": int(v[i] > 0) for i in range(6)}
        out.update({f"dew{i + 1}": round(v[6 + i]) for i in range(3)})
        out.update({"buck": int(v[9] > 0), "boost": int(v[10] > 0), "relay": int(v[11] > 0)})
        return out

    def _vr(self, line):
        v = self._f(line, 2)
        return v and {"volts": v[0], "amps": v[1]}

    def _ua(self, line):
        v = self._f(line, 8)
        return v and {f"usb{i + 1}": int(x > 0) for i, x in enumerate(v)}

    def _aj(self, line):
        """AJ:5:1:19:0 is buck 5 V and on, boost 19 V and off."""
        v = self._f(line, 4)
        return v and {"buck_v": v[0], "boost_v": v[2]}

    def _pd(self, line):
        x = flags("".join(line.split(":")[1:]), 3)
        return x and {f"auto{i + 1}": int(on) for i, on in enumerate(x)}

    def _is(self, line):
        """Before firmware 1.4 six flags; from then on six currents (unit not documented, not used) and the flags as
        one word: IS:0:0:0:120:0:0:000100."""
        f = line.split(":")[1:]
        x = flags(f[6], 6) if len(f) >= 7 else flags("".join(f), 6) if len(f) == 6 else None
        return x and _overcurrent(x, 6)

    def _es(self, line):
        f = line.split(":")[1:4]
        return climate(*f) if len(f) == 3 else None

    def _pc(self, line):
        v = self._f(line, 3)
        return v and dict(zip(("avg", "ah", "wh"), v))

    def auto_of(self, dew_key):
        return "auto" + dew_key[3]

    def command(self, key, value, now):
        on = int(value > 0)
        m = re.fullmatch(r"(power|dew|auto|usb)(\d)", key)
        if m:
            kind, n = m[1], m[2]
            return {"power": (f"P{n}:{100 * on}", "PA"), "dew": (f"D{n}:{round(value)}", "PA"),
                    "auto": (f"ADW{n}:{on}", "PD"), "usb": (f"U{n}:{on}", "UA")}[kind]
        if key in ("buck_v", "boost_v"):
            return ("PJ" if key == "buck_v" else "PB") + f":{int(value)}", "AJ"
        return {"buck": f"PJ:{on}", "boost": f"PB:{on}", "relay": f"RL:{on}"}[key], "PA"


NINE_SIX = (PocketPowerboxAdvance, PocketPowerbox, PocketPowerboxMicro, UltimatePowerbox2, UltimatePowerbox)
MODELS = {m.id: m for m in NINE_SIX + (UltimatePowerbox3,)}
