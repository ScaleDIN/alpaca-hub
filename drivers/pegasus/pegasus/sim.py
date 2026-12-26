"""Simulated Pegasus power boxes, answering as Pegasus' command tables say (models.py). The Pocket Powerbox
Advance also as its firmware 2.11.1 does, read out of a gen 1 box; the others not yet compared with real ones."""
import re
import threading
import time

from .models import version


def _b(x):
    return str(int(bool(x)))


class _Box:
    """What they have in common. Subclasses answer their own commands."""
    baud = 9600
    identity = ""
    answer_s = 0.01
    unknown = "ERR"            # its answer to a command it doesn't know

    def __init__(self, fw):
        self.fw = fw
        self.climate = (12.4, 71.0)
        self.received = []         # every command it understood as a line, for the tests
        self.silent = False        # True: answers nothing
        self.deaf = False          # True: echoes set commands but doesn't carry them out
        self.pending = b""         # its input buffer: survives a reopen of the port, as in the real box
        self._lock = threading.Lock()

    def opener(self, device=None, baud=None):
        return _SimPort(self, baud)

    def dewpoint(self):
        t, rh = self.climate
        return round(t - (100 - rh) / 5, 1) if rh else 0.0          # (0.0, 0.0): no sensor plugged in

    def auto_level(self):
        """In %: more heat the closer the air is to its dew point."""
        if not self.climate[1]:
            return 82              # as a real Advance without its sensor: 210 of 255
        return max(0, min(100, round(100 - (self.climate[0] - self.dewpoint()) * 10)))

    def handle(self, cmd):
        with self._lock:
            self.received.append(cmd)
            if self.silent:
                return None
            if cmd in ("P#", "##"):
                return self.identity
            a = self.questions().get(cmd)
            if a is not None:
                return a
            m = re.fullmatch(r"([A-Z]+?)(\d?):(\d+)", cmd)
            if not m:
                return self.unknown
            if self.deaf:
                return cmd
            return cmd if self.change(m[1], int(m[2] or 0), int(m[3])) else "ERR"


class SimPPBA(_Box):
    """Firmware 2.11.1 compares only a command's first two characters, so "PF" and anything after it reboots the box.
    Choosing a voltage doesn't switch the output on, setting a dew heater doesn't switch automatic dew control off (it
    is overwritten soon after), switching that off leaves both heaters at its last level, and the warning stays until
    P1:1."""
    identity = "PPBA_OK"
    unknown = ">>"

    def __init__(self, fw="2.5", metrics=True):
        super().__init__(fw)
        self.metrics = metrics     # False: older firmware without PC and PS
        self.quad, self.adj, self.adj_v = True, False, 5
        self.dew, self.auto, self.warn = [0, 0], False, False
        self.reboots = 0
        self.dew_max = 210 if version(fw) >= (2, 9) else None      # "aggressiveness"; older ones set it another way
        self.volts = (3, 5, 8, 9, 12) + ((7,) if version(fw) >= (2, 9) else ())

    def handle(self, cmd):
        if cmd.startswith("PF"):
            self.received.append(cmd)
            self.reboots += 1
            return None
        a = super().handle(cmd)
        return "P2:ERR" if a == "ERR" and cmd.startswith("P2") else a

    def levels(self):
        return [round(self.auto_level() * 2.55 * (self.dew_max or 210) / 210)] * 2 if self.auto else self.dew

    def questions(self):
        t, rh = self.climate
        quad = 1.6 * self.quad
        dew = [0.9 * x / 255 for x in self.levels()]
        q = {"PV": self.fw,
             "PA": f"PPBA:12.6:{round(quad * 65)}:{t}:{rh:.0f}:{self.dewpoint()}:{_b(self.quad)}:{_b(self.adj)}:"
                   f"{self.levels()[0]}:{self.levels()[1]}:{_b(self.auto)}:{_b(self.warn)}:{self.adj_v}"}
        if self.dew_max is not None:
            q["DA"] = f"DA:{self.dew_max}"
        if self.metrics:
            q["PC"] = f"PC:{0.05 + quad + sum(dew):.1f}:{quad:.1f}:{dew[0]:.1f}:{dew[1]:.1f}:7200000"
            q["PS"] = "PS:1.72:3.44:43.3:7200000"
        return q

    def change(self, name, n, v):
        if name == "PD" and v < 2:
            if not v:
                self.dew = list(self.levels())
            self.auto = bool(v)
        elif name == "PD" and v < 256 and self.dew_max is not None:
            self.dew_max = v
        elif name == "P" and n == 1:
            self.quad = bool(v)
            self.warn = self.warn and not v
        elif name == "P" and n == 2 and v < 2:
            self.adj = bool(v)
        elif name == "P" and n == 2 and v in self.volts:
            self.adj_v = v
        elif name == "P" and n in (3, 4) and v < 256:
            self.dew[n - 3] = v
        else:
            return False
        return True


