"""The WandererCover V3 link (wcoverv3.v3link) and its simulator, from the V3's firmware
(WandererCoverV3-20241104.hex). Not yet checked against a real V3."""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                                   # the driver folder (its package)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(HERE))))  # the repository (hub)

from wcoverv3.cover import CalibratorState, CoverBusy, CoverDevice, CoverState  # noqa: E402
from wcoverv3.sim import SimV3  # noqa: E402
from wcoverv3.v3link import (V3_NO_POSITIONS_MSG, V3CoverLink, parse_v3_status, probe_v3)  # noqa: E402


def _status(state=0, steps=12345):
    """The V3's answer to 1500001, as its firmware prints it."""
    return f"WandererCoverV3A20241104A{state}A{steps}A\r\n"


class _Port:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)

    def flush(self):
        pass

    def close(self):
        pass


class ParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_v3_status(_status(1, 5000)),
                         {"model": "WandererCoverV3", "firmware": "20241104", "state": 1, "steps": 5000})
        self.assertEqual(parse_v3_status("WandererCoverV3ProA20241104A255A0A")["state"], 255)
        for other in ("WandererCoverV4A20250703A15.00A295.00A15.00A12.04A0A50A0A", "doneA", "A", "ErrorA",
                      "WandererCoverV3A20241104A", "ZXWBPlusV3Awhatever"):
            self.assertIsNone(parse_v3_status(other), other)


class ProbeTest(unittest.TestCase):
    def test_probe_finds_the_simulator(self):
        sim = SimV3()
        ident = probe_v3(sim.opener(), boot_s=0)
        self.assertEqual(ident, {"model": "WandererCoverV3", "firmware": "20241104"})
        self.assertEqual(sim.log, [1500001])            # one query, nothing else

    def test_probe_on_a_silent_port(self):
        class Silent(_Port):
            def readline(self):
                time.sleep(0.01)
                return b""

            def reset_input_buffer(self):
                pass
        port = Silent()
        self.assertIsNone(probe_v3(port, boot_s=0, answer_s=0.1))
        self.assertEqual(port.sent, [b"1500001\n"])


