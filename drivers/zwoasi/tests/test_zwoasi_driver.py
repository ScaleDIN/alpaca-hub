"""zwoasi's own tests, on the simulated SDK: finding cameras, the frame area the SDK is asked for and the cut, the
Alpaca Camera (exposures, ImageArray as JSON and as ImageBytes, aborts, the cooler, guiding), the page's controls, the
warm-up on stop, and an unplug. The hub's contract tests (tests/test_contract.py) also run it through the hub."""
import array
import json
import math
import os
import struct
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                                              # the driver folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(HERE))))           # the repository (hub)

from hub.api import HubContext  # noqa: E402
from hub.ports import PortInfo  # noqa: E402
from zwoasi import driver as D  # noqa: E402
from zwoasi import sim as S  # noqa: E402
from zwoasi.asi import COOLER_ON, EXPOSURE, TARGET_TEMP  # noqa: E402


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class FakeHub:
    def __init__(self, folder):
        self.config_dir, self.simulated = folder, True
        self.use_standalone_settings = False

        class Settings:
            primary = {}
        self.settings = Settings()

    def public_urls(self):
        return []

    def is_local(self, ip):
        return True

    def free_number(self, key):
        return 0


class FindTests(unittest.TestCase):
    def test_lists_cameras_with_their_serials_without_initialising_them(self):
        a, b = S.small(0), S.guide(1)
        units = D.ZwoAsiDriver().find(None, [a, b])
        self.assertEqual([u["serial"] for u in units], [a.serial_no, b.serial_no])
        self.assertFalse(a.is_open or b.is_open, "find closes what it opened")
        self.assertEqual(a.inits + b.inits, 0, "ASIInitCamera would disturb a camera another program is using")
        json.dumps(units)

    def test_in_use_elsewhere_no_serial_and_unplugged(self):
        a, b = S.small(0), S.small(1)
        a.in_use, b.serial_no = True, None
        units = D.ZwoAsiDriver().find(None, [a, b])
        self.assertEqual([(u["serial"], u["has_serial"]) for u in units], [("ZWOASItest-ID1", False)])
        b.unplug()
        self.assertEqual(D.ZwoAsiDriver().find(None, [a, b]), [])

    def test_simulators(self):
        for name, factory in D.ZwoAsiDriver.simulators.items():
            sim, usb, serial, desc = factory(0)
            self.assertEqual(usb[0], 0x03C3, name)
            self.assertIn("ZWO", desc)