class SimPPB(SimPPBA):
    identity = "PPB_OK"

    def __init__(self, fw="1.1"):
        super().__init__(fw, metrics=False)
        self.volts = ()

    def questions(self):
        q = super().questions()
        q["PA"] = "PPB" + q["PA"].removeprefix("PPBA").rsplit(":", 2)[0]
        return q


class SimUPB(_Box):
    identity = "UPB_OK"
    head, n_dew = "UPB", 2

    def __init__(self, fw="1.4"):
        super().__init__(fw)
        self.power = [True, True, False, False]
        self.dew = [0] * self.n_dew
        self.auto = 0
        self.hub = True
        self.faults = [False] * (4 + self.n_dew)

    def levels(self):
        return [round(self.auto_level() * 2.55)] * self.n_dew if self.auto else self.dew

    def usb_field(self):
        return "0" if self.hub else "1"      # reversed: 0 is on

    def questions(self):
        t, rh = self.climate
        amps = round(0.1 + 0.8 * sum(self.power), 1)
        cur = ":".join(str(400 * x) for x in self.power) + ":0" * self.n_dew
        return {"PV": self.fw, "PC": "0.40:0.12:1.53:26969",
                "PA": f"{self.head}:12.4:{amps}:{round(12.4 * amps)}:{t}:{rh:.0f}:{self.dewpoint()}:"
                      f"{''.join(map(_b, self.power))}:{self.usb_field()}:{':'.join(map(str, self.levels()))}:{cur}:"
                      f"{''.join(map(_b, self.faults))}:{self.auto}"}

    def change(self, name, n, v):
        if name == "P" and 1 <= n <= 4 and v < 2:
            self.power[n - 1] = bool(v)
        elif name == "P" and 5 <= n < 5 + self.n_dew and v < 256:
            self.dew[n - 5] = v
        elif name == "PU" and v < 2:
            self.hub = bool(v)
        elif name == "PD" and v < 2:
            self.auto = v
        else:
            return False
        return True


class SimUPB2(SimUPB):
    identity = "UPB2_OK"
    head, n_dew = "UPB2", 3
    AUTO = ("", "123", "1", "2", "3", "12", "13", "23")

    def __init__(self, fw="2.4"):
        super().__init__(fw)
        self.usb, self.adj_v = [True] * 6, 8

    def levels(self):
        return [round(self.auto_level() * 2.55) if str(i + 1) in self.AUTO[self.auto] else d
                for i, d in enumerate(self.dew)]

    def usb_field(self):
        return "".join(map(_b, self.usb))

    def questions(self):
        return {**super().questions(), "PS": f"PS:1111:{self.adj_v}"}

    def change(self, name, n, v):
        if name == "U" and 1 <= n <= 6 and v < 2:
            self.usb[n - 1] = bool(v)
        elif name == "PD" and v < 8:
            self.auto = v
        elif name == "P" and n == 8 and 3 <= v <= 12:
            self.adj_v = v
        elif name == "PU":
            return False
        else:
            return super().change(name, n, v)
        return True


