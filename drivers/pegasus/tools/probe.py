"""Asks a real Pegasus power box every question the driver uses and prints the raw answers. Read-only: it changes no
output or setting. Stop the hub and Pegasus' software first (a port can only be open once).

    python drivers/pegasus/tools/probe.py            lists the ports that could be one; asks it if there is just one
    python drivers/pegasus/tools/probe.py COM7
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import serial  # noqa: E402
from serial.tools import list_ports  # noqa: E402

from pegasus.driver_ids import FTDI, V3  # noqa: E402
from pegasus.link import probe, transact  # noqa: E402
from pegasus.models import MODELS, NINE_SIX, UltimatePowerbox3  # noqa: E402


def main():
    here = {p.device.upper(): p for p in list_ports.comports() if (p.vid, p.pid) in FTDI | V3}
    for p in here.values():
        print(f"  {p.device}  {p.vid:04X}:{p.pid:04X}  serial {p.serial_number}")
    want = [a.upper() for a in sys.argv[1:2]] or list(here)
    if len(want) != 1 or want[0] not in here:
        print("Name the box's port, one of the above (the chip is used by other makers too)." if here
              else "No port that could be a Pegasus power box (USB 0403:6015, 0403:6001 or 303A:9005) is plugged in.")
        return 1
    port = here[want[0]]
    v3 = (port.vid, port.pid) in V3
    models = (UltimatePowerbox3,) if v3 else NINE_SIX
    out = {"usb": f"{port.vid:04X}:{port.pid:04X}", "usb_serial": port.serial_number}
    ser = serial.Serial()                         # opened as the hub does it: the lines set before, never pulsed
    ser.port, ser.baudrate, ser.timeout, ser.dtr, ser.rts = port.device, models[0].baud, 0.1, v3, v3
    with ser:
        time.sleep(0.3)
        ident = probe(ser, models)
        out["identity"] = ident
        if ident is None:
            ser.reset_input_buffer()
            ser.write(b"P#\n")
            time.sleep(0.8)
            print(f"No box this driver knows. Its answer to P#: {ser.read(200)!r}")
            return 1
        model = MODELS[ident["model"]](ident["firmware"])
        print(f"\n{model.title}, firmware {ident['firmware'] or '?'}")
        for cmd in (*model.fast, *model.slow, *model.names):
            t = time.monotonic()
            try:
                line = transact(ser, model, cmd)
            except Exception as e:
                out[cmd] = {"error": str(e)}
                print(f"{cmd:4} {e}")
                continue
            got = model.read_names(cmd, line) if cmd in model.names else model.read(cmd, line)
            out[cmd] = {"raw": line, "ms": round((time.monotonic() - t) * 1000), "read_as": got}
            print(f"{cmd:4} {out[cmd]['ms']:5} ms  {line}\n           {'NOT UNDERSTOOD' if got is None else got}")
    folder = os.path.join(os.environ.get("LOCALAPPDATA") or ".", "alpaca-hub", "probes")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("pegasus-%Y%m%d-%H%M%S.json"))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print("\nSaved:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
