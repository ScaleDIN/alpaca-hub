"""Cover and calibrator states, and the thin wrapper the Alpaca handler calls. The same as drivers/wcover's link.py
(this folder keeps its own copy: driver folders don't share code)."""
from dataclasses import dataclass
from enum import IntEnum


class CoverState(IntEnum):
    NOT_PRESENT = 0
    CLOSED = 1
    MOVING = 2
    OPEN = 3
    UNKNOWN = 4
    ERROR = 5


class CalibratorState(IntEnum):
    NOT_PRESENT = 0
    OFF = 1
    NOT_READY = 2
    READY = 3
    UNKNOWN = 4
    ERROR = 5


@dataclass
class CoverSnapshot:
    cover: CoverState
    calibrator: CalibratorState
    brightness: int


class CoverBusy(RuntimeError):
    """The panel can't take this command right now (it is moving the cover)."""


def no_opener(port):
    raise OSError(f"no port for {port}: the panel's port comes from the hub (HubContext.opener_for)")


class CoverDevice:
    """What the Alpaca handler calls. It raises ValueError for a bad brightness, NotImplementedError for halt, and
    CoverBusy while the panel is moving; the handler maps those to ASCOM error numbers."""

    def __init__(self, link):
        self.link = link

    def start(self):
        self.link.start()

    def stop(self):
        self.link.stop()

    def up(self):
        return self.link.up()

    @property
    def max_brightness(self):
        return self.link.MAX_BRIGHTNESS

    def snapshot(self):
        return self.link.snapshot()

    def open(self):
        self.link.open()

    def close(self):
        self.link.close()

    def halt(self):
        self.link.halt()

    def calibrator_on(self, brightness):
        b = int(brightness)
        if not 0 <= b <= self.link.MAX_BRIGHTNESS:
            raise ValueError(f"Brightness 0 to {self.link.MAX_BRIGHTNESS}")
        self.link.calibrator_on(b)

    def calibrator_off(self):
        self.link.calibrator_off()