class LinkTest(unittest.TestCase):
    """The link with lines fed by hand and a fake clock."""

    def setUp(self):
        self.t = [100.0]
        self.link = V3CoverLink("COM7", clock=lambda: self.t[0])
        self.port = _Port()
        self.link._ser, self.link._opened_t = self.port, self.t[0]

    def tick(self, s):
        self.t[0] += s

    def test_waits_for_the_restart_then_polls(self):
        self.link.poll_if_due()
        self.assertEqual(self.port.sent, [])             # the board restarts when the port opens
        self.assertEqual(self.link.snapshot().cover, CoverState.UNKNOWN)
        self.tick(V3CoverLink.BOOT_S)
        self.link.poll_if_due()
        self.assertEqual(self.port.sent, [b"1500001\n"])
        self.link.poll_if_due()
        self.assertEqual(len(self.port.sent), 1)         # not again until POLL_S has passed
        self.link.feed_line(_status(0))
        snap = self.link.snapshot()
        self.assertEqual((snap.cover, snap.calibrator, snap.brightness), (CoverState.CLOSED, CalibratorState.OFF, 0))
        self.assertTrue(self.link.up())
        self.tick(V3CoverLink.POLL_S)
        self.link.poll_if_due()
        self.assertEqual(len(self.port.sent), 2)

    def test_stale_without_answers(self):
        self.link.feed_line(_status(1))
        self.assertEqual(self.link.snapshot().cover, CoverState.OPEN)
        self.tick(V3CoverLink.STALE_S + 0.1)
        self.assertFalse(self.link.up())
        self.assertEqual(self.link.snapshot().cover, CoverState.ERROR)

    def test_open_moves_then_done(self):
        self.link.feed_line(_status(0))
        self.link.calibrator_on(80)
        self.link.open()
        self.assertEqual(self.port.sent[-2:], [b"80\n", b"1001\n"])
        snap = self.link.snapshot()
        self.assertEqual((snap.cover, snap.brightness), (CoverState.MOVING, 0))   # opening switches the light off
        self.tick(30)
        self.assertTrue(self.link.up())                  # silent while it moves: expected
        self.tick(V3CoverLink.BOOT_S)
        n = len(self.port.sent)
        self.link.poll_if_due()
        self.assertEqual(len(self.port.sent), n)         # no poll during a move
        self.link.open()                                 # same way: nothing sent
        self.assertEqual(len(self.port.sent), n)
        for call in (self.link.close, lambda: self.link.calibrator_on(10), self.link.calibrator_off):
            with self.assertRaises(CoverBusy):
                call()
        self.link.feed_line("doneA\r\n")
        self.assertEqual(self.link.snapshot().cover, CoverState.OPEN)
        self.link.poll_if_due()
        self.assertEqual(self.port.sent[-1], b"1500001\n")   # confirmed straight away
        self.link.feed_line(_status(1))
        self.assertEqual(self.link.snapshot().cover, CoverState.OPEN)

    def test_already_there_answers_a(self):
        self.link.feed_line(_status(1))                  # the hub's last answer said open; the panel is closed by now
        self.link.close()
        self.assertEqual(self.port.sent, [b"1000\n"])
        self.assertEqual(self.link.snapshot().cover, CoverState.MOVING)
        self.link.feed_line("A\r\n")                     # the firmware: already at that end, no move
        self.assertEqual(self.link.snapshot().cover, CoverState.CLOSED)
        n = len(self.port.sent)
        self.link.close()                                # known closed: nothing sent
        self.assertEqual(len(self.port.sent), n)

    def test_error_answer(self):
        self.link.feed_line(_status(255))
        self.link.open()
        self.link.feed_line("ErrorA\r\n")
        self.assertEqual(self.link.snapshot().cover, CoverState.ERROR)
        self.assertIn("state 255", self.link.last_error)
        self.link.feed_line(_status(255))
        self.assertEqual(self.link.snapshot().cover, CoverState.UNKNOWN)

    def test_no_positions_stored(self):
        self.link.feed_line(_status(0, steps=0))
        self.assertEqual(self.link.snapshot().cover, CoverState.UNKNOWN)
        self.assertEqual(self.link.last_error, V3_NO_POSITIONS_MSG)
        with self.assertRaises(RuntimeError):
            self.link.open()
        self.assertEqual(self.port.sent, [])
        self.link.feed_line(_status(0))
        self.assertEqual(self.link.last_error, "")

    def test_move_timeout(self):
        self.link.feed_line(_status(0))
        self.link.open()
        self.tick(V3CoverLink.MOVE_TIMEOUT_S + 1)
        self.assertEqual(self.link.snapshot().cover, CoverState.ERROR)
        self.link.feed_line(_status(1))
        self.assertEqual(self.link.snapshot().cover, CoverState.OPEN)

    def test_light(self):
        self.link.feed_line(_status(1))
        dev = CoverDevice(self.link)
        dev.calibrator_on(120)                           # the V3 lights in any position
        snap = self.link.snapshot()
        self.assertEqual((snap.calibrator, snap.brightness), (CalibratorState.READY, 120))
        dev.calibrator_on(0)                             # 0 goes out as off, but reads Ready (Alpaca)
        self.assertEqual(self.link.snapshot().calibrator, CalibratorState.READY)
        dev.calibrator_off()
        self.assertEqual(self.link.snapshot().calibrator, CalibratorState.OFF)
        self.assertEqual(self.port.sent, [b"120\n", b"9999\n", b"9999\n"])
        with self.assertRaises(ValueError):
            dev.calibrator_on(256)
        with self.assertRaises(NotImplementedError):
            dev.halt()


class SimulatedPanelTest(unittest.TestCase):
    """The link's own thread against the simulator, in real time with short moves."""

    def test_open_close_against_the_simulator(self):
        sim = SimV3(move_s=0.3)
        link = V3CoverLink("SIM", opener=lambda port: sim.opener())
        link.BOOT_S, link.POLL_S = 0.0, 0.2
        link.start()
        try:
            _wait(lambda: link.snapshot().cover == CoverState.CLOSED)
            link.calibrator_on(40)
            _wait(lambda: sim.brightness == 40)
            link.open()
            _wait(lambda: link.snapshot().cover == CoverState.OPEN and sim.state == 1)
            self.assertEqual(sim.brightness, 0)
            link.close()
            _wait(lambda: link.snapshot().cover == CoverState.CLOSED and sim.state == 0)
            self.assertTrue(link.up())
            self.assertEqual([n for n in sim.log if n != 1500001], [40, 1001, 1000])
        finally:
            link.stop()


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


if __name__ == "__main__":
    unittest.main()