class RealModelTests(unittest.TestCase):
    def test_2600mm_as_read_from_the_real_camera(self):
        sdk = S.SimSdk([S.mm(0)])
        c = sdk.cameras()[0]
        sdk.open(0)
        caps = sdk.controls(0)
        self.assertEqual((caps[0]["min"], caps[0]["max"], caps[0]["default"]), (-25, 700, 200), "gain")
        self.assertEqual(sdk.get(0, 8), 0, "the first temperature read after opening is 0")
        self.assertNotEqual(sdk.get(0, 8), 0)
        self.assertEqual((c["width"], c["height"], c["bins"]), (6248, 4176, [1, 2, 3, 4]))
        self.assertEqual(D.ZwoAsiDriver.simulators["asi2600mm"](0)[1], (0x03C3, 0x260E))

    def test_2600mc_duo_and_its_guide_sensor_as_read_from_the_real_camera(self):
        sdk = S.SimSdk([S.guide(0), S.duo(1)])          # the order the real SDK listed them (2026-11-26)
        g, d = sdk.cameras()
        self.assertEqual((g["name"], g["width"], g["height"], g["bins"], g["bit_depth"], g["st4"], g["cooler"]),
                         ("ZWO ASI220MM Mini", 1920, 1080, [1, 2], 12, True, False))
        self.assertEqual((d["name"], d["width"], d["height"], d["bayer"], d["st4"], d["cooler"]),
                         ("ZWO ASI2600MC Duo", 6248, 4176, "RGGB", False, True))
        sdk.open(0)
        gc = sdk.controls(0)
        self.assertEqual((gc[1]["max"], gc[5]["max"], gc[5]["default"]), (10000000, 1500, 100), "exposure, offset")
        self.assertEqual(D.ZwoAsiDriver.simulators["asi2600mcduo"](0)[1], (0x03C3, 0x2602))
        self.assertEqual(D.ZwoAsiDriver.simulators["asiguide"](0)[1], (0x03C3, 0x2209))

    def test_2600mc_pro_as_read_from_the_real_camera(self):
        sdk = S.SimSdk([S.mc(0)])
        c = sdk.cameras()[0]
        sdk.open(0)
        caps = sdk.controls(0)
        self.assertEqual((c["name"], c["bayer"], c["bins"]), ("ZWO ASI2600MC Pro", "RGGB", [1, 2, 3, 4]))
        self.assertEqual(len(caps), 18)
        self.assertEqual((caps[0]["min"], caps[0]["max"], caps[0]["default"]), (-25, 700, 200), "gain")
        self.assertEqual(D.ZwoAsiDriver.simulators["asi2600mc"](0)[1], (0x03C3, 0x260A))

    def test_never_set_controls(self):
        from zwoasi import asi
        sdk = S.SimSdk([S.duo(0)])
        sdk.open(0)
        for control in (asi.USBHUB_RESET, asi.FAN_ADJUST, asi.PWRLED_BRIGNT):
            with self.assertRaises(ValueError, msg=control):
                sdk.set(0, control, 0)
            with self.assertRaises(ValueError, msg=control):
                asi.Sdk.set(object(), 0, control, 0)       # the real wrapper refuses before reaching the DLL

    def test_probe_on_the_simulator(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
        import probe
        out = os.path.join(tempfile.mkdtemp(), "p.json")
        cam = S.mm(0)
        r = probe.main(["--out", out], sdk=S.SimSdk([cam]))
        c = r["cameras"][0]
        self.assertEqual(c["controls"]["GAIN"]["min"], -25)
        self.assertEqual(c["roi"]["width"], 6248)
        self.assertEqual(cam.exposures, [], "read-only without --dark")
        self.assertFalse(cam.is_open, "closed again")
        r = probe.main(["--dark", "--out", out], sdk=S.SimSdk([cam]))
        c = r["cameras"][0]
        self.assertEqual(len(cam.exposures), 1)
        self.assertEqual(cam.values[0], 200, "gain put back")
        self.assertEqual(cam._roi, (6248, 4176, 1, 0, 0), "frame put back")
        self.assertTrue(c["bin2_sizes"]["3124x2088"]["accepted"], "as the real 2600MM Pro takes it")
        self.assertTrue(c["bin2_sizes"]["3120x2088"]["accepted"])
        with open(out, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["cameras"][0]["serial"], cam.serial_no)


class AreaTests(unittest.TestCase):
    def test_sdk_area(self):
        self.assertEqual(D.sdk_area(0, 0, 6248, 4176, 6248, 4176), (0, 0, 6248, 4176), "full frame as it is")
        self.assertEqual(D.sdk_area(10, 11, 100, 51, 6248, 4176), (0, 10, 112, 52), "start on 16, rounded up around")
        self.assertEqual(D.sdk_area(6240, 4170, 5, 5, 6248, 4176), (6240, 4170, 8, 6), "kept inside the sensor")
        self.assertEqual(D.sdk_area(6245, 4175, 3, 1, 6248, 4176), (6240, 4174, 8, 2), "moved back to fit")
        # bins, as the real 2600MM Pro takes them (width * bin a multiple of 8): every full frame but bin 3's is whole
        self.assertEqual(D.sdk_area(0, 0, 3124, 2088, 3124, 2088, 2), (0, 0, 3124, 2088), "bin 2: as ZWO's driver")
        self.assertEqual(D.sdk_area(0, 0, 2082, 1392, 2082, 1392, 3), (0, 0, 2080, 1392), "bin 3: 2082 * 3 isn't")
        self.assertEqual(D.sdk_area(0, 0, 1562, 1044, 1562, 1044, 4), (0, 0, 1562, 1044), "bin 4")
        self.assertEqual(D.sdk_area(12, 3, 10, 10, 3124, 2088, 2), (8, 3, 16, 10), "bin 2: x on 8, any y")
        self.assertEqual(D.sdk_area(20, 3, 10, 10, 2082, 1392, 3), (16, 2, 16, 12), "bin 3: x on 16, y even")

    def test_sdk_area_matches_the_simulated_sdk(self):
        # every planned frame is taken as it is: the start isn't moved and the size isn't refused
        cam = S.SimCamera(sdk_id=0)
        cam.open()
        for b in (1, 2, 3, 4):
            sw, sh = 6248 // b, 4176 // b
            for sx, sy, nx, ny in ((0, 0, sw, sh), (1, 1, 9, 7), (37, 21, 101, 55), (sw - 3, sh - 3, 3, 3)):
                x, y, w, h = D.sdk_area(sx, sy, nx, ny, sw, sh, b)
                cam.set_roi(w, h, b, x, y)
                self.assertEqual(cam._roi, (w, h, b, x, y), (b, sx, sy, nx, ny))
                reach = sw // (8 // math.gcd(8, b)) * (8 // math.gcd(8, b))     # bin 3: 2080 of 2082`n                self.assertTrue(x <= sx and y <= sy and x + w >= min(sx + nx, reach) and y + h >= sy + ny,`n                                (b, sx, sy, nx, ny, x, y, w, h))

    def test_cut(self):
        w, h = 16, 4
        full = array.array("H", range(w * h))
        buf = bytearray(full.tobytes())
        same = D.cut(buf, 0, 0, w, h, 0, 0, w, h)
        self.assertEqual(list(same), list(full), "no copy needed")
        part = D.cut(buf, 0, 0, w, h, 3, 1, 5, 2)
        self.assertEqual(list(part), [19, 20, 21, 22, 23, 35, 36, 37, 38, 39])
        edge = D.cut(bytearray(array.array("H", range(8 * 2)).tobytes()), 0, 0, 8, 2, 0, 0, 10, 3)
        self.assertEqual(list(edge[:10]), [0, 1, 2, 3, 4, 5, 6, 7, 0, 0], "what the SDK can't deliver is 0")
        self.assertEqual(list(edge[20:]), [0] * 10)


class InstanceTests(unittest.TestCase):
    def setUp(self):
        self.saved = (D.POLL_S, D.RELOCATE_S, D.WARMUP_STEP_S)
        D.POLL_S, D.RELOCATE_S, D.WARMUP_STEP_S = 0.05, 0.1, 0.05
        self.dir = tempfile.mkdtemp()
        self.hub = FakeHub(self.dir)
        self.sim = S.small(0)
        self.sim.rate = 600.0                      # °C a minute: the cooler is quick here
        self.start()

    def start(self):
        self.driver = D.ZwoAsiDriver()
        ident = self.driver.find(None, [self.sim])[0]
        self.ctx = HubContext(self.hub, self.driver)
        self.inst = self.driver.start(self.ctx, PortInfo("USB-zwoasi-X", 0x03C3, 0x1234, "X", "ASI"), ident)
        self.base = f"http://127.0.0.1:{self.inst.local_port}"
        self.inst.settings["warmup_rate"] = 600.0    # °C a minute (the page allows up to 20): quick warm-ups here
        self.assertTrue(wait_for(self.inst.up))

    def tearDown(self):
        self.inst.stop()
        D.POLL_S, D.RELOCATE_S, D.WARMUP_STEP_S = self.saved

    def call(self, method, path, headers=None, **form):
        data = urllib.parse.urlencode(form).encode() if method in ("PUT", "POST") else None
        url = self.base + path + ("" if data is not None or not form else "?" + urllib.parse.urlencode(form))
        req = urllib.request.Request(url, data=data, method=method, headers=dict({"X-Hub-Page": "1"}, **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read(), e.headers

    def alpaca(self, method, member, **form):
        return json.loads(self.call(method, f"/api/v1/camera/0/{member}", **form)[1])

    def value(self, member):
        r = self.alpaca("GET", member)
        self.assertEqual(r["ErrorNumber"], 0, (member, r))
        return r["Value"]

    def ok(self, member, **form):
        r = self.alpaca("PUT", member, **form)
        self.assertEqual(r["ErrorNumber"], 0, (member, r))

    def connect(self):
        self.ok("connected", Connected="True")

    def expose(self, secs=0.05, light="True"):
        self.ok("startexposure", Duration=str(secs), Light=light)
        self.assertTrue(wait_for(lambda: self.value("imageready")), "frame ready")

    def control(self, **form):
        code, body, _ = self.call("POST", "/control", **dict({"override": "1"}, **form))
        return code, body.decode()

    def test_first_temperature_after_opening_is_skipped(self):
        # the real 2600MM Pro reads 0.0 °C once just after opening (the simulator does the same): never shown
        self.assertTrue(wait_for(lambda: self.inst.temperature is not None))
        self.assertEqual(self.inst.temperature, 20.0)

    def test_properties(self):
        self.assertEqual(self.alpaca("GET", "cameraxsize")["ErrorNumber"], 0x407, "not connected yet")
        self.connect()
        self.assertEqual((self.value("cameraxsize"), self.value("cameraysize")), (64, 48))
        self.assertEqual((self.value("numx"), self.value("numy"), self.value("binx")), (64, 48, 1))
        self.assertEqual(self.value("sensortype"), 2)
        self.assertEqual((self.value("bayeroffsetx"), self.value("bayeroffsety")), (0, 0))
        self.assertEqual(self.value("maxadu"), 65535)
        self.assertEqual(self.value("maxbinx"), 2)
        self.assertFalse(self.value("canasymmetricbin"))
        self.assertTrue(self.value("canabortexposure"))
        self.assertFalse(self.value("canstopexposure"))
        self.assertTrue(self.value("canpulseguide"))
        self.assertTrue(self.value("cansetccdtemperature"))
        self.assertAlmostEqual(self.value("exposuremin"), 32e-6)
        self.assertEqual((self.value("gainmin"), self.value("gainmax")), (0, 700))
        self.assertEqual(self.value("readoutmodes"), ["Normal", "High speed"])
        for m in ("gains", "offsets", "fullwellcapacity", "heatsinktemperature"):
            self.assertEqual(self.alpaca("GET", m)["ErrorNumber"], 0x400, m)
        self.assertEqual(self.value("sensorname"), "", "mandatory in ICameraV4: empty, the SDK doesn't name it")
        self.assertEqual(self.alpaca("GET", "imagearray")["ErrorNumber"], 0x40B, "no image yet")
        self.assertEqual(self.alpaca("GET", "lastexposureduration")["ErrorNumber"], 0x402)
        self.assertEqual(self.alpaca("PUT", "stopexposure")["ErrorNumber"], 0x400)
        self.assertEqual(self.alpaca("PUT", "binx", BinX="3")["ErrorNumber"], 0x401)
        self.assertEqual(self.alpaca("PUT", "gain", Gain="701")["ErrorNumber"], 0x401)
        self.ok("gain", Gain="250")
        self.assertEqual(self.value("gain"), 250)
        self.assertEqual(self.sim.values[0], 250, "sent to the camera")
        mono = S.mm(0)
        self.assertFalse(mono.info["color"])

    def test_exposure_json_and_imagebytes_agree(self):
        self.connect()
        self.expose(0.05)
        self.assertEqual(self.value("camerastate"), 0)
        self.assertEqual(self.value("percentcompleted"), 100)
        self.assertAlmostEqual(self.value("lastexposureduration"), 0.05)
        self.assertTrue(self.value("lastexposurestarttime").endswith("Z"))
        code, body, hdr = self.call("GET", "/api/v1/camera/0/imagearray", ClientTransactionID="7")
        j = json.loads(body)
        self.assertEqual((j["Type"], j["Rank"], j["ErrorNumber"], j["ClientTransactionID"]), (2, 2, 0, 7))
        img = j["Value"]
        self.assertEqual((len(img), len(img[0])), (64, 48), "[x][y]")
        code, raw, hdr = self.call("GET", "/api/v1/camera/0/imagearray", headers={"Accept": "application/imagebytes"},
                                   ClientTransactionID="8")
        self.assertEqual(hdr["Content-Type"], "application/imagebytes")
        h = struct.unpack("<11i", raw[:44])
        self.assertEqual(h[:2] + h[4:], (1, 0, 44, 2, 8, 2, 64, 48, 0))
        self.assertEqual(h[2], 8)
        data = array.array("H", raw[44:])
        self.assertEqual(len(data), 64 * 48)
        self.assertEqual(list(data[:48]), img[0], "first column first, as ImageArray")
        self.assertEqual(list(data[48 * 5:48 * 6]), img[5])

    def test_a_new_client_starts_without_the_last_ones_frame(self):
        self.connect()
        self.expose(0.05)
        self.ok("connected", Connected="False")
        self.connect()
        self.assertFalse(self.value("imageready"))
        self.assertEqual(self.alpaca("GET", "imagearray")["ErrorNumber"], 0x40B)
        self.assertEqual(self.alpaca("GET", "lastexposureduration")["ErrorNumber"], 0x402)
        self.ok("connected", Connected="True")          # already connected: nothing cleared
        self.expose(0.05)
        self.ok("connected", Connected="True")
        self.assertTrue(self.value("imageready"))

    def test_subframe_is_cut_from_the_same_place(self):
        self.connect()
        self.expose(0.05)
        full = json.loads(self.call("GET", "/api/v1/camera/0/imagearray")[1])["Value"]
        for m, v in (("startx", "StartX=3"), ("starty", "StartY=5"), ("numx", "NumX=13"), ("numy", "NumY=7")):
            k, n = v.split("=")
            self.ok(m, **{k: n})
        self.expose(0.05)
        part = json.loads(self.call("GET", "/api/v1/camera/0/imagearray")[1])["Value"]
        self.assertEqual((len(part), len(part[0])), (13, 7))
        self.assertEqual(self.sim.exposures[-1][:5], (16, 8, 1, 0, 4), "the SDK got an area it accepts around it")
        self.assertEqual(part, [col[5:12] for col in full[3:16]], "the same pixels as in the full frame")

    def test_columns_out_of_the_sdks_reach_are_sent_as_zero(self):
        # a 36-wide sensor at bin 2: 18 * 2 isn't a multiple of 8, so 16 are read (a 2600 reads all 3124: AreaTests)
        cam = S.SimCamera(name="ZWO wide", serial="W1", width=36, height=20, bins=(1, 2))
        self.inst.stop()
        self.sim = cam
        self.start()
        self.connect()
        self.ok("binx", BinX="2")
        self.ok("numx", NumX="18")
        self.ok("numy", NumY="10")
        self.expose(0.05)
        img = json.loads(self.call("GET", "/api/v1/camera/0/imagearray")[1])["Value"]
        self.assertEqual(len(img), 18)
        self.assertEqual(img[16], [0] * 10)
        self.assertEqual(img[17], [0] * 10)
        self.assertNotEqual(img[15], [0] * 10)
        self.assertIn("sent as 0", json.loads(self.call("GET", "/status.json")[1])["frame"]["edge"])

    def test_bad_area_duration_and_busy(self):
        self.connect()
        self.ok("numx", NumX="65")
        r = self.alpaca("PUT", "startexposure", Duration="0.05", Light="True")
        self.assertEqual(r["ErrorNumber"], 0x401, r)
        self.ok("numx", NumX="64")
        self.assertEqual(self.alpaca("PUT", "startexposure", Duration="-1", Light="True")["ErrorNumber"], 0x401)
        self.ok("startexposure", Duration="2", Light="False")
        self.assertEqual(self.value("camerastate"), 2)
        self.assertEqual(self.alpaca("PUT", "startexposure", Duration="1", Light="True")["ErrorNumber"], 0x40B)
        self.assertTrue(self.sim.exposures[-1][-1], "a dark: isDark")
        self.ok("abortexposure")
        self.assertEqual(self.value("camerastate"), 0)
        self.assertFalse(self.value("imageready"))
        time.sleep(0.1)
        self.ok("abortexposure")                    # nothing running: not an error

    def test_failed_exposure(self):
        self.connect()
        self.sim.fail_next = True
        self.ok("startexposure", Duration="0.05", Light="True")
        self.assertTrue(wait_for(lambda: self.value("camerastate") == 5))
        self.ok("abortexposure")
        self.assertEqual(self.value("camerastate"), 0, "abort clears the error")
        self.expose(0.05)

    def test_cooler_and_target(self):
        self.connect()
        self.ok("setccdtemperature", SetCCDTemperature="-10")
        self.ok("cooleron", CoolerOn="True")
        self.assertTrue(wait_for(lambda: self.inst.temperature is not None), "a first reading (0.0 is skipped)")
        self.assertTrue(wait_for(lambda: self.value("ccdtemperature") <= -9.5))
        self.assertGreater(self.value("coolerpower"), 50)
        self.assertEqual(self.alpaca("PUT", "setccdtemperature", SetCCDTemperature="-60")["ErrorNumber"], 0x401)
        code, text = self.control(op="target", value="-5")
        self.assertEqual(code, 409, "the client owns the cooler")
        code, text = self.control(op="warmup")
        self.assertEqual(code, 200, text)
        self.assertTrue(wait_for(lambda: not self.sim.values[COOLER_ON], 20), "warmed up, then off")
        self.assertGreaterEqual(self.sim._temp, self.sim.ambient - 2)
        self.assertGreater(self.sim.values[TARGET_TEMP], -10, "the target was raised step by step")

    def test_page_cooler_without_a_client_and_settings(self):
        self.assertEqual(self.control(op="cooler", value="on")[0], 200)
        self.assertEqual(self.control(op="target", value="-3")[0], 200)
        self.assertEqual(self.sim.values[TARGET_TEMP], -3)
        self.assertEqual(self.control(op="anti_dew", value="on")[0], 200)
        self.assertEqual(self.control(op="bandwidth", value="80")[0], 200)
        self.assertEqual(self.control(op="bandwidth", value="10")[0], 400)
        self.assertEqual(self.control(op="fan", value="on")[0], 400, "this model has no fan")
        with open(self.inst.settings_path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual((saved["anti_dew"], saved["bandwidth"]), (True, 80))
        # applied again when the camera is opened (a new process)
        self.inst.stop()
        self.sim.values[21] = 0
        self.start()
        self.assertEqual(self.sim.values[21], 1, "anti-dew heater on again")
        self.connect()
        r = self.alpaca("PUT", "action", Action="AntiDewHeater", Parameters="")
        self.assertEqual(r["Value"], "on")
        self.assertIn("USBBandwidth", self.value("supportedactions"))

    def test_stop_warms_up_first(self):
        self.control(op="target", value="-10")
        self.control(op="cooler", value="on")
        self.assertTrue(wait_for(lambda: (self.inst.cooler_power or 0) > 50))
        self.assertGreater(self.inst.stop_s, 600)
        self.inst.stop()
        self.assertFalse(self.sim.values[COOLER_ON])
        self.assertGreaterEqual(self.sim._temp, self.sim.ambient - 2, "warm before letting go")
        self.assertFalse(self.sim.is_open)
        self.start()                                 # for tearDown

    def test_warm_up_reaches_ambient_with_a_slow_cooler(self):
        # the real 2600MM Pro eases its power off slowly: a target raised at the rate alone ran ahead of the sensor,
        # the power fell to 0 % and the warm-up ended at 20 °C with ambient at 37 °C (2026-11-25). About 100 times
        # the real speeds here. Ambient 25 °C ends when the sensor stops warming; 37 °C (above the highest target,
        # 30 °C) ends when the sensor is at 30 °C.
        for ambient, ends_at in ((25.0, 24.0), (37.0, 29.5)):
            with self.subTest(ambient=ambient):
                self.inst.stop()
                self.sim = S.SimCamera(name="ZWO slow", serial=f"SLOW{ambient:.0f}", width=64, height=48,
                                       ambient=ambient, rate=800.0, slew=25.0)
                self.start()
                self.control(op="target", value="10")
                self.control(op="cooler", value="on")
                self.assertTrue(wait_for(lambda: (self.inst.temperature or 99) <= 10.5, 20))
                time.sleep(0.5)
                self.sim._temp = 8.0                     # the camera overshoots below its target
                self.assertEqual(self.control(op="warmup")[0], 200)
                lowest = [99]

                def ended():
                    lowest[0] = min(lowest[0], self.sim.values[TARGET_TEMP])
                    return self.inst.warmup is None
                self.assertTrue(wait_for(ended, 30), "the warm-up ends")
                self.assertGreaterEqual(lowest[0], 10, "never lowers the target")
                note = self.inst.warmup_note
                self.assertTrue(note.startswith("done at "), note)
                self.assertGreaterEqual(float(note.split()[2]), ends_at, note)
                self.assertFalse(self.sim.values[COOLER_ON])

    def test_dew_heater_on_the_camera_itself(self):
        # the camera's window heater stays on the camera device (the user, 2026-11-26): its Action, which NINA's
        # Device Actions and Commands plugin calls, and the page; no separate device
        devs = json.loads(self.call("GET", "/management/v1/configureddevices")[1])["Value"]
        self.assertEqual([d["DeviceType"] for d in devs], ["Camera"])
        self.connect()
        self.assertIn("AntiDewHeater", self.value("supportedactions"))
        self.assertTrue(wait_for(lambda: self.inst.heater is not None))
        act = lambda p="": self.alpaca("PUT", "action", Action="AntiDewHeater", Parameters=p)  # noqa: E731
        self.assertEqual(act()["Value"], "off", "empty: read from the camera")
        self.assertEqual(act("on")["Value"], "on")
        self.assertEqual((self.sim.values[21], self.inst.heater), (1, True), "sent, and shown at once")
        self.assertIs(self.inst.settings["anti_dew"], True, "kept for the next opening")
        code, text = self.control(op="heater", value="off")
        self.assertEqual((code, self.sim.values[21]), (200, 0), text)
        self.assertEqual(act()["Value"], "off", "the page and the Action are one setting")
        self.assertEqual(act("warm")["ErrorNumber"], 0x401)
        self.assertEqual(act("TRUE")["Value"], "on")

    def test_no_heater(self):
        self.inst.stop()
        self.sim = S.guide(0)
        self.start()
        self.connect()
        self.assertNotIn("AntiDewHeater", self.value("supportedactions"))
        self.assertEqual(self.control(op="heater", value="on")[0], 409)

    def test_offset_50_at_opening(self):
        self.inst.stop()
        self.sim = S.mm(0)                         # ZWO's SDK starts the 2600MM at offset 1
        self.sim.custom_id = "Rig2MM"
        self.start()
        self.assertEqual((self.sim.values[5], self.inst.offset), (50, 50))
        self.assertEqual(self.inst.ident.get("alias"), "Rig2MM", "ZWO's custom ID, read only")
        self.assertEqual(self.control(op="offset", value="30")[0], 200)
        self.assertEqual((self.sim.values[5], self.inst.settings["offset"]), (30, 30))
        self.assertEqual(self.control(op="offset", value="241")[0], 400)
        self.connect()
        self.ok("offset", Offset="10")                 # a client sets its own
        self.assertEqual(self.control(op="offset", value="40")[0], 200)
        self.assertEqual(self.sim.values[5], 10, "kept for next time, not sent while a client is connected")
        self.inst.stop()
        self.start()                                   # opened again: the saved offset
        self.assertEqual(self.sim.values[5], 40)

    def test_pulse_guide(self):
        self.connect()
        self.ok("pulseguide", Direction="2", Duration="100")
        self.assertTrue(self.value("ispulseguiding"))
        self.assertTrue(wait_for(lambda: not self.value("ispulseguiding")))
        self.assertEqual([(d, w) for d, w, _ in self.sim.pulses], [(2, "on"), (2, "off")])
        on, off = self.sim.pulses[0][2], self.sim.pulses[1][2]
        self.assertAlmostEqual(off - on, 0.1, delta=0.06)
        self.assertEqual(self.alpaca("PUT", "pulseguide", Direction="4", Duration="10")["ErrorNumber"], 0x401)
        self.ok("pulseguide", Direction="0", Duration="5000")
        self.inst.stop()                             # every direction off at the stop
        self.assertIn((0, "off"), [(d, w) for d, w, _ in self.sim.pulses[2:]])
        self.start()

    def test_unplug_during_exposure_and_back(self):
        self.connect()
        self.ok("startexposure", Duration="1", Light="True")
        self.sim.unplug()
        self.assertTrue(wait_for(lambda: self.inst.id is None, 5))
        self.assertEqual(self.alpaca("GET", "camerastate")["ErrorNumber"], 0x500)
        self.sim.plug()
        self.assertTrue(wait_for(lambda: self.inst.up(), 5), "back by itself")
        self.ok("abortexposure")
        self.expose(0.05)

    def test_duo_unplugged_while_cooled_comes_back_with_the_cooler_reported_off(self):
        # the user's decision (2026-11-26): after a replug the driver reports the cooler as the camera has it and
        # doesn't turn it back on; the client sees CoolerOn false and decides. USBHUB_RESET etc. are never touched.
        from zwoasi.asi import FAN_ADJUST, PWRLED_BRIGNT, USBHUB_RESET
        self.inst.stop()
        self.sim = S.duo(0)
        self.sim.rate, self.sim.slew = 600.0, None
        self.start()
        self.connect()
        self.ok("setccdtemperature", SetCCDTemperature="10")
        self.ok("cooleron", CoolerOn="True")
        self.assertTrue(wait_for(lambda: self.value("cooleron")))
        self.sim.unplug()
        self.assertTrue(wait_for(lambda: self.inst.id is None, 5))
        self.sim.plug()
        self.assertTrue(wait_for(lambda: self.inst.up(), 5), "back by itself")
        self.assertTrue(wait_for(lambda: self.value("cooleron") is False, 5), "reported as the camera has it")
        self.assertEqual(self.sim.values[COOLER_ON], 0, "not turned back on")
        self.expose(0.05)
        self.assertEqual((self.sim.values[USBHUB_RESET], self.sim.values[FAN_ADJUST], self.sim.values[PWRLED_BRIGNT]),
                         (1, 255, 255))

    def test_recool_after_a_replug_when_the_setting_is_on(self):
        from zwoasi.asi import TARGET_TEMP as TT
        self.inst.stop()
        self.sim = S.duo(0)
        self.sim.rate, self.sim.slew = 600.0, None
        self.start()
        self.assertFalse(self.inst.settings["recool"], "off unless the user turns it on")
        self.assertIn("RecoolAfterReplug", self.value("supportedactions"))
        self.connect()
        self.assertEqual(self.value_of_action("RecoolAfterReplug"), "off")
        self.assertEqual(self.value_of_action("RecoolAfterReplug", "on"), "on")
        self.ok("setccdtemperature", SetCCDTemperature="5")
        self.ok("cooleron", CoolerOn="True")
        self.assertTrue(wait_for(lambda: self.inst.target == 5 and self.inst.cooler_on))
        self.sim.unplug()
        self.assertTrue(wait_for(lambda: self.inst.id is None, 5))
        self.sim.plug()
        self.assertTrue(wait_for(lambda: self.inst.up(), 5), "back by itself")
        self.assertTrue(wait_for(lambda: self.sim.values[COOLER_ON] == 1, 5), "cooler back on")
        self.assertEqual(self.sim.values[TT], 5, "to the target it held")
        self.assertTrue(wait_for(lambda: self.value("cooleron") is True, 5))
        # a warm-up running when the camera is lost isn't turned back into cooling
        self.inst.start_warmup("test")
        self.sim.unplug()
        self.assertTrue(wait_for(lambda: self.inst.id is None, 5))
        self.sim.plug()
        self.assertTrue(wait_for(lambda: self.inst.up(), 5))
        time.sleep(0.3)
        self.assertEqual(self.sim.values[COOLER_ON], 0)
        self.assertEqual(self.control(op="recool", value="off")[0], 200)
        self.assertFalse(self.inst.settings["recool"])

    def test_recool_needs_a_cooler(self):
        self.inst.stop()
        self.sim = S.guide(0)
        self.start()
        self.assertNotIn("RecoolAfterReplug", self.value("supportedactions"))
        self.assertEqual(self.control(op="recool", value="on")[0], 400)

    def value_of_action(self, name, parameters=""):
        return self.value_put("action", Action=name, Parameters=parameters)

    def value_put(self, member, **form):
        r = self.alpaca("PUT", member, **form)
        self.assertEqual(r["ErrorNumber"], 0, (member, r))
        return r["Value"]

    def test_full_size_frame_is_quick(self):
        self.inst.stop()
        self.sim = S.mc(0)
        self.start()
        self.connect()
        self.sim.values[EXPOSURE] = 32
        t = time.monotonic()
        self.expose(0.001)
        took = time.monotonic() - t
        code, raw, hdr = self.call("GET", "/api/v1/camera/0/imagearray", headers={"Accept": "application/imagebytes"})
        self.assertEqual(len(raw), 44 + 6248 * 4176 * 2)
        self.assertLess(took, 10)


if __name__ == "__main__":
    unittest.main()
