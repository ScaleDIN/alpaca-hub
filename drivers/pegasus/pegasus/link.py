"""Serial link to the box: asks its state all the time and carries out commands, one question at a time.

The box only answers, so a lock keeps each question with its answer; the poll thread and callers share it. A set
command counts as done only once the box's own state report shows it.
"""
import logging
import threading
import time

log = logging.getLogger("pegasus.link")

ANSWER_S = 1.5
POLL_S = 1.0
SLOW_EVERY = 3
NAMES_EVERY = 60
STALE_S = 8.0           # longer than three unanswered questions: one lost answer isn't an outage
FAILS_TO_DROP = 3
REOPEN_S = 3.0
CONFIRM_TRIES = 4
PROBE_TRIES = 3


class NoAnswer(RuntimeError):
    pass


def transact(ser, model, cmd, timeout=ANSWER_S):
    """Sends cmd and returns the answer line that belongs to it. Late answers to something else are skipped."""
    ser.reset_input_buffer()
    ser.write(model.encode(cmd))
    ser.flush()
    end = time.monotonic() + timeout
    buf = b""
    while time.monotonic() < end:
        buf += ser.readline() or b""
        if not buf.endswith(b"\n"):
            if len(buf) > 1024:
                buf = b""
            continue
        line, buf = buf.decode("ascii", "replace").strip(), b""
        if model.is_answer(cmd, line):
            return line
        if line:
            log.debug("%s: skipped %r", cmd, line)
    raise NoAnswer(f"no answer to {cmd}")


class _Any:
    """Stands in for the model while it isn't known: only the identity question."""

    def __init__(self, models):
        self.models = models

    def encode(self, cmd):
        return self.models[0].encode(cmd)

    def is_answer(self, cmd, line):
        return any(m.is_answer(cmd, line) for m in self.models)


def probe(ser, models):
    """Identity of a Pegasus box on this open port, or None. Two read-only questions. Another driver may have asked at
    its own speed just before, which leaves noise in the box's input: that spoils the first question at most."""
    try:
        if ser.baudrate != models[0].baud:
            ser.baudrate = models[0].baud        # on the open port: the hub opened it at Driver.probe_baud
    except Exception:
        return None
    for _ in range(PROBE_TRIES):
        try:
            who = transact(ser, _Any(models), "P#", 0.6)
            break
        except NoAnswer:
            continue
        except Exception:
            return None
    else:
        return None
    model = next(m for m in models if m.is_answer("P#", who))
    try:
        fw = transact(ser, model, "PV", 1.0).removeprefix("PV:")
    except Exception:
        fw = ""
    ident = {"model": model.id, "firmware": fw}
    if model.id == "upb3":                       # UPBv3_35AC34FC_A: its own serial number and board revision
        _, ident["serial"], ident["revision"] = (who.split("_") + [""])[:3]
    return ident


class Link:
    def __init__(self, opener, device, model, clock=time.monotonic, poll_s=POLL_S):
        self._opener, self.device, self.model, self._clock, self.poll_s = opener, device, model, clock, poll_s
        self.now = {}                      # the readings; one the box no longer reports is taken out
        self.names = {}
        self._keys = {}                    # report -> the readings it gave last
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._ser = None
        self._up_t = None
        self._climate_t = None
        self._fails = 0
        self._odd = set()
        self.last_error = ""
        self.stats = {"polls": 0, "commands": 0, "timeouts": 0, "opens": 0, "unread": 0}

    def start(self):
        self._thread = threading.Thread(target=self._run, name="pegasuslink", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        with self._lock:
            self._close()

    def up(self):
        return self._up_t is not None and self._clock() - self._up_t < STALE_S

    def climate_age(self):
        return None if self._climate_t is None else self._clock() - self._climate_t

    def set(self, key, value):
        """Sets an output or a voltage, then reads it back. Raises NoAnswer or OSError when the box doesn't answer;
        returns False when it answers but its state doesn't show the change."""
        with self._lock:
            self._need()
            cmd, report = self.model.command(key, value, self.now)
            self.stats["commands"] += 1
            log.info("-> %s", cmd)
            echo = None
            try:
                echo = transact(self._ser, self.model, cmd)
            except NoAnswer:
                self.stats["timeouts"] += 1       # its state report decides, not the echo
            for i in range(CONFIRM_TRIES):
                if i:
                    self._stop.wait(0.2)
                got = self._read(report)
                if got is not None and got.get(key) is not None and abs(got[key] - value) < 0.5:
                    return True
            log.warning("%s: answered %r, but %s doesn't show it", cmd, echo, report)
            return False

    def refresh(self, report="PA"):
        with self._lock:
            self._need()
            return self._read(report)

    def _need(self):
        if self._ser is None or not self.up():
            raise NoAnswer(self.last_error or "the box isn't answering")

    # ---------------------------------------------------------------- the poll thread
    def _run(self):
        n = 0
        while not self._stop.is_set():
            try:
                with self._lock:
                    if self._ser is None:
                        self._ser = self._opener(self.device)
                        self.stats["opens"] += 1
                        n = 0
                for cmd in self.model.fast + (self.model.slow if n % SLOW_EVERY == 0 else ()):
                    self._poll(cmd)
                if n % NAMES_EVERY == 0:
                    for cmd in self.model.names:
                        self._poll(cmd)
                n += 1
                self.stats["polls"] += 1
                self._stop.wait(self.poll_s)
            except Exception as e:
                self.last_error = str(e) or type(e).__name__
                log.warning("%s: %s", self.device, self.last_error)
                with self._lock:
                    self._close()
                self._fails = 0
                self._stop.wait(REOPEN_S)

    def _poll(self, cmd):
        if self._stop.is_set():
            return
        with self._lock:                 # let go between questions, so a command waits for one answer at most
            try:
                self._names(cmd) if cmd in self.model.names else self._read(cmd)
                if cmd == self.model.fast[0]:
                    self._fails = 0
            except NoAnswer as e:
                self.stats["timeouts"] += 1
                if cmd != self.model.fast[0]:      # older firmware may not know a question: the link isn't dropped
                    self._take(cmd, {})
                    return
                self._fails += 1
                self.last_error = str(e)
                if self._fails >= FAILS_TO_DROP:
                    raise

    def _take(self, cmd, got):
        for k in self._keys.get(cmd, ()):
            if k not in got:
                self.now.pop(k, None)
        self.now.update(got)
        self._keys[cmd] = set(got)

    def _note_unread(self, cmd, line):
        self.stats["unread"] += 1
        if cmd not in self._odd:         # once each: what a real box sends that this driver can't read
            self._odd.add(cmd)
            log.warning("%s: answer not understood: %r", cmd, line)

    def _read(self, cmd):
        line = transact(self._ser, self.model, cmd)
        got = self.model.read(cmd, line)
        if got is None:
            self._note_unread(cmd, line)
        self._take(cmd, got or {})
        if got is not None:
            if cmd == self.model.fast[0]:
                self._up_t = self._clock()
                self.last_error = ""
            if got.get("temp") is not None:
                self._climate_t = self._clock()
        return got

    def _names(self, cmd):
        line = transact(self._ser, self.model, cmd)
        got = self.model.read_names(cmd, line)
        if got is None:
            self._note_unread(cmd, line)
        else:
            self.names.update(got)

    def _close(self):
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = None
