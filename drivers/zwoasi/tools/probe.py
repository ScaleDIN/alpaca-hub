"""Step 1 for ZWO ASI cameras (REFACTOR.md "Cameras", step 1): what the real camera reports, read-only.

    "%LOCALAPPDATA%\\Python\\pythoncore-3.14-64\\python.exe" drivers\\zwoasi\\tools\\probe.py
    ... probe.py --dark          also one capped dark and the bin 2 widths the SDK takes (opt-in: see below)
    ... probe.py --out FILE      where the JSON goes (default: %LOCALAPPDATA%\\alpaca-hub\\probes\\, never the repo)

No other program may hold the camera (a hub with zwoasi, NINA, ASIStudio): it can't be opened twice.

By default it only lists, opens and initialises (ASIOpenCamera, ASIInitCamera) and reads: ASIGetCameraProperty,
the serial, every control's ASIGetControlCaps and current value, the ROI and start position. No set call at all: no
exposure, cooler, fan, heater or ST-4, and never ASISetID. Windows' own device list gives the USB IDs (read-only).

--dark (only when asked; put the cap on): one 10 ms RAW16 dark at bin 1, full frame, minimum gain, to see how the SDK
lays the values out in 16 bits (MaxADU), and which full-frame bin 2 sizes ASISetROIFormat accepts (the 3124 / 3120
width question, REFACTOR.md). These set volatile settings only (frame, exposure, gain), which the driver sets again
whenever it opens the camera; the gain and the frame are put back.
"""
import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                                  # the driver folder

from zwoasi import asi  # noqa: E402

CONTROL_NAMES = {getattr(asi, n): n for n in (
    "GAIN", "EXPOSURE", "GAMMA", "WB_R", "WB_B", "OFFSET", "BANDWIDTHOVERLOAD", "OVERCLOCK", "TEMPERATURE", "FLIP",
    "AUTO_MAX_GAIN", "AUTO_MAX_EXP", "AUTO_TARGET_BRIGHTNESS", "HARDWARE_BIN", "HIGH_SPEED_MODE", "COOLER_POWER_PERC",
    "TARGET_TEMP", "COOLER_ON", "MONO_BIN", "FAN_ON", "PATTERN_ADJUST", "ANTI_DEW_HEATER", "FAN_ADJUST",
    "PWRLED_BRIGNT", "USBHUB_RESET", "GPS_SUPPORT", "GPS_START_LINE", "GPS_END_LINE", "ROLLING_INTERVAL")}


def usb_devices():
    """Windows' ZWO USB devices (VID 03C3: cameras, and the EAF and EFW too), read-only. [] off Windows."""
    if os.name != "nt":
        return []
    ps = ("Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB\\VID_03C3*' } | "
          "Select-Object InstanceId, FriendlyName, Class, Status | ConvertTo-Json -Compress")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=30).stdout.strip()
        d = json.loads(out) if out else []
        return d if isinstance(d, list) else [d]
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return [{"error": str(e)}]


def read_camera(sdk, info):
    """Everything readable about one opened camera."""
    id_ = info["id"]
    out = {"properties": info, "controls": {}, "errors": []}
    out["serial"] = sdk.serial(id_)
    try:
        caps = sdk.controls(id_)
    except asi.AsiError as e:
        out["errors"].append(f"controls: {e}")
        caps = {}
    for ctl, c in sorted(caps.items()):
        entry = dict(c, id=ctl)
        try:
            entry["current"] = sdk.get(id_, ctl)
        except asi.AsiError as e:
            entry["current_error"] = str(e)
        out["controls"][CONTROL_NAMES.get(ctl, f"CONTROL_{ctl}")] = entry
    try:
        out["roi"] = dict(zip(("width", "height", "bin", "img_type", "x", "y"), sdk.roi(id_)))
    except asi.AsiError as e:
        out["roi_error"] = str(e)
    return out


