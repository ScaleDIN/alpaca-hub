"""The hub's "usb" transport (REFACTOR.md "Devices that aren't a serial port"): a driver is asked for its units only
while a device of its vendor is plugged in, each unit gets its own device and tab, and a unit gone for GONE_S is
dropped. The hub never opens a USB device itself."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from hub import host as H  # noqa: E402
from hub.__main__ import simulated_ports  # noqa: E402
from hub.api import Driver, Instance  # noqa: E402
from hub.usbdevs import UsbDevice, parse_instance  # noqa: E402


class PidByNameTest(unittest.TestCase):
    def test_the_device_whose_description_starts_with_the_units_name(self):
        # ZWO's camera SDK reports no PID: the 2600MM was labelled with the EFW's 03C3:1F01 (2026-11-25)
        mine = [UsbDevice(0x03C3, 0x1F01, "USB\\VID_03C3&PID_1F01\\1", "USB Input Device"),
                UsbDevice(0x03C3, 0x260E, "USB\\VID_03C3&PID_260E\\2", "ZWO ASI2600MM Pro Camera")]
        self.assertEqual(H._usb_pid_by_name(mine, {"name": "ZWO ASI2600MM Pro"}), 0x260E)
        self.assertEqual(H._usb_pid_by_name(mine, {"name": "zwo asi2600mm pro "}), 0x260E)
        self.assertEqual(H._usb_pid_by_name(mine, {"name": "ZWO ASI120MM Mini"}), 0x1F01, "else the first")
        self.assertEqual(H._usb_pid_by_name(mine, {}), 0x1F01)


class FakeUsbDriver(Driver):
    key, title, transport = "fakeusb", "Fake USB", "usb"
    usb_vendors = frozenset({0x03C3})

    def __init__(self):
        self.units = [{"serial": "A1", "name": "Fake"}]
        self.finds = []
        self.started = []

    def find(self, ctx, sims):
        self.finds.append(sims)
        return list(self.units)

    def start(self, ctx, port, ident):
        n = ctx.unit_number()
        inst = Instance(self, port, ident, self.key if n == 0 else f"{self.key}-{n + 1}", "Fake")
        inst.local_port = 1
        self.started.append(port)
        return inst


class UsbTransportTests(unittest.TestCase):
    def setUp(self):
        self.usb = []
        self.drv = FakeUsbDriver()
        self.hub = H.Hub([self.drv], config_dir=tempfile.mkdtemp(), bind="127.0.0.1", http_port=0,
                         port_lister=lambda: [], usb_lister=lambda: list(self.usb), simulated=True)

    def test_asked_only_while_its_vendor_is_plugged_in(self):
        self.usb = [UsbDevice(0x1A86, 0x7523, "USB\\VID_1A86&PID_7523\\1")]       # someone else's device
        self.hub.scan_once()
        self.assertEqual(self.drv.finds, [])
        self.assertEqual(self.hub.instances, {})
        self.usb.append(UsbDevice(0x03C3, 0x1F10, "USB\\VID_03C3&PID_1F10\\X"))
        self.hub.scan_once()
        self.assertEqual(len(self.drv.finds), 1)
        self.assertEqual(list(self.hub.instances), ["fakeusb"])
        port = self.drv.started[0]
        self.assertEqual(port.device, "USB-fakeusb-A1")
        self.assertEqual((port.vid, port.pid, port.serial), (0x03C3, 0x1F10, "A1"))
        self.assertEqual(self.hub.ports_seen, {}, "not a serial port: not in Overview's port list")
        self.assertEqual(self.drv.finds[0], [], "a simulated hub never lets a driver use its real SDK")

    def test_each_unit_once_and_a_second_unit_gets_its_own_tab(self):
        self.usb = [UsbDevice(0x03C3, 0x1F10, "X")]
        self.hub.scan_once()
        self.hub.scan_once()
        self.assertEqual(len(self.drv.started), 1, "a running unit isn't started again")
        self.drv.units.append({"serial": "B2", "name": "Fake"})
        self.hub.scan_once()
        self.assertEqual(sorted(self.hub.instances), ["fakeusb", "fakeusb-2"])

    def test_a_unit_gone_for_a_while_is_dropped(self):
        saved = H.GONE_S
        H.GONE_S = 0.0
        try:
            self.usb = [UsbDevice(0x03C3, 0x1F10, "X")]
            self.hub.scan_once()
            self.assertIn("fakeusb", self.hub.instances)
            self.drv.units = []
            self.hub.scan_once()
            self.assertEqual(self.hub.instances, {})
        finally:
            H.GONE_S = saved

    def test_unplugged_vendor_device_drops_its_units_after_gone(self):
        saved = H.GONE_S
        H.GONE_S = 3600.0
        try:
            self.usb = [UsbDevice(0x03C3, 0x1F10, "X")]
            self.hub.scan_once()
            self.usb = []
            self.hub.scan_once()
            self.assertIn("fakeusb", self.hub.instances, "kept for GONE_S, as a serial device's port is")
            self.assertIn("fakeusb", self.hub._missing)
        finally:
            H.GONE_S = saved

    def test_a_driver_that_cannot_answer_keeps_its_units(self):
        self.usb = [UsbDevice(0x03C3, 0x1F10, "X")]
        self.hub.scan_once()
        self.drv.find = lambda ctx, sims: (_ for _ in ()).throw(RuntimeError("SDK hung"))
        self.hub.scan_once()
        self.assertNotIn("fakeusb", self.hub._missing)

    def test_bad_identities_are_ignored(self):
        self.usb = [UsbDevice(0x03C3, 0x1F10, "X")]
        self.drv.units = [{"name": "no serial"}, {"serial": ""}, "junk", {"serial": "OK"}]
        self.hub.scan_once()
        self.assertEqual([p.serial for p in self.drv.started], ["OK"])

    def test_simulated_devices_reach_the_driver(self):
        sim = object()
        self.usb = [UsbDevice(0x03C3, 0x1F10, "SIM1", sim=sim)]
        self.hub.scan_once()
        self.assertEqual(self.drv.finds, [[sim]])

    def test_a_simulated_hub_never_sees_this_pcs_devices(self):
        h = H.Hub([self.drv], config_dir=tempfile.mkdtemp(), bind="127.0.0.1", http_port=0,
                  port_lister=lambda: [], simulated=True)
        self.assertEqual(h.usb_lister(), [])


class ListingTests(unittest.TestCase):
    def test_instance_ids(self):
        self.assertEqual(parse_instance("USB\\VID_03C3&PID_1F10\\5&2B3&0&1"), (0x03C3, 0x1F10))
        self.assertEqual(parse_instance("USB\\VID_13D3&PID_52BA&MI_00\\7&30E5"), (0x13D3, 0x52BA))
        self.assertIsNone(parse_instance("HID\\VID_03C3&PID_1F10\\1"))
        self.assertIsNone(parse_instance(""))

    def test_simulate_puts_sdk_devices_on_the_usb_list(self):
        lister, opener = simulated_ports("box,eaf")
        self.assertEqual([p.device for p in lister()], ["SIM1"], "only the box is a serial port")
        usb = lister.usb()
        self.assertEqual(len(usb), 1)
        self.assertEqual((usb[0].vid, usb[0].instance), (0x03C3, "SIM2"))
        self.assertIsNotNone(usb[0].sim)

    def test_simulated_eaf_and_efw_together(self):
        # 2026-11-24: each ZWO driver was handed every simulated ZWO unit and gave up on the other's.
        lister, opener = simulated_ports("eaf,efw")
        from hub.__main__ import all_drivers
        hub = H.Hub(all_drivers(), config_dir=tempfile.mkdtemp(), bind="127.0.0.1", http_port=0,
                    port_lister=lister, opener=opener, simulated=True)
        try:
            hub.scan_once()
            self.assertEqual(sorted(hub.instances), ["zwoeaf", "zwoefw"])
        finally:
            for slug in list(hub.instances):
                hub._remove(slug)

    def test_simulated_eaf_through_the_hub(self):
        lister, opener = simulated_ports("eaf,eaf5v")
        from hub.__main__ import all_drivers
        hub = H.Hub(all_drivers(), config_dir=tempfile.mkdtemp(), bind="127.0.0.1", http_port=0,
                    port_lister=lister, opener=opener, simulated=True)
        try:
            hub.scan_once()
            self.assertEqual(sorted(hub.instances), ["zwoeaf", "zwoeaf-2"])
            self.assertTrue(all(i.up() for i in hub.instances.values()))
        finally:
            for slug in list(hub.instances):
                hub._remove(slug)


class CameraThroughHubTests(unittest.TestCase):
    """A simulated full-size frame (ZWO ASI2600, 6248 x 4176) through the hub as ImageBytes and as JSON ImageArray,
    passed on in pieces: the hub's memory stays far below the frame's size (REFACTOR.md "Frames through the hub")."""

    def setUp(self):
        lister, opener = simulated_ports("asi2600mc")
        from hub.__main__ import all_drivers
        self.hub = H.Hub(all_drivers(), config_dir=tempfile.mkdtemp(), bind="127.0.0.1", http_port=0,
                         port_lister=lister, opener=opener, simulated=True)
        self.hub.start(scan=False)
        self.hub.scan_once()
        self.assertEqual(sorted(self.hub.instances), ["zwoasi"])
        self.url = f"http://127.0.0.1:{self.hub.port}/api/v1/camera/0/"

    def tearDown(self):
        self.hub.stop()

    def call(self, method, member, **form):
        import json
        import urllib.parse
        import urllib.request
        data = urllib.parse.urlencode(dict(form, ClientID=1)).encode() if method == "PUT" else None
        req = urllib.request.Request(self.url + member + ("" if data else "?ClientID=1"), data=data, method=method)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def stream(self, accept, trace=False):
        """GETs imagearray, reading it in pieces -> (bytes count, first bytes, last bytes, headers, peak traced or
        None). Tracing only for ImageBytes: tracing the millions of small strings JSON is made of takes a minute."""
        import tracemalloc
        import urllib.request
        req = urllib.request.Request(self.url + "imagearray?ClientID=1", headers={"Accept": accept} if accept else {})
        if trace:
            tracemalloc.start()
        try:
            n, head, tail = 0, b"", b""
            with urllib.request.urlopen(req, timeout=120) as r:
                hdr = r.headers
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    if not head:
                        head = b[:200]
                    tail = (tail + b)[-200:]
                    n += len(b)
            peak = tracemalloc.get_traced_memory()[1] if trace else None
        finally:
            if trace:
                tracemalloc.stop()
        return n, head, tail, hdr, peak

    def test_full_frame_as_imagebytes_and_json(self):
        import struct
        import time
        self.assertEqual(self.call("PUT", "connected", Connected="true")["ErrorNumber"], 0)
        self.assertEqual(self.call("PUT", "startexposure", Duration="0.001", Light="true")["ErrorNumber"], 0)
        end = time.monotonic() + 30
        while not self.call("GET", "imageready")["Value"]:
            self.assertLess(time.monotonic(), end, "frame ready")
            time.sleep(0.1)
        frame_bytes = 6248 * 4176 * 2
        n, head, tail, hdr, peak = self.stream("application/imagebytes", trace=True)
        self.assertEqual(hdr["Content-Type"], "application/imagebytes")
        self.assertEqual(n, 44 + frame_bytes)
        self.assertEqual(struct.unpack("<11i", head[:44])[7:10], (2, 6248, 4176))
        self.assertLess(peak, frame_bytes / 5, "passed on in pieces, not held whole")
        n, head, tail, hdr, peak = self.stream(None)
        self.assertEqual(hdr.get("Transfer-Encoding"), "chunked", "JSON of unknown length: chunked through the hub")
        self.assertTrue(head.startswith(b'{"Type":2,"Rank":2,'))
        self.assertTrue(tail.endswith(b"]]}"))
        self.assertGreater(n, frame_bytes)


if __name__ == "__main__":
    unittest.main()
