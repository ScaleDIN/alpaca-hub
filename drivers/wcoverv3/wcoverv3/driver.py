"""WandererCover V3 flat panel with Wanderer's firmware: Alpaca CoverCalibrator, plus its own status page.

A driver folder of its own (not part of drivers/wcover, the V4-EC's): the V3 never speaks first, so it must be asked,
and on a CH340 port that is only allowed where the user said the V3 is (hub/api.py, assigned_only). The serial link
(v3link.py) comes from Wanderer's V3 firmware; the Alpaca handler is the V4-EC driver's, unchanged.
"""
import logging
import os
import threading
import time

from hub.api import Driver, Instance, unit_of
from hub.devserver import (DRIVER_ERROR, INVALID_OPERATION, INVALID_VALUE, NOT_CONNECTED, NOT_IMPLEMENTED,
                           AlpacaDevice, AlpacaError, App, BadRequest, DeviceServer, History)

from . import VERSION
from .cover import CalibratorState, CoverBusy, CoverDevice, CoverState
from .v3link import V3_BAUD, V3CoverLink, probe_v3

log = logging.getLogger("wcoverv3")
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
CH340 = frozenset({(0x1A86, 0x7523)})   # its USB serial chip (no serial number: the unit is the COM port)
MODEL = "WandererCover V3"


class WandererCoverV3Driver(Driver):
    """It shares the CH340 with the WandererBox, which acts on any byte: so it probes only a port the user gave it on
    the Overview, and only while that port stays silent. Wanderer Empire does the same: the user picks the COM port and
    the model."""
    key = "wcoverv3"
    title = MODEL
    usb_ids = CH340
    probe_baud = V3_BAUD
    assigned_only = True
    lines = True               # an Arduino board, opened with DTR/RTS on as the V4-EC is; probe_v3 waits its restart
    simulators = {"panelv3": lambda i: (_sim(), (0x1A86, 0x7523), "", "Simulated WandererCover V3")}

    def probe(self, ser):
        return probe_v3(ser)

    def start(self, ctx, port, ident):
        return WandererCoverV3Instance(self, ctx, port, ident)


def _sim():
    from .sim import SimV3
    return SimV3()


class CoverCalibrator(AlpacaDevice):
    """Alpaca CoverCalibrator, answering as the V4-EC driver's does."""
    type, type_name, interface_version = "covercalibrator", "CoverCalibrator", 1
    driver_info = f"{MODEL} flat panel (stock firmware), alpaca-hub"
    driver_version = VERSION
    GET = {"coverstate", "calibratorstate", "brightness", "maxbrightness", "covermoving", "calibratorchanging",
           "devicestate"}
    PUT = {"opencover", "closecover", "haltcover", "calibratoron", "calibratoroff"}

    def __init__(self, cover, uid, name):
        super().__init__(uid, name, f"{MODEL} flat panel")
        self.cover = cover

    def get(self, m, p):
        if m not in self.GET:
            raise KeyError(m)
        if not self.connected:
            raise AlpacaError(NOT_CONNECTED, "Not connected")
        snap = self.cover.snapshot()
        return {"coverstate": lambda: int(snap.cover), "calibratorstate": lambda: int(snap.calibrator),
                "brightness": lambda: snap.brightness, "maxbrightness": lambda: self.cover.max_brightness,
                "covermoving": lambda: snap.cover == CoverState.MOVING,
                "calibratorchanging": lambda: snap.calibrator == CalibratorState.NOT_READY,
                "devicestate": lambda: [{"Name": "CoverState", "Value": int(snap.cover)},
                                        {"Name": "CalibratorState", "Value": int(snap.calibrator)},
                                        {"Name": "Brightness", "Value": snap.brightness},
                                        {"Name": "TimeStamp", "Value": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())}],
                }[m]()

    def put(self, m, p):
        if m not in self.PUT:
            raise KeyError(m)
        if not self.connected:
            raise AlpacaError(NOT_CONNECTED, "Not connected")
        if m == "calibratoron":
            try:
                b = int((p.get("brightness") or "").strip())
            except ValueError:
                raise BadRequest("Missing or invalid Brightness")
        try:
            if m == "opencover":
                self.cover.open()
            elif m == "closecover":
                self.cover.close()
            elif m == "haltcover":
                self.cover.halt()
            elif m == "calibratoron":
                self.cover.calibrator_on(b)
            else:
                self.cover.calibrator_off()
        except NotImplementedError as e:
            raise AlpacaError(NOT_IMPLEMENTED, str(e) or "Not supported by this panel")
        except ValueError as e:
            raise AlpacaError(INVALID_VALUE, str(e))
        except CoverBusy as e:
            raise AlpacaError(INVALID_OPERATION, str(e))
        except (RuntimeError, OSError) as e:
            raise AlpacaError(DRIVER_ERROR, str(e))
        return None


