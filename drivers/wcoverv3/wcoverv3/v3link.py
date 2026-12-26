"""The WandererCover V3's serial link (the wcoverv3 driver).

Unlike the V4-EC (drivers/wcover), the V3 never speaks first: it answers commands only. Everything here comes from Wanderer's own
firmware, WandererCoverV3-20241104.hex (the file Wanderer Empire 2.4.7 downloads for its updater, read 2026-11-29),
and agrees with INDI's wanderer_cover.cpp. Run on a real V3 with that firmware, 2026-12-26: a move takes about 17 s.

- 19200 baud. An Arduino board: opening the port with DTR on restarts it, and its bootloader waits ~1-2 s first.
- setup() sends nothing. Each command is one number ending in a newline (Serial.parseInt).
- 1500001: "WandererCoverV3A<fw>A<state>A<steps>A" (state 0 closed, 1 open, 255 unknown; steps 0 until the open and
  closed positions are set). No side effects, so it doubles as the status poll. Its reply is the only status there is:
  no angle, voltage or brightness.
- 1001 open / 1000 close: the firmware blocks while the cap moves, then answers "doneA". It answers "A" at once when
  the cap is already at that end, and "ErrorA" when the positions aren't set or the state is 255. Opening switches
  the light off.
- 1..255 brightness, 9999 off: no answer. The light works whatever the cover's position.
- Not used here: 1500002 (clears the stored state), 256 / 257 + the moves that set the positions (INDI has them).
"""
import logging
import threading
import time

from .cover import CalibratorState, CoverBusy, CoverSnapshot, CoverState, no_opener

log = logging.getLogger("wcoverv3.link")

V3_BAUD = 19200
STATUS_CMD = 1500001
V3_MOVE_BUSY_MSG = ("The flat panel is moving the cover and takes no commands until it finishes. "
                    "Try again once CoverState is no longer Moving")
V3_NO_POSITIONS_MSG = ("The panel has no open and closed positions stored, so it can't move the cover. "
                       "Set them once with the software Wanderer supplies for the V3")


def parse_v3_status(line):
    """The V3's answer to 1500001 -> {"model", "firmware", "state", "steps"}, or None if it isn't one."""
    tokens = [t for t in line.strip().split("A") if t != ""]
    if len(tokens) < 4 or not tokens[0].startswith("WandererCoverV3"):
        return None
    try:
        return {"model": tokens[0], "firmware": tokens[1], "state": int(tokens[2]), "steps": int(tokens[3])}
    except ValueError:
        return None


def probe_v3(ser, boot_s=2.5, answer_s=2.0, sleep=time.sleep, clock=time.monotonic):
    """Ask a silent port whether a V3 is there. Waits out the board's restart first (the port was just opened with
    DTR on), sends 1500001 once and waits for its answer. -> identity dict or None."""
    sleep(boot_s)
    try:
        ser.reset_input_buffer()
    except Exception:
        pass
    ser.write(f"{STATUS_CMD}\n".encode("ascii"))
    ser.flush()
    end, buf = clock() + answer_s, b""
    while clock() < end:
        buf += ser.readline() or b""
        for line in buf.decode("ascii", "replace").splitlines():
            st = parse_v3_status(line)
            if st:
                return {"model": st["model"], "firmware": st["firmware"]}
        if len(buf) > 512:
            buf = b""
    return None


