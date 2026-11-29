"""The developer's check for newer ZWO SDKs (tools/zwo_sdk_watch.py): reading ZWO's Product SDK page (a saved copy in
fixtures/), reading what the drivers ship, and reporting only a listed version newer than the shipped one. No network:
the fetch is replaced in every test."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import zwo_sdk_watch as W  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "zwo_product_sdk_2026-11-25.html")


def page():
    with open(FIXTURE, encoding="utf-8") as f:
        return f.read()


def card(title, ver, date="01/02/2027", platform="Windows"):
    return (f'<div class="zwo-download-card"><div class="zwo-platform">{platform}</div>'
            f'<div class="zwo-download-title">{title}</div><div class="zwo-download-meta">'
            f'<div><strong>Version:</strong> V{ver}</div><div><strong>Release Date:</strong> {date}</div>'
            f'<div><strong>File Size:</strong> 1 MB</div></div></div>')


class Versions(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(W.version("V1.8.5"), (1, 8, 5))
        self.assertEqual(W.version("1, 8, 5, 0"), (1, 8, 5))       # the DLL's own form
        self.assertEqual(W.version("V1.41"), (1, 41))
        self.assertIsNone(W.version("soon"))

    def test_order(self):
        self.assertGreater(W.version("1.41"), W.version("1.9"))      # numbers, not text
        self.assertGreater(W.version("1.8.10"), W.version("1.8.9"))
        self.assertEqual(W.version("1.8"), W.version("1.8.0"))


class Page(unittest.TestCase):
    def test_saved_page(self):
        got = W.parse_page(page())
        self.assertEqual(got["ASI Camera SDK"], {"version": (1, 41), "date": "2026-01-12"})
        self.assertEqual(got["EAF SDK"], {"version": (1, 8, 1), "date": "2026-03-18"})
        self.assertEqual(got["EFW SDK"], {"version": (1, 8, 4), "date": "2025-12-01"})
        self.assertIn("CAA SDK", got)                                # listed, but no driver uses it

    def test_only_windows_cards(self):
        got = W.parse_page(card("EAF SDK", "9.9", platform="Linux") + card("EAF SDK", "1.8.6"))
        self.assertEqual(got["EAF SDK"]["version"], (1, 8, 6))
        self.assertEqual(W.parse_page(card("EFW SDK", "9.9", platform="macOS")), {})

    def test_scripts_and_entities(self):
        got = W.parse_page("<script>var t='EAF SDK Version: 9.9';</script>" + card("EAF&#32;SDK", "1.9"))
        self.assertEqual(got, {"EAF SDK": {"version": (1, 9), "date": "2027-01-02"}})

    def test_changed_layout_finds_nothing(self):
        self.assertEqual(W.parse_page("<html><body><h1>Product SDK</h1><p>Coming soon</p></body></html>"), {})


class Shipped(unittest.TestCase):
    def test_real_drivers_docstrings(self):
        """Each ZWO driver present here names its SDK in the module docstring (what the check reads)."""
        for title, (key, module, _, _) in W.SDKS.items():
            path = os.path.join(ROOT, "drivers", key, key, module)
            if os.path.isfile(path):
                self.assertIsNotNone(W.docstring_version(path), path)

    def test_real_dlls_agree_with_docstrings(self):
        ships = W.shipped()
        for title, s in ships.items():
            if s["dll"] is not None:                                # only where the DLL loads (Windows, 64-bit)
                self.assertEqual(s["doc"], s["dll"], f"{s['driver']}'s docstring names another SDK than its DLL")

    def test_missing_driver_skipped(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        pkg = os.path.join(root, "drivers", "zwoeaf", "zwoeaf")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "eaf.py"), "w", encoding="utf-8") as f:
            f.write('"""ZWO\'s EAF SDK (EAF_focuser.dll, SDK 1.8.5), called with ctypes."""\n')
        got = W.shipped(root)
        self.assertEqual(list(got), ["EAF SDK"])                     # zwoasi, zwoefw not there: skipped
        self.assertEqual(got["EAF SDK"]["doc"], (1, 8, 5))
        self.assertIsNone(got["EAF SDK"]["dll"])                     # no DLL in the folder


