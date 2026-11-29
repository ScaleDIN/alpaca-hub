"""Tells a developer when ZWO lists a newer SDK than the one a ZWO driver here ships.

The ZWO drivers carry ZWO's own SDK DLLs in their sdk/ folders, and end users get a newer SDK only through a new
release of the driver (the hub's update check offers it). Nothing in an end user's hub fetches DLLs. This check is
for the developer: it reads ZWO's Product SDK page, which lists one version and date per SDK, and compares them with
what each driver ships. Only a page version newer than the shipped one is reported. The page can lag behind the
downloadable zips (on 2026-11-25 it listed the EAF SDK as 1.8.1 and the EFW SDK as 1.8.4, while the zips held 1.8.5
and 1.8.6), so an older page version says nothing. It never downloads an SDK.

The shipped version is the one the driver module's docstring names ("SDK 1.8.5"). Where the DLL loads (Windows), it
is also asked (ASIGetSDKVersion etc.) and a disagreement with the docstring is reported, as the docstring is then
stale. A driver folder that isn't here (e.g. a driver still on its own branch) is skipped.

Run by the SessionStart hook (.claude/settings.json) next to firmware_watch.py. It fetches the page at most once a
day, says nothing when offline or when nothing is newer, and otherwise repeats its note at every session start until
the newer SDK is shipped or the note is recorded as seen:
    %LOCALAPPDATA%\\Python\\pythoncore-3.14-64\\python.exe tools\\zwo_sdk_watch.py --ack
--ack records the page's current versions as seen (in .claude/zwo-sdk-watch.json, local, ignored by git): only a
still newer one is reported after that. --status fetches now and prints every SDK's shipped and listed version.
"""
import ctypes
import datetime
import html
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, ".claude", "zwo-sdk-watch.json")
PAGE = "https://www.zwoastro.com/software/product-sdk/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) sdk-version-check"   # generic: nothing about the user
PLATFORM = "Windows"                    # the cards for the platform the drivers ship

# The page's card title -> (driver key, module with the docstring, DLL in that module's sdk/, version call)
SDKS = {
    "ASI Camera SDK": ("zwoasi", "asi.py", "ASICamera2.dll", "ASIGetSDKVersion"),
    "EAF SDK": ("zwoeaf", "eaf.py", "EAF_focuser.dll", "EAFGetSDKVersion"),
    "EFW SDK": ("zwoefw", "efw.py", "EFW_filter.dll", "EFWGetSDKVersion"),
}


def version(text):
    """'V1.8.5', '1.41', '1, 8, 5, 0' -> (1, 8, 5) / (1, 41); trailing zeros dropped so 1.8.5 == 1.8.5.0. None if none."""
    nums = re.findall(r"\d+", text or "")
    if not nums:
        return None
    v = [int(n) for n in nums]
    while len(v) > 1 and v[-1] == 0:
        v.pop()
    return tuple(v)


def show(v):
    return ".".join(map(str, v)) if v else "?"


def parse_page(page):
    """{card title: {"version": tuple, "date": "YYYY-MM-DD" or the page's text}} for this PLATFORM's cards.

    Read from the page's text, not its markup: per card a platform line, a title ending in "SDK", then "Version:"
    and "Release Date:" each followed by its value."""
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
    lines = [html.unescape(t).strip() for t in re.split(r"<[^>]*>", page)]
    lines = [t for t in (re.sub(r"\s+", " ", t) for t in lines) if t]
    out, platform, title = {}, None, None
    for i, t in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if t in ("Windows", "Linux", "macOS", "Mac", "Mac OS", "Android", "iOS", "Raspberry Pi"):
            platform, title = t, None
        elif re.fullmatch(r"[\w ]+ SDK", t):
            title = t
        elif title and platform == PLATFORM and t.rstrip(":") == "Version":
            out.setdefault(title, {})["version"] = version(nxt)
        elif title and platform == PLATFORM and t.rstrip(":") == "Release Date":
            m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", nxt)        # the page writes MM/DD/YYYY
            out.setdefault(title, {})["date"] = f"{m[3]}-{int(m[1]):02d}-{int(m[2]):02d}" if m else nxt
    return {k: v for k, v in out.items() if v.get("version")}


def docstring_version(path):
    """The version the module's docstring names ("... SDK 1.8.5)"), or None."""
    try:
        with open(path, encoding="utf-8") as f:
            head = f.read(2000)
    except OSError:
        return None
    m = re.search(r"\bSDK\s+V?(\d+(?:\.\d+)+)", head)
    return version(m[1]) if m else None


def dll_version(path, call):
    """The DLL's own answer, or None where it doesn't load (not Windows, wrong bitness, missing)."""
    if sys.platform != "win32" or not os.path.isfile(path):
        return None
    try:
        fn = getattr(ctypes.CDLL(path), call)
        fn.restype, fn.argtypes = ctypes.c_char_p, []
        return version((fn() or b"").decode("ascii", "replace"))
    except (OSError, AttributeError, ValueError):
        return None