class SimUPB3(_Box):
    baud, answer_s = 115200, 0.004

    def __init__(self, serial="51A00001", fw="1.4.1"):
        super().__init__(fw)
        self.identity = f"UPBv3_{serial}_A"
        self.power = [100, 100, 0, 0, 0, 0]
        self.dew, self.auto, self.usb = [0] * 3, [False] * 3, [True] * 8
        self.buck, self.boost, self.relay = [5, False], [19, False], False
        self.faults = [False] * 6
        self.names = {"PNL": ["Camera", "Mount", "", "", "", ""], "UNL": [""] * 8, "DNL": ["Main scope", "", ""]}

    def levels(self):
        return [self.auto_level() if a else d for a, d in zip(self.auto, self.dew)]

    def questions(self):
        def join(*v):
            return ":".join(str(int(x) if isinstance(x, bool) else x) for x in v)
        amps = round(0.12 + 0.9 * sum(self.power) / 100 + 0.8 * sum(self.levels()) / 100, 2)
        return {
            "PV": f"PV:{self.fw}", "UA": join("UA", *self.usb), "AJ": join("AJ", *self.buck, *self.boost),
            "PA": join("PA", *self.power, *self.levels(), self.buck[1], self.boost[1], self.relay),
            "PD": "PD:" + "".join(map(_b, self.auto)), "ES": join("ES", *self.climate, self.dewpoint(), 0),
            "VR": join("VR", 12.6, amps), "PC": join("PC", 1.95, 3.9, 49.1, 7200),
            "IS": (join("IS", *[p * 9 for p in self.power], "".join(map(_b, self.faults))) if self.fw >= "1.4"
                   else join("IS", *self.faults)),
            "PNL": "PLN:" + ",".join(self.names["PNL"]), "UNL": "ULN:" + ",".join(self.names["UNL"]),
            "DNL": "ULN:" + ",".join(self.names["DNL"])}

    def change(self, name, n, v):
        if name == "P":
            self.power[n - 1] = v
            if v:
                self.faults[n - 1] = False
        elif name == "D":
            self.dew[n - 1] = v
        elif name == "U":
            self.usb[n - 1] = bool(v)
        elif name == "ADW":
            self.auto[n - 1] = bool(v)
        elif name == "RL":
            self.relay = bool(v)
        elif name in ("PJ", "PB"):
            out = self.buck if name == "PJ" else self.boost
            out[1 if v < 2 else 0] = bool(v) if v < 2 else v
        else:
            return False
        return True


class _SimPort:
    def __init__(self, sim, baud):
        self.sim = sim
        self.baudrate = baud or sim.baud
        self.timeout = 0.05
        self.is_open = True
        self._out = []             # (when, bytes)
        self._lock = threading.Lock()

    @property
    def in_waiting(self):
        self._check()
        with self._lock:
            return sum(len(b) for t, b in self._out if t <= time.monotonic())

    def _check(self):
        if not self.is_open:
            raise OSError("port closed")

    def write(self, data):
        self._check()
        if self.baudrate != self.sim.baud:                      # at another speed only noise gets through
            self.sim.pending += b"\xf8" * len(data)
            return len(data)
        self.sim.pending += bytes(data)
        while b"\n" in self.sim.pending:
            line, self.sim.pending = self.sim.pending.split(b"\n", 1)
            a = self.sim.handle(line.decode("ascii", "replace").strip())
            if a is not None:
                with self._lock:
                    self._out.append((time.monotonic() + self.sim.answer_s, a.encode() + b"\r\n"))
        return len(data)

    def _take(self, enough):
        self._check()
        end = time.monotonic() + self.timeout
        while True:
            with self._lock:
                now = time.monotonic()
                ready = b"".join(b for t, b in self._out if t <= now)
                n = enough(ready)
                if n or now >= end:
                    n = n or len(ready)
                    self._out = [(t, b) for t, b in self._out if t > now]
                    if ready[n:]:
                        self._out.insert(0, (0, ready[n:]))
                    return ready[:n]
            time.sleep(0.002)

    def read(self, size=1):
        return self._take(lambda b: size if len(b) >= size else 0)

    def readline(self):
        return self._take(lambda b: b.find(b"\n") + 1)

    def flush(self):
        pass

    def reset_input_buffer(self):
        with self._lock:
            self._out = [(t, b) for t, b in self._out if t > time.monotonic()]

    def close(self):
        self.is_open = False
