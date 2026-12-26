"""The Pegasus power boxes' own tests: their protocols, finding them on a shared chip, and each model's Alpaca devices
and page on its simulator."""
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(HERE))))

from hub.api import HubContext  # noqa: E402
from hub.ports import PortInfo  # noqa: E402
from pegasus import models as M  # noqa: E402
from pegasus import sim as S  # noqa: E402
from pegasus.driver import PegasusDriver, PegasusV3Driver  # noqa: E402
from pegasus.link import probe  # noqa: E402

QUESTIONS = {"P#", "PV", "PA", "PC", "PS", "DA", "VR", "UA", "AJ", "PD", "IS", "ES", "PNL", "UNL", "DNL"}


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class AnswerTests(unittest.TestCase):
    """The examples in Pegasus' own tables (with their misprints put right)."""

    def test_pocket_powerbox(self):
        r = M.PocketPowerbox("1.1").read("PA", "PPB:12.2:65:22.2:45:17.2:1:0:120:255:1")
        self.assertEqual((r["volts"], r["amps"], r["temp"], r["hum"], r["dewpoint"]), (12.2, 1.0, 22.2, 45, 17.2))
        self.assertEqual((r["power1"], r["dslr"], r["dew1"], r["dew2"], r["auto"]), (1, 0, 47, 100, 1))

    def test_advance(self):
        m = M.PocketPowerboxAdvance("2.5")
        r = m.read("PA", "PPBA:12.2:130:22.2:45:17.2:1:1:120:130:1:0:9")
        self.assertEqual((r["amps_pa"], r["adj"], r["adj_v"], r["fault"], r["auto"]), (2.0, 1, 9, 0, 1))
        self.assertEqual(m.read("PC", "PC:2.10:1.50:0.35:0.25:123456"),
                         {"amps": 2.1, "amps_12v": 1.5, "amps_dew1": 0.35, "amps_dew2": 0.25})
        self.assertEqual(m.read("PS", "PS:1.2:3.4:40.5:123456"), {"avg": 1.2, "ah": 3.4, "wh": 40.5})
        self.assertIsNone(m.read("PA", "PPBA:12.2:130:22.2:45:17.2:1:1:120:130:1"), "too short")

    def test_advance_firmware_2_11_1(self):
        """The formats in the firmware read out of a gen 1 box."""
        m = M.PocketPowerboxAdvance("2.11.1")
        self.assertTrue(m.is_answer("PV", "2.11.1"))
        self.assertEqual(m.adjustables[0].choices, (3, 5, 7, 8, 9, 12))
        r = m.read("PA", "PPBA:12.6:104:12.4:71:7.3:1:0:0:0:0:1:5")
        self.assertEqual((r["volts"], r["amps_pa"], r["hum"], r["power1"], r["adj"], r["fault"], r["adj_v"]),
                         (12.6, 1.6, 71, 1, 0, 1, 5))
        self.assertIsNone(m.read("PA", "PPBA:12.6:104:0.0:0:0.0:1:0:0:0:0:0:5")["temp"], "no sensor plugged in")
        self.assertEqual(m.read("PC", "PC:1.6:1.6:0.0:0.0:123456")["amps_12v"], 1.6)
        self.assertFalse(m.is_answer("PC", ">>"), "its answer to a command it doesn't know")

    def test_7_volts_only_from_firmware_2_9(self):
        for fw, want in (("2.5", False), ("", False), ("2.9.1", True), ("2.10", True)):
            self.assertEqual(7 in M.PocketPowerboxAdvance(fw).adjustables[0].choices, want, fw)

    def test_ultimate_v1(self):
        r = M.UltimatePowerbox("1.4").read("PA", "UPB:12.2:0.4:5:23.2:59:14.7:1010:0:0:255:0:0:0:0:0:0:001010:0")
        self.assertEqual([r[f"power{i}"] for i in (1, 2, 3, 4)], [1, 0, 1, 0])
        self.assertEqual((r["usb1"], r["dew2"], r["auto"]), (1, 100, 0), "USB: 0 is on")
        self.assertEqual((r["fault"], r["fault_at"]), (1, "Power 3, Dew heater A".replace("A", "1")))
        self.assertEqual(M.UltimatePowerbox().read("PC", "0.40:0.00:0.03:26969")["wh"], 0.03)

    def test_ultimate_v2(self):
        m = M.UltimatePowerbox2("2.4")
        for head in ("UPB", "UPB2"):       # Pegasus' example and its explanation differ
            r = m.read("PA", head + ":12.2:0.4:5:23.2:59:14.7:1111:101111:0:0:153:0:0:0:0:0:0:0:0000000:6")
            self.assertEqual((r["usb2"], r["dew3"], r["auto1"], r["auto2"], r["auto3"]), (0, 60, 1, 0, 1))
        self.assertEqual(m.read("PS", "PS:1111:8"), {"adj_v": 8})

    def test_ultimate_v3(self):
        m = M.UltimatePowerbox3("1.4")
        r = m.read("PA", "PA:100:0:34:0:0:0:43:0:0:1:0:1")
        self.assertEqual((r["power3"], r["dew1"], r["buck"], r["boost"], r["relay"]), (1, 43, 1, 0, 1))
        self.assertEqual(m.read("AJ", "AJ:5:1:19:0"), {"buck_v": 5, "boost_v": 19})
        for line in ("PD:101", "PDS:101", "PD:1:0:1"):
            self.assertEqual(m.read("PD", line), {"auto1": 1, "auto2": 0, "auto3": 1}, line)
        for line in ("IS:0:0:0:1:0:0", "IS:0:0:0:1.2:0:0:000100"):      # before and from firmware 1.4
            self.assertEqual(m.read("IS", line), {"fault": 1, "fault_at": "Power 4"}, line)
        self.assertEqual(m.read_names("PNL", "PLN:Camera, Mount,,,,")["power2"], "Mount")
        self.assertIsNone(m.read_names("UNL", "ULN:a,b,c"), "the dew list isn't the USB list")

    def test_no_climate_sensor(self):
        for t, rh in (("0.0", "0"), ("nan", "nan"), ("-127", "50"), ("", "")):
            r = M.PocketPowerboxAdvance().read("PA", f"PPBA:12.2:130:{t}:{rh}:0:1:1:0:0:0:0:9")
            self.assertEqual((r["volts"], r["temp"], r["hum"], r["dewpoint"]), (12.2, None, None, None))

    def test_every_percent_survives_the_0_to_255_scale(self):
        self.assertEqual([M.pct(M.duty(p)) for p in range(101)], list(range(101)))

    def test_what_is_never_sent(self):
        every = ("PF", "PQ", "PZ:0", "PE:0000", "US:000000", "EE", "EF", "PD:255", "DA:210", "PL:0", "DS:1", "P1:50",
                 "P9:1", "P1:1\nPF", "AL", "PCUR:6000", "")
        for m in M.MODELS.values():
            for cmd in every + (() if m is M.PocketPowerboxAdvance else ("PD:50", "PD:210", "DA")):
                with self.assertRaises(ValueError, msg=f"{m.id} {cmd!r}"):
                    m.encode(cmd)
        for m, cmds in ((M.PocketPowerbox, ("P2:5", "P3:256", "PC", "PS")), (M.PocketPowerboxAdvance, ("P2:2", "P2:24", "P5:0", "PD:2")),
                        (M.UltimatePowerbox, ("P8:5", "U1:0", "P7:0", "PD:2")), (M.UltimatePowerbox2, ("P8:0", "P8:2", "P8:13", "PU:0")),
                        (M.UltimatePowerbox3, ("PS", "US", "D1:101", "PJ:2", "PJ:13", "PB:5", "PB:25"))):
            for cmd in cmds:
                with self.assertRaises(ValueError, msg=f"{m.id} {cmd}"):
                    m.encode(cmd)

    def test_every_setting_has_a_command_its_model_may_send(self):
        for m in M.MODELS.values():
            box = m("9.9")
            for it in box.items:
                for v in ((0, it.max) if it.writable else ()):
                    box.encode(box.command(it.key, v, {})[0])
            for a in box.adjustables:
                for v in a.choices:
                    box.encode(box.command(a.key, v, {})[0])


