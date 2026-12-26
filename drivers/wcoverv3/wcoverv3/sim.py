"""A serial-level WandererCover V3 the hub finds as it finds the real one (for --simulate and the tests), from its
firmware (WandererCoverV3-20241104.hex, see v3link.py). Silent until asked: 1500001 answers the status, 1001 / 1000
move (silent, then "doneA"; "A" at once when already there; "ErrorA" without positions or in state 255), 1..255 /
9999 set the light with no answer; opening switches the light off."""
import threading
import time


class SimV3:
    def __init__(self, move_s=3.0, steps=12345, clock=time.monotonic, sleep=time.sleep):
        self.state = 0               # 0 closed, 1 open, 255 unknown
        self.steps = steps           # 0: positions not set
        self.brightness = 0
        self.move_s = move_s
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._move = None            # (new state, end time)
        self._rx = b""
        self._out = b""
        self.log = []                # every number received, for tests

    def status_line(self):
        return f"WandererCoverV3A20241104A{self.state}A{self.steps}A\r\n".encode()

    def _command(self, n):
        self.log.append(n)
        if n == 1500001:
            self._out += self.status_line()
        elif n in (1000, 1001):
            want = 1 if n == 1001 else 0
            if self.steps == 0 or self.state == 255:
                self._out += b"ErrorA\r\n"
            elif self.state == want:
                self._out += b"A\r\n"
            else:
                if want == 1:
                    self.brightness = 0
                self._move = (want, self.clock() + self.move_s)
        elif 1 <= n <= 255:
            self.brightness = n
        elif n == 9999:
            self.brightness = 0

    def readline(self, timeout=0.2):
        with self._lock:
            if self._move is not None:
                state, end = self._move
                if self.clock() >= end:
                    self.state, self._move = state, None
                    self._out += b"doneA\r\n"
            while self._move is None and b"\n" in self._rx:   # the firmware reads nothing while it moves
                raw, self._rx = self._rx.split(b"\n", 1)
                try:
                    self._command(int(raw.strip() or b"0"))
                except ValueError:
                    pass
            if b"\n" in self._out:
                r, self._out = self._out.split(b"\n", 1)
                return r + b"\n"
        self.sleep(min(timeout, 0.05))
        return b""

    def opener(self, device=None, baud=None):
        return _SimPort(self)


class _SimPort:
    def __init__(self, panel):
        self.panel = panel
        self.timeout = 0.2
        self.is_open = True

    def readline(self):
        if not self.is_open:
            raise OSError("port closed")
        return self.panel.readline(self.timeout)

    read = lambda self, n=1: self.readline()   # noqa: E731  (the hub listens with read())

    def write(self, data):
        if not self.is_open:
            raise OSError("port closed")
        with self.panel._lock:
            self.panel._rx += bytes(data)
        return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        pass

    def close(self):
        self.is_open = False