def ships(**kw):
    """{title: shipped entry} from keyword versions like eaf="1.8.5"."""
    names = {"eaf": "EAF SDK", "efw": "EFW SDK", "asi": "ASI Camera SDK"}
    return {names[k]: {"driver": "zwo" + k, "doc": W.version(v), "dll": None} for k, v in kw.items()}


class Compare(unittest.TestCase):
    def test_lagging_page_is_not_an_update(self):
        """2026-11-25: the page listed EAF 1.8.1 and EFW 1.8.4 while the drivers shipped the zips' 1.8.5 and 1.8.6."""
        newer, notes = W.compare(W.parse_page(page()), ships(eaf="1.8.5", efw="1.8.6", asi="1.41"))
        self.assertEqual((newer, notes), ([], []))

    def test_newer_reported(self):
        listed = W.parse_page(card("EAF SDK", "1.8.7", "02/03/2027") + card("EFW SDK", "1.8.6"))
        newer, notes = W.compare(listed, ships(eaf="1.8.5", efw="1.8.6"))
        self.assertEqual(newer, [("EAF SDK", "zwoeaf", (1, 8, 5), (1, 8, 7), "2027-02-03")])
        self.assertEqual(notes, [])

    def test_acked_version_silences_until_a_newer_one(self):
        listed = W.parse_page(card("EAF SDK", "1.8.7"))
        self.assertEqual(W.compare(listed, ships(eaf="1.8.5"), {"EAF SDK": "1.8.7"})[0], [])
        listed = W.parse_page(card("EAF SDK", "1.8.8"))
        self.assertEqual(len(W.compare(listed, ships(eaf="1.8.5"), {"EAF SDK": "1.8.7"})[0]), 1)

    def test_stale_docstring_and_missing_card_noted(self):
        s = ships(eaf="1.8.5", efw="1.8.6")
        s["EAF SDK"]["dll"] = (1, 8, 7)
        newer, notes = W.compare(W.parse_page(card("EAF SDK", "1.8.5")), s)
        self.assertEqual(newer, [])
        self.assertTrue(any("docstring says SDK 1.8.5 but the DLL reports 1.8.7" in n for n in notes), notes)
        self.assertTrue(any(n.startswith("EFW SDK: not found") for n in notes), notes)


class Main(unittest.TestCase):
    """The hook's output and its once-a-day state, with the fetch and the state file replaced."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.state = os.path.join(d, "zwo-sdk-watch.json")
        for p in (mock.patch.object(W, "STATE", self.state),
                  mock.patch.object(W, "shipped", lambda: ships(eaf="1.8.5", efw="1.8.6"))):
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, argv, html):
        out = io.StringIO()
        with mock.patch.object(W, "fetch", return_value=html) as f, redirect_stdout(out):
            rc = W.main(argv)
        return rc, out.getvalue(), f.call_count

    def test_quiet_when_nothing_newer(self):
        self.assertEqual(self.run_main([], page()), (0, "", 1))

    def test_hook_note_then_ack(self):
        html = card("EAF SDK", "1.9.0") + card("EFW SDK", "1.8.4")
        rc, out, _ = self.run_main([], html)
        msg = json.loads(out)
        self.assertIn("EAF SDK 1.9 is newer than zwoeaf's 1.8.5", msg["systemMessage"])
        self.assertEqual(msg["hookSpecificOutput"]["hookEventName"], "SessionStart")
        rc, out, fetched = self.run_main([], html)                  # same day: from the record, no fetch
        self.assertEqual(fetched, 0)
        self.assertIn("EAF SDK 1.9", out)
        self.run_main(["--ack"], html)
        self.assertEqual(self.run_main([], html)[1], "")

    def test_offline_is_quiet_in_the_hook(self):
        out = io.StringIO()
        with mock.patch.object(W, "fetch", side_effect=OSError("no network")), redirect_stdout(out):
            self.assertEqual(W.main([]), 0)
        self.assertEqual(out.getvalue(), "")

    def test_user_agent_is_generic(self):
        self.assertNotRegex(W.USER_AGENT, r"@|\\|/Users/|alpaca")


if __name__ == "__main__":
    unittest.main()