def shipped(root=ROOT):
    """{card title: {"driver", "doc", "dll"}} for the drivers present in root/drivers."""
    out = {}
    for title, (key, module, dll, call) in SDKS.items():
        pkg = os.path.join(root, "drivers", key, key)
        if not os.path.isdir(pkg):
            continue
        out[title] = {"driver": key, "doc": docstring_version(os.path.join(pkg, module)),
                      "dll": dll_version(os.path.join(pkg, "sdk", dll), call)}
    return out


def compare(listed, ships, acked=None):
    """(newer, notes): newer = [(title, driver, shipped, listed, date)] where the page lists a version above both the
    shipped one and the one recorded as seen; notes = problems worth a look (stale docstring, card missing)."""
    acked = acked or {}
    newer, notes = [], []
    for title, s in ships.items():
        have = s["doc"] or s["dll"]
        if s["doc"] and s["dll"] and s["doc"] != s["dll"]:
            notes.append(f"{s['driver']}: the docstring says SDK {show(s['doc'])} but the DLL reports {show(s['dll'])}")
        if have is None:
            notes.append(f"{s['driver']}: can't tell which SDK it ships (no version in the docstring)")
            continue
        card = listed.get(title)
        if not card:
            notes.append(f"{title}: not found on ZWO's Product SDK page any more (has the page changed?)")
            continue
        seen = version(acked.get(title))
        if card["version"] > have and (seen is None or card["version"] > seen):
            newer.append((title, s["driver"], have, card["version"], card.get("date", "?")))
    return newer, notes


def fetch(url=PAGE, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(r.headers.get_content_charset() or "utf-8", "replace")


def load():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def report(newer, notes):
    lines = [f"{title} {show(v)} ({date}) on ZWO's page; {drv} ships {show(have)}" for title, drv, have, v, date in newer]
    return "\n".join(lines + notes)


def main(argv):
    state = load()
    today = datetime.date.today().isoformat()
    if "--status" in argv or "--ack" in argv or state.get("checked") != today:
        try:
            listed = parse_page(fetch())
        except Exception as e:                    # offline, site down: only --status says so
            if "--status" in argv or "--ack" in argv:
                print(f"Couldn't read {PAGE}: {e}")
                return 1
            return 0
        if not listed:
            listed_note = f"No SDK versions found on {PAGE}: the page's layout may have changed (update parse_page)."
        else:
            listed_note = None
        state.update(checked=today, listed={k: {"version": show(v["version"]), "date": v.get("date")}
                                            for k, v in listed.items()})
        if "--ack" in argv:
            state["acked"] = {k: v["version"] for k, v in state["listed"].items()}
        save(state)
    else:
        listed_note = None
    listed = {k: {"version": version(v["version"]), "date": v.get("date")} for k, v in state.get("listed", {}).items()}
    ships = shipped()
    if "--ack" in argv:
        print("Recorded as seen: " + ", ".join(f"{k} {v}" for k, v in state.get("acked", {}).items()))
        return 0
    newer, notes = compare(listed, ships, state.get("acked"))
    if listed_note:
        notes.append(listed_note)
    if "--status" in argv:
        for title, s in ships.items():
            card = listed.get(title, {})
            print(f"{s['driver']}: ships {title} {show(s['doc'] or s['dll'])}"
                  + (f" (DLL {show(s['dll'])})" if s["dll"] else "")
                  + f"; ZWO's page lists {show(card.get('version'))} ({card.get('date', '?')})"
                  + (f"; recorded as seen: {state['acked'][title]}" if title in state.get("acked", {}) else ""))
        print(report(newer, notes) or "No SDK newer than the shipped ones on ZWO's page.")
        return 0
    if not newer and not notes:
        return 0
    text = ("ZWO's Product SDK page (" + PAGE + ") lists something to look at for the ZWO drivers:\n"
            + report(newer, notes) + "\n\nTell the user. A newer SDK reaches end users only through a new release of "
            "the driver: getting it means downloading ZWO's zip by hand (the user's call), reading its release notes "
            "and header changes, replacing the DLL in the driver's sdk/ folder, updating the version in the module's "
            "docstring, and testing on the device. Nothing is downloaded automatically. To stop this note without "
            "shipping it: %LOCALAPPDATA%\\Python\\pythoncore-3.14-64\\python.exe tools\\zwo_sdk_watch.py --ack")
    print(json.dumps({
        "systemMessage": "ZWO SDK watch: " + (", ".join(f"{t} {show(v)} is newer than {d}'s {show(h)}"
                                                         for t, d, h, v, _ in newer) or "; ".join(notes)),
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text},
    }))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:                        # never break a session start
        print(json.dumps({"systemMessage": f"ZWO SDK watch failed: {e}"}))
        sys.exit(0)