def bin2_sizes(sdk, info):
    """Which full-frame bin 2 sizes ASISetROIFormat takes (each read back)."""
    id_ = info["id"]
    w2, h2 = info["width"] // 2, info["height"] // 2
    out = {}
    for w in sorted({w2, w2 // 8 * 8, w2 // 4 * 4}, reverse=True):
        try:
            sdk.set_roi(id_, w, h2 // 2 * 2, 2, 0, 0)
            out[f"{w}x{h2 // 2 * 2}"] = {"accepted": True, "read_back": sdk.roi(id_)}
        except asi.AsiError as e:
            out[f"{w}x{h2 // 2 * 2}"] = {"accepted": False, "error": str(e)}
    return out


def dark(sdk, info, caps):
    """One capped 10 ms dark at minimum gain (only with --dark): how the values sit in 16 bits."""
    id_ = info["id"]
    w, h = info["width"] // 8 * 8, info["height"] // 2 * 2
    gain0 = sdk.get(id_, asi.GAIN) if asi.GAIN in caps else None
    exp0 = sdk.get(id_, asi.EXPOSURE) if asi.EXPOSURE in caps else None
    try:
        sdk.set_roi(id_, w, h, 1, 0, 0)
        if gain0 is not None:
            sdk.set(id_, asi.GAIN, caps[asi.GAIN]["min"])
        sdk.set(id_, asi.EXPOSURE, 10000)
        t0 = time.monotonic()
        sdk.start_exposure(id_, dark=True)
        end = t0 + 30
        st = sdk.exposure_status(id_)
        while st == asi.EXP_WORKING and time.monotonic() < end:
            time.sleep(0.01)
            st = sdk.exposure_status(id_)
        if st != asi.EXP_SUCCESS:
            sdk.stop_exposure(id_)
            raise asi.AsiError(asi.GENERAL_ERROR, f"exposure ended with status {st}")
        buf = bytearray(w * h * 2)
        sdk.download(id_, buf)
        took = time.monotonic() - t0
    finally:
        for ctl, v in ((asi.GAIN, gain0), (asi.EXPOSURE, exp0)):
            if v is not None:
                try:
                    sdk.set(id_, ctl, v)
                except asi.AsiError:
                    pass
    v = memoryview(buf).cast("H")
    sample = v[::7]
    g = 0
    for x in sample[:200000]:
        g = math.gcd(g, x)
        if g == 1:
            break
    bd = info.get("bit_depth") or 16
    step = 1 << max(0, 16 - bd)
    last = [v[r * w + c] for r in range(0, h, max(1, h // 50)) for c in range(w - 8, w)]
    return {"width": w, "height": h, "gain": caps.get(asi.GAIN, {}).get("min"), "seconds": 0.01,
            "took_s": round(took, 2), "min": min(sample), "max": max(sample),
            "mean": round(sum(sample) / len(sample), 1), "gcd_of_values": g, "bit_depth": bd,
            "last_8_columns_min": min(last), "last_8_columns_max": max(last),
            f"share_multiple_of_{step}": round(sum(1 for x in sample if x % step == 0) / len(sample), 4),
            "reading": ("16-bit sensor: MaxADU 65535" if step == 1 else
                        "scaled to 16 bits (MaxADU 65535)" if g % step == 0 and g > 0 else
                        "not scaled: values stay below 2^bit depth" if max(sample) < (1 << bd) else "unclear")}


def probe(sdk, take_dark=False):
    out = {"when": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
           "sdk_version": sdk.sdk_version(), "usb": usb_devices(), "cameras": []}
    for info in sdk.cameras():
        id_ = info["id"]
        cam = {"id": id_, "name": info.get("name")}
        try:
            sdk.open(id_)                               # ASIOpenCamera + ASIInitCamera
        except asi.AsiError as e:
            cam["error"] = f"not opened ({e}): is the hub or another program using it?"
            out["cameras"].append(cam)
            continue
        try:
            cam.update(read_camera(sdk, info))
            if take_dark:
                caps = sdk.controls(id_)
                roi0 = cam.get("roi")
                try:
                    cam["dark"] = dark(sdk, info, caps)
                except asi.AsiError as e:
                    cam["dark_error"] = str(e)
                try:
                    cam["bin2_sizes"] = bin2_sizes(sdk, info)
                except asi.AsiError as e:
                    cam["bin2_error"] = str(e)
                if roi0:
                    try:
                        sdk.set_roi(id_, roi0["width"], roi0["height"], roi0["bin"], roi0["x"], roi0["y"])
                    except asi.AsiError:
                        pass
        finally:
            try:
                sdk.close(id_)
            except asi.AsiError:
                pass
        out["cameras"].append(cam)
    return out


def default_out():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "alpaca-hub", "probes")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, time.strftime("zwoasi-%Y%m%d-%H%M%S.json"))


def main(argv=None, sdk=None):
    ap = argparse.ArgumentParser(description="Read-only probe of ZWO ASI cameras (step 1).")
    ap.add_argument("--dark", action="store_true", help="also one capped 10 ms dark and the bin 2 sizes (cap on!)")
    ap.add_argument("--out", help="the JSON file (default: %%LOCALAPPDATA%%\\alpaca-hub\\probes\\...)")
    a = ap.parse_args(argv)
    result = probe(sdk or asi.Sdk(), a.dark)
    path = a.out or default_out()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1, default=str)
    print(f"SDK {result['sdk_version']}, {len(result['cameras'])} camera(s)")
    for u in result["usb"]:
        print(f"  USB: {u.get('InstanceId') or u}  {u.get('FriendlyName', '')}")
    for c in result["cameras"]:
        p = c.get("properties", {})
        print(f"  {c.get('name')} (SDK ID {c['id']}): " + (c["error"] if "error" in c else
              f"serial {c.get('serial')}, {p.get('width')}x{p.get('height')}, bins {p.get('bins')}, "
              f"{p.get('bit_depth')} bit, {len(c['controls'])} controls"))
        for name, ctl in c.get("controls", {}).items():
            print(f"    {name:22} {ctl['min']}..{ctl['max']} default {ctl['default']} now {ctl.get('current')}"
                  f"{'' if ctl['writable'] else ' (read-only)'}")
        if "dark" in c:
            d = c["dark"]
            print(f"    dark: {d['min']}-{d['max']}, gcd {d['gcd_of_values']}: {d['reading']}; "
                  f"last 8 columns {d['last_8_columns_min']}-{d['last_8_columns_max']}, {d['took_s']} s")
        elif "dark_error" in c:
            print(f"    dark: {c['dark_error']}")
        for size, r in c.get("bin2_sizes", {}).items():
            print(f"    bin 2 {size}: " + (f"accepted, read back {r['read_back']}" if r["accepted"] else r["error"]))
    print(f"Saved: {path}")
    return result


if __name__ == "__main__":
    main()