class ProbeTests(unittest.TestCase):
    def test_each_model(self):
        for name, sim, drv in (("ppb", S.SimPPB(), PegasusDriver), ("ppba", S.SimPPBA(fw="2.5"), PegasusDriver),
                               ("upb", S.SimUPB(), PegasusDriver), ("upb2", S.SimUPB2(), PegasusDriver),
                               ("upb3", S.SimUPB3(serial="35AC34FC"), PegasusV3Driver)):
            got = drv().probe(sim.opener(None, drv.probe_baud))
            self.assertEqual((got["model"], got["firmware"]), (name, sim.fw))
            self.assertEqual(sim.received, ["P#", "PV"], "only questions")
            if name == "upb3":
                self.assertEqual((got["serial"], got["revision"]), ("35AC34FC", "A"))

    def test_after_other_drivers_asked_at_their_own_speed(self):
        """The hub asks for a NiteCrawler and an Optec first. "PF" is a Pegasus box's reboot command, but at another
        speed it only leaves noise, and the box is still found."""
        sim = S.SimPPBA()
        sim.opener(None, 57600).write(b"PF#")
        sim.opener(None, 115200).write(b"<F1HELLO>")
        port = sim.opener(None, PegasusDriver.probe_baud)
        self.assertEqual(PegasusDriver().probe(port)["model"], "ppba")
        self.assertEqual(port.baudrate, 9600, "changed on the open port")
        self.assertEqual(sim.reboots, 0)
        port.write(b"PF#\n")
        self.assertEqual(sim.reboots, 1, "at its own speed it would: only the first two characters count")

    def test_not_a_known_box(self):
        sim = S.SimPPBA()
        sim.identity = "SPB_OK"           # Pegasus publishes no table for the Saddle Powerbox
        self.assertIsNone(probe(sim.opener(), M.NINE_SIX))
        sim.silent = True
        t = time.monotonic()
        self.assertIsNone(probe(sim.opener(), M.NINE_SIX))
        self.assertLess(time.monotonic() - t, 4, "well within the hub's limit for a probe")

    def test_asked_last_on_the_shared_chip_and_leaves_its_lines_alone(self):
        self.assertGreater(PegasusDriver.probe_priority, 100)
        self.assertEqual(PegasusDriver.probe_baud, 57600, "the NiteCrawler's: no extra listen, its port opened once")
        self.assertFalse(PegasusDriver.lines)
        self.assertFalse(PegasusDriver.usb_ids & PegasusV3Driver.usb_ids)