class V3CoverLink:
    """Serial link to a WandererCover V3. One thread owns the port: it reads every line and polls the status with
    1500001 while no move runs. Commands go out from the caller's thread under the lock."""

    POLL_S = 2.0            # status poll interval at rest
    STALE_S = 7.0           # no status answer for this long (outside a move): the panel is gone
    BOOT_S = 2.5            # after the port opens: the board restarts (DTR) and its bootloader waits first
    REOPEN_S = 3.0
    MOVE_TIMEOUT_S = 120.0  # INDI waits 120 s for a move's answer; the move's length isn't known yet

    def __init__(self, port, opener=None, clock=time.monotonic):
        self._port = port
        self._opener = opener or no_opener
        self._clock = clock
        self._lock = threading.RLock()
        self._status = None        # last parse_v3_status()
        self._status_t = None
        self._opened_t = None
        self._poll_t = None        # when the last poll went out
        self._move = None          # CoverState.OPEN / CLOSED while a move runs
        self._move_t = 0.0
        self._failed = False       # a move timed out or was refused; cleared by the next status answer
        self._brightness = 0       # the panel doesn't report it: what was last sent (it starts off)
        self._on_at_zero = False
        self._stop = threading.Event()
        self._thread = None
        self._ser = None
        self.last_error = ""

    MAX_BRIGHTNESS = 255

    # ---------------------------------------------------------------- thread
    def start(self):
        self._thread = threading.Thread(target=self._run, name="coverv3link", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._close()

    def _close(self):
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = None

    def _run(self):
        buf = b""
        while not self._stop.is_set():
            if self._ser is None:
                try:
                    ser = self._opener(self._port)
                except Exception as e:
                    self.last_error = f"cannot open {self._port}: {e}"
                    self._stop.wait(self.REOPEN_S)
                    continue
                with self._lock:
                    self._ser, self._opened_t, self._poll_t = ser, self._clock(), None
                    self.last_error = ""
                log.info("opened cover V3 on %s", self._port)
                buf = b""
            try:
                self.poll_if_due()
                chunk = self._ser.readline()
            except Exception as e:
                self.last_error = f"read failed on {self._port}: {e}"
                self._close()
                self._stop.wait(self.REOPEN_S)
                continue
            if not chunk:
                continue
            buf += chunk
            if not buf.endswith(b"\n"):
                if len(buf) > 512:
                    buf = b""
                continue
            line, buf = buf.decode("ascii", "replace"), b""
            self.feed_line(line)

    def poll_if_due(self):
        """Send the status query when one is due: not during a move (the firmware is busy), not while the board
        restarts after the port opened. The reader thread calls this; tests call it directly."""
        with self._lock:
            if self._ser is None or self._moving():
                return
            now = self._clock()
            if self._opened_t is not None and now - self._opened_t < self.BOOT_S:
                return
            if self._poll_t is not None and now - self._poll_t < self.POLL_S:
                return
            self._poll_t = now
            self._send(STATUS_CMD)

    def feed_line(self, line):
        """Handle one complete line from the panel."""
        text = line.strip()
        now = self._clock()
        with self._lock:
            st = parse_v3_status(text)
            if st is not None:
                self._status, self._status_t, self._failed = st, now, False
                if st["steps"] == 0:
                    self.last_error = V3_NO_POSITIONS_MSG
                elif self.last_error == V3_NO_POSITIONS_MSG:
                    self.last_error = ""
                return
            if self._move is None:
                if text:
                    log.debug("cover V3: unexpected line %r", text)
                return
            if text in ("doneA", "done", "A"):
                log.info("cover V3: move %s after %.1f s", "done" if text.startswith("done") else "not needed",
                         now - self._move_t)
                if self._status is not None:   # the firmware now holds that end as its state, and it just spoke
                    self._status = dict(self._status, state=1 if self._move == CoverState.OPEN else 0)
                    self._status_t = now
                self._move = None
                self._poll_t = None            # confirm with a poll straight away
            elif text.startswith("Error"):
                why = (V3_NO_POSITIONS_MSG if self._status is None or self._status.get("steps") == 0
                       else "the panel refused the move: it doesn't know where the cover is (state 255)")
                log.warning("cover V3: %s", why)
                self.last_error, self._failed, self._move, self._poll_t = why, True, None, None

    def _send(self, number):
        if self._ser is None:
            raise RuntimeError(f"Flat panel link not open ({self.last_error or 'not started'})")
        self._ser.write(f"{int(number)}\n".encode("ascii"))
        self._ser.flush()

    def _moving(self):
        if self._move is not None and self._clock() - self._move_t > self.MOVE_TIMEOUT_S:
            log.warning("cover V3: no answer within %.0f s of the move command", self.MOVE_TIMEOUT_S)
            self.last_error = (f"the panel didn't report the end of the move within {self.MOVE_TIMEOUT_S:.0f} s "
                               "(the cover may be stuck, or the panel reset)")
            self._move, self._failed, self._poll_t = None, True, None
        return self._move is not None

    # ---------------------------------------------------------------- CoverLink
    def up(self):
        with self._lock:
            if self._moving():
                return self._ser is not None
            return self._status_t is not None and self._clock() - self._status_t < self.STALE_S

    def _cover_state(self, st):
        if st is None or st.get("steps") == 0:
            return CoverState.UNKNOWN
        return {0: CoverState.CLOSED, 1: CoverState.OPEN}.get(st.get("state"), CoverState.UNKNOWN)

    def snapshot(self):
        with self._lock:
            moving = self._moving()
            st = self._status
            fresh = self._status_t is not None and self._clock() - self._status_t < self.STALE_S
            b = self._brightness
            cal = CalibratorState.READY if b > 0 or self._on_at_zero else CalibratorState.OFF
            if moving:
                return CoverSnapshot(CoverState.MOVING, cal, b)
            if st is None and not self._failed:
                return CoverSnapshot(CoverState.UNKNOWN, CalibratorState.UNKNOWN, 0)   # no answer yet
            if self._failed or not fresh:
                return CoverSnapshot(CoverState.ERROR, CalibratorState.ERROR if not fresh else cal, b)
            return CoverSnapshot(self._cover_state(st), cal, b)

    def _start_move(self, target, number):
        with self._lock:
            if self._moving():
                if self._move == target:
                    return
                raise CoverBusy(V3_MOVE_BUSY_MSG)
            st = self._status
            if st is not None and st.get("steps") == 0:
                raise RuntimeError(V3_NO_POSITIONS_MSG)
            if st is not None and self._cover_state(st) == target and not self._failed:
                return
            self._send(number)
            self._move, self._move_t, self._failed = target, self._clock(), False
            self._on_at_zero = False
            if target == CoverState.OPEN:
                self._brightness = 0           # the firmware switches the light off as it opens

    def open(self):
        self._start_move(CoverState.OPEN, 1001)

    def close(self):
        self._start_move(CoverState.CLOSED, 1000)

    def halt(self):
        raise NotImplementedError("The WandererCover V3 has no halt command")

    def _set_light(self, number, brightness, on_at_zero=False):
        with self._lock:
            if self._moving():
                raise CoverBusy(V3_MOVE_BUSY_MSG)
            self._send(number)
            self._brightness, self._on_at_zero = brightness, on_at_zero

    def calibrator_on(self, brightness):
        b = int(brightness)
        self._set_light(b if b > 0 else 9999, b, on_at_zero=b == 0)

    def calibrator_off(self):
        self._set_light(9999, 0)

    # ---------------------------------------------------------------- the page
    def fields(self):
        """What the page and the history show. The V3 reports no angle, voltage or heater."""
        with self._lock:
            if self._status is None:
                return {}
            return {"model": self._status["model"], "firmware": self._status["firmware"],
                    "steps": float(self._status["steps"]), "brightness": float(self._brightness)}