class CoverApp(App):
    ui_dir = UI

    def __init__(self, inst):
        self.inst = inst
        self.history = History(["brightness"], held=("brightness",))   # the V3 reports nothing else that changes

    def status(self):
        i = self.inst
        snap = i.cover.snapshot()
        return {"name": i.alpaca.name, "port": i.port.device, "model": i.ident.get("model"),
                "firmware": i.ident.get("firmware"), "up": i.cover.up(), "error": i.link.last_error,
                "connected": i.alpaca.connected, "cover_state": int(snap.cover),
                "cover": CoverState(snap.cover).name.lower().replace("_", " "),
                "calibrator_state": int(snap.calibrator),
                "calibrator": CalibratorState(snap.calibrator).name.lower().replace("_", " "),
                "brightness": snap.brightness, "max_brightness": i.cover.max_brightness, "uid": i.alpaca.uid}

    def control(self, form):
        op, cover = form.get("op", ""), self.inst.cover
        log.info("panel page: %s %s", op, form.get("value", ""))
        try:
            if op == "open":
                cover.open()
                return 200, "Opening (the panel answers nothing until the cover has moved)"
            if op == "close":
                cover.close()
                return 200, "Closing (the panel answers nothing until the cover has moved)"
            if op == "light":
                b = int(form.get("value") or 0)
                if b <= 0:
                    cover.calibrator_off()
                    return 200, "Light off"
                cover.calibrator_on(b)
                return 200, f"Light on at {b}"
        except (ValueError, CoverBusy) as e:
            return 409, str(e)
        except (RuntimeError, OSError) as e:
            return 503, str(e)
        return 400, "op: open, close or light"


class WandererCoverV3Instance(Instance):
    def __init__(self, driver, ctx, port, ident):
        unit = unit_of(ident, port)   # no serial number anywhere: the COM port
        n = ctx.unit_number()
        slug = "panelv3" if n == 0 else f"panelv3-{n + 1}"      # slugs are hub-wide: not the V4-EC's "panel"
        title = "Flat panel V3" if n == 0 else f"Flat panel V3 #{n + 1}"
        super().__init__(driver, port, ident, slug, title)
        self.link = V3CoverLink(port.device, opener=ctx.opener_for(port, V3_BAUD))
        self.cover = CoverDevice(self.link)
        name = MODEL if n == 0 else f"{MODEL} #{n + 1}"   # clients key on the UniqueID
        self.alpaca = CoverCalibrator(self.cover, ctx.uid(unit, "cover"), name)
        self.app = CoverApp(self)
        self.srv = DeviceServer([self.alpaca], self.app, VERSION, public_urls=ctx.public_urls,
                                simulated=ctx.simulated, is_local=ctx.is_local)
        self._stop = threading.Event()
        self.cover.start()
        self.srv.start()
        self.local_port = self.srv.port
        threading.Thread(target=self._sample, name="panelv3-history", daemon=True).start()
        log.info("%s on %s (%s)", title, port.device, ident)

    def _sample(self):
        while not self._stop.wait(1.0):
            if self.cover.up():
                self.app.history.add(time.time(), {"brightness": float(self.cover.snapshot().brightness)})

    def stop(self):
        self._stop.set()
        self.srv.stop()
        self.cover.stop()

    def up(self):
        return self.cover.up()

    def summary(self):
        if not self.up():
            return {"text": "no answer", "state": "bad"}
        snap = self.cover.snapshot()
        parts = [CoverState(snap.cover).name.lower(), "light off" if snap.brightness == 0 else f"light {snap.brightness}"]
        state = {CoverState.MOVING: "warn", CoverState.ERROR: "bad"}.get(snap.cover, "ok")
        return {"text": " · ".join(parts), "state": state}


DRIVERS = [WandererCoverV3Driver]