class FakeHub:
    def __init__(self, folder, sim):
        self.config_dir, self.simulated, self.sim = folder, True, sim
        self.use_standalone_settings = False
        self.settings = type("S", (), {"primary": {}})()

    def public_urls(self):
        return []

    def is_local(self, ip):
        return True

    def opener_for(self, port, baud):
        return lambda device: self.sim.opener(device, baud)

    def free_number(self, key):
        return 0


class Running(unittest.TestCase):
    """A box running on its simulator, and calls to it. The tests below are the ones every model must pass."""
    driver = PegasusDriver

    def make_sim(self):
        raise NotImplementedError

    def setUp(self):
        self.sim = self.make_sim()
        d = self.driver()
        ident = d.probe(self.sim.opener(None, d.probe_baud))
        self.inst = d.start(HubContext(FakeHub(tempfile.mkdtemp(), self.sim), d),
                            PortInfo("SIM1", 0x0403, 0x6015, "FT1", "sim"), ident)
        self.addCleanup(self.inst.stop)
        self.now, self.key = self.inst.link.now, self.inst.box.by_key
        self.assertTrue(wait_for(lambda: self.inst.up() and self.inst.link.stats["polls"] >= 1))
        self.base = f"http://127.0.0.1:{self.inst.local_port}"

    def call(self, method, path, **form):
        data = urllib.parse.urlencode(form).encode() if method != "GET" else None
        url = self.base + path + ("?" + urllib.parse.urlencode(form) if method == "GET" and form else "")
        req = urllib.request.Request(url, data=data, method=method, headers={"X-Hub-Page": "1"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()

    def alpaca(self, method, member, dev="switch", **form):
        code, body = self.call(method, f"/api/v1/{dev}/0/{member}", **form)
        self.assertEqual(code, 200, body)
        return json.loads(body)

    def connect(self, dev="switch"):
        self.assertEqual(self.alpaca("PUT", "connected", dev, Connected="True")["ErrorNumber"], 0)

    def value(self, key):
        return self.alpaca("GET", "getswitchvalue", Id=self.key[key])["Value"]

    def put(self, key, v):
        return self.alpaca("PUT", "setswitchvalue", Id=self.key[key], Value=v)

    def page(self, op, key, value, **kw):
        return self.call("POST", "/control", op=op, key=key, value=value, **kw)


class EveryModel:
    def test_starting_and_stopping_changes_nothing(self):
        self.inst.stop()
        self.assertEqual(set(self.sim.received) - QUESTIONS, set())

    def test_every_switch_to_both_ends(self):
        self.connect()
        volts = {a.key: self.now[a.key] for a in self.inst.model.adjustables}
        self.assertEqual(self.alpaca("GET", "maxswitch")["Value"], len(self.inst.box.items))
        for i, it in enumerate(self.inst.box.items):
            with self.subTest(switch=it.key):
                self.assertEqual(self.alpaca("GET", "canwrite", Id=i)["Value"], it.writable)
                self.assertEqual(self.alpaca("GET", "getswitchvalue", Id=i)["ErrorNumber"], 0)
                if not it.writable:
                    self.assertEqual(self.alpaca("PUT", "setswitch", Id=i, State="True")["ErrorNumber"], 0x400)
                    continue
                for on, v in (("True", it.max), ("False", 0)):
                    r = self.alpaca("PUT", "setswitch", Id=i, State=on)
                    self.assertEqual(r["ErrorNumber"], 0, r["ErrorMessage"])
                    self.assertEqual(self.alpaca("GET", "getswitchvalue", Id=i)["Value"], v)
                self.assertEqual(self.put(it.key, it.max + 1)["ErrorNumber"], 0x401)
        self.assertEqual({k: self.now[k] for k in volts}, volts, "no imaging program changed a voltage")

    def test_dew_level_turns_automatic_off(self):
        self.connect()
        auto = self.inst.model.auto_of("dew2")
        self.assertEqual(self.put(auto, 1)["ErrorNumber"], 0)
        self.assertTrue(wait_for(lambda: self.value("dew2") == 42), "the box's own choice, at the next poll")
        self.assertEqual(self.put("dew2", 30)["ErrorNumber"], 0)
        self.assertEqual((self.value("dew2"), self.value(auto)), (30, 0))

    def test_a_change_the_box_does_not_make_is_an_error(self):
        self.connect()
        self.sim.deaf = True
        r = self.put("power1", 0)
        self.assertEqual(r["ErrorNumber"], 0x500)
        self.assertIn("didn't take", r["ErrorMessage"])

    def test_sensors(self):
        oc = "observingconditions"
        self.assertEqual(self.alpaca("GET", "temperature", oc)["ErrorNumber"], 0x407)
        self.connect(oc)
        self.assertTrue(wait_for(lambda: self.now.get("temp")))
        self.assertEqual([self.alpaca("GET", m, oc)["Value"] for m in ("temperature", "humidity", "dewpoint")],
                         [12.4, 71.0, 6.6])
        self.assertEqual(self.alpaca("GET", "pressure", oc)["ErrorNumber"], 0x400)

    def test_automatic_dew_without_a_sensor_is_warned_about(self):
        def blind():
            return json.loads(self.call("GET", "/status.json")[1])["blind_dew"]
        auto = self.inst.model.auto_of("dew1")
        self.connect()
        self.assertEqual(self.put(auto, 1)["ErrorNumber"], 0)
        self.assertEqual(blind(), [], "with its sensor")
        self.sim.climate = (0.0, 0.0)
        self.assertTrue(wait_for(lambda: [self.inst.box.label(self.inst.box.items[self.key["dew1"]]), 82] in blind()))
        self.assertEqual(self.put(auto, 0)["ErrorNumber"], 0)
        self.assertEqual(blind(), [], "nothing under automatic control")

    def test_page_and_its_lock(self):
        code, page = self.call("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("Dew heaters", page)
        s = json.loads(self.call("GET", "/status.json")[1])
        self.assertEqual((s["up"], s["firmware"], len(s["items"])), (True, self.sim.fw, len(self.inst.box.items)))
        self.connect()
        self.assertEqual(self.page("set", "power1", 0)[0], 409)
        self.assertEqual(self.now["power1"], 1)
        self.assertEqual(self.page("set", "power1", 0, override=1)[0], 200)
        self.assertEqual(self.now["power1"], 0)


class AdvanceTests(EveryModel, Running):
    def make_sim(self):
        return S.SimPPBA(fw="2.5")

    def test_voltage_only_from_the_page_and_only_while_off(self):
        self.assertEqual(self.page("volts", "adj_v", 9)[0], 200)
        self.assertEqual((self.sim.adj_v, self.sim.adj), (9, False))
        for bad in (0, 1, 2, 7, 13, 5.5, "nan", ""):
            self.assertEqual(self.page("volts", "adj_v", bad)[0], 400, bad)
        self.assertEqual(self.page("set", "adj", 1)[0], 200)
        code, msg = self.page("volts", "adj_v", 12)
        self.assertEqual(code, 400)
        self.assertIn("off", msg)
        self.assertEqual((self.sim.adj_v, self.sim.adj), (9, True))

    def test_a_box_that_switches_on_with_its_voltage_is_switched_off_again(self):
        change = self.sim.change

        def on_too(name, n, v):
            if (name, n) == ("P", 2) and v > 1:
                self.sim.adj = True
            return change(name, n, v)
        self.sim.change = on_too
        self.assertEqual(self.page("volts", "adj_v", 12)[0], 200)
        self.assertEqual((self.sim.adj_v, self.sim.adj), (12, False))

    def test_no_dew_maximum_before_firmware_2_9(self):
        """Its table sets it with DA, so the box must not even be asked with it."""
        self.assertEqual(self.page("dewmax", "dew_max", 40)[0], 400)
        self.assertTrue(wait_for(lambda: self.inst.link.stats["polls"] >= 4))
        self.assertFalse([c for c in self.sim.received if c.startswith("DA") or c.startswith("PD")])
        self.assertFalse(M.PocketPowerboxMicro("2.11").has_dew_max, "nor a Micro of any firmware")

    def test_power_warning(self):
        self.connect()
        self.sim.warn = True
        self.assertTrue(wait_for(lambda: self.now["fault"]))
        self.assertEqual(self.value("fault"), 1)
        self.assertEqual(self.inst.summary()["state"], "warn")

    def test_silent_box_and_back(self):
        self.connect()
        self.sim.silent = True
        self.inst.link._up_t = time.monotonic() - 60
        self.assertEqual(self.put("power1", 0)["ErrorNumber"], 0x500)
        self.assertTrue(self.sim.quad)
        self.assertEqual(self.inst.summary()["state"], "bad")
        self.sim.silent = False
        self.assertTrue(wait_for(self.inst.up, 15), "back by itself")


class Advance2111Tests(EveryModel, Running):
    """As the firmware read out of a gen 1 box."""

    def make_sim(self):
        return S.SimPPBA(fw="2.11.1")

    def test_dew_maximum(self):
        self.assertTrue(wait_for(lambda: self.now.get("dew_max") == 82), "the default, 210 of 255")
        self.assertEqual(self.page("dewmax", "dew_max", 40)[0], 200)
        self.assertEqual((self.sim.dew_max, self.now["dew_max"], self.sim.auto), (102, 40, False), "switches nothing")
        for bad in (0, 101, 40.5, -1, "nan", ""):
            self.assertEqual(self.page("dewmax", "dew_max", bad)[0], 400, bad)
        self.assertEqual(self.page("dewmax", "dew_max", 100)[0], 200)
        self.assertEqual((self.sim.dew_max, self.now["dew_max"]), (254, 100))
        self.connect()
        self.assertEqual(self.page("dewmax", "dew_max", 50)[0], 409, "locked while a client is connected")
        self.assertEqual(self.sim.dew_max, 254)

    def test_seven_volts_and_still_off(self):
        self.assertEqual(self.page("volts", "adj_v", 7)[0], 200)
        self.assertEqual((self.sim.adj_v, self.sim.adj), (7, False))

    def test_a_dew_heater_set_under_automatic_control(self):
        self.connect()
        self.sim.auto = True
        self.assertTrue(wait_for(lambda: self.now["auto"]))
        self.assertEqual(self.put("dew1", 40)["ErrorNumber"], 0)
        self.assertEqual((self.sim.auto, self.sim.dew[0]), (False, M.duty(40)))

    def test_automatic_off_leaves_the_heaters_at_its_last_level(self):
        """As the real box, and as Pegasus' Unity leaves it: PD:0 and nothing else is sent."""
        self.connect()
        self.assertEqual(self.put("auto", 1)["ErrorNumber"], 0)
        self.assertTrue(wait_for(lambda: self.now["dew1"] and self.now["dew2"]))
        level = self.now["dew1"]
        self.sim.received.clear()
        self.assertEqual(self.put("auto", 0)["ErrorNumber"], 0)
        self.assertEqual([self.now[k] for k in ("auto", "dew1", "dew2")], [0, level, level])
        self.assertEqual(set(self.sim.received) - QUESTIONS, {"PD:0"})
        self.assertEqual(self.put("dew1", 0)["ErrorNumber"], 0)
        self.assertEqual((self.now["dew1"], self.now["dew2"]), (0, level))

    def test_switching_the_outputs_on_clears_the_warning(self):
        self.connect()
        self.sim.warn, self.sim.quad = True, False
        self.assertTrue(wait_for(lambda: self.now["fault"]))
        self.assertEqual(self.put("power1", 1)["ErrorNumber"], 0)
        self.assertEqual((self.now["power1"], self.now["fault"]), (1, 0))


class OldAdvanceTests(Running):
    """Firmware without the PC and PS questions: the current comes from PA."""

    def make_sim(self):
        return S.SimPPBA(fw="2.0", metrics=False)

    def test_current_and_link(self):
        self.connect()
        self.assertEqual(self.value("amps"), 1.6)
        self.assertEqual(self.alpaca("GET", "getswitchvalue", Id=self.key["amps_dew1"])["ErrorNumber"], 0x402)
        time.sleep(4)
        self.assertTrue(self.inst.up())
        self.assertEqual(self.inst.link.stats["opens"], 1, "an unknown question doesn't drop the link")


class PocketTests(EveryModel, Running):
    def make_sim(self):
        return S.SimPPB()


class UltimateTests(EveryModel, Running):
    def make_sim(self):
        return S.SimUPB()


class Ultimate2Tests(EveryModel, Running):
    def make_sim(self):
        return S.SimUPB2()

    def test_automatic_dew_per_heater(self):
        self.connect()
        for key, v, want in (("auto1", 1, 2), ("auto3", 1, 6), ("auto2", 1, 1), ("auto1", 0, 7), ("auto3", 0, 3), ("auto2", 0, 0)):
            self.assertEqual(self.put(key, v)["ErrorNumber"], 0)
            self.assertEqual(self.sim.auto, want, key)

    def test_voltage_of_the_output_that_is_always_on(self):
        self.assertEqual(self.page("volts", "adj_v", 5)[0], 200)
        self.assertEqual(self.sim.adj_v, 5)
        self.assertNotIn("adj", self.key)


class Ultimate3Tests(EveryModel, Running):
    driver = PegasusV3Driver

    def make_sim(self):
        return S.SimUPB3()

    def test_voltages(self):
        self.assertEqual(self.page("volts", "boost_v", 12)[0], 200)
        self.assertEqual(self.sim.boost, [12, False])
        self.assertEqual(self.page("set", "boost", 1)[0], 200)
        self.assertEqual(self.page("volts", "boost_v", 24)[0], 400)
        self.assertEqual(self.sim.boost, [12, True])

    def test_names_from_the_box(self):
        self.connect()
        self.assertTrue(wait_for(lambda: self.inst.link.names.get("dew1")))
        self.assertEqual(self.alpaca("GET", "getswitchname", Id=0)["Value"], "Power 1: Camera")
        self.assertEqual(self.alpaca("GET", "getswitchname", Id=2)["Value"], "Power 3")


class OldUltimate3Tests(Ultimate3Tests):
    def make_sim(self):
        return S.SimUPB3(fw="1.3")


if __name__ == "__main__":
    unittest.main()
