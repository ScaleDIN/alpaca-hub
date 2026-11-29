"""ZWO's ASI camera SDK (ASICamera2.dll, SDK 1.41), called with ctypes from its published header ASICamera2.h.

Only what the driver uses. Never called here (REFACTOR.md "Cameras", "Never sent"): ASISetID (writes an ID into the
camera), anything that writes the camera's flash, firmware updates, the trigger and GPS calls, dark subtraction.
Frames are always RAW16 through the snap (exposure) calls; the video calls aren't used. The DLL and ZWO's licence
(MIT-style, the same text as the EAF and EFW SDKs) are in sdk/.

On Windows a C long is 32 bits, as ctypes.c_long is. The simulator (sim.py) has the same methods, so the driver can't
tell them apart.
"""
import ctypes
import os
import threading

SDK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sdk")
DLL = os.path.join(SDK_DIR, "ASICamera2.dll")

VID = 0x03C3            # ZWO; the header: "VID is 0x03C3 for ASI Cameras"

# ASI_ERROR_CODE
(SUCCESS, INVALID_INDEX, INVALID_ID, INVALID_CONTROL_TYPE, CAMERA_CLOSED, CAMERA_REMOVED, INVALID_PATH,
 INVALID_FILEFORMAT, INVALID_SIZE, INVALID_IMGTYPE, OUTOF_BOUNDARY, TIMEOUT, INVALID_SEQUENCE, BUFFER_TOO_SMALL,
 VIDEO_MODE_ACTIVE, EXPOSURE_IN_PROGRESS, GENERAL_ERROR, INVALID_MODE) = range(18)
ERROR_NAMES = {INVALID_INDEX: "no camera at that index", INVALID_ID: "invalid camera ID",
               INVALID_CONTROL_TYPE: "invalid control", CAMERA_CLOSED: "camera not open",
               CAMERA_REMOVED: "camera removed", INVALID_SIZE: "invalid frame size",
               INVALID_IMGTYPE: "unsupported image format", OUTOF_BOUNDARY: "frame start out of bounds",
               TIMEOUT: "timeout", INVALID_SEQUENCE: "stop capture first", BUFFER_TOO_SMALL: "buffer too small",
               VIDEO_MODE_ACTIVE: "video mode active", EXPOSURE_IN_PROGRESS: "exposure in progress",
               GENERAL_ERROR: "general error", INVALID_MODE: "invalid mode"}

# ASI_BAYER_PATTERN
BAYER = {0: "RGGB", 1: "BGGR", 2: "GRBG", 3: "GBRG"}
# ASI_IMG_TYPE
RAW8, RGB24, RAW16, Y8 = 0, 1, 2, 3
# ASI_GUIDE_DIRECTION
NORTH, SOUTH, EAST, WEST = 0, 1, 2, 3
# ASI_EXPOSURE_STATUS
EXP_IDLE, EXP_WORKING, EXP_SUCCESS, EXP_FAILED = 0, 1, 2, 3

# ASI_CONTROL_TYPE
(GAIN, EXPOSURE, GAMMA, WB_R, WB_B, OFFSET, BANDWIDTHOVERLOAD, OVERCLOCK, TEMPERATURE, FLIP, AUTO_MAX_GAIN,
 AUTO_MAX_EXP, AUTO_TARGET_BRIGHTNESS, HARDWARE_BIN, HIGH_SPEED_MODE, COOLER_POWER_PERC, TARGET_TEMP, COOLER_ON,
 MONO_BIN, FAN_ON, PATTERN_ADJUST, ANTI_DEW_HEATER, FAN_ADJUST, PWRLED_BRIGNT, USBHUB_RESET, GPS_SUPPORT,
 GPS_START_LINE, GPS_END_LINE, ROLLING_INTERVAL) = range(29)

# Controls the driver never sets (REFACTOR.md "Cameras", "Never sent"). USBHUB_RESET resets the camera's own USB hub:
# on the 2600MC Duo its guide sensor sits behind that hub, so it would drop the guide camera mid-session. FAN_ADJUST
# and PWRLED_BRIGNT are hardware preferences kept with ZWO's ASIStudio, like the custom ID.
NEVER_SET = frozenset({USBHUB_RESET, FAN_ADJUST, PWRLED_BRIGNT})


class AsiError(Exception):
    def __init__(self, code, call=""):
        self.code = code
        text = ERROR_NAMES.get(code, f"error {code}")
        super().__init__(f"{call}: {text}" if call else text)


class _Info(ctypes.Structure):          # ASI_CAMERA_INFO
    _fields_ = [("Name", ctypes.c_char * 64), ("CameraID", ctypes.c_int), ("MaxHeight", ctypes.c_long),
                ("MaxWidth", ctypes.c_long), ("IsColorCam", ctypes.c_int), ("BayerPattern", ctypes.c_int),
                ("SupportedBins", ctypes.c_int * 16), ("SupportedVideoFormat", ctypes.c_int * 8),
                ("PixelSize", ctypes.c_double), ("MechanicalShutter", ctypes.c_int), ("ST4Port", ctypes.c_int),
                ("IsCoolerCam", ctypes.c_int), ("IsUSB3Host", ctypes.c_int), ("IsUSB3Camera", ctypes.c_int),
                ("ElecPerADU", ctypes.c_float), ("BitDepth", ctypes.c_int), ("IsTriggerCam", ctypes.c_int),
                ("Unused", ctypes.c_char * 16)]


class _Caps(ctypes.Structure):          # ASI_CONTROL_CAPS
    _fields_ = [("Name", ctypes.c_char * 64), ("Description", ctypes.c_char * 128), ("MaxValue", ctypes.c_long),
                ("MinValue", ctypes.c_long), ("DefaultValue", ctypes.c_long), ("IsAutoSupported", ctypes.c_int),
                ("IsWritable", ctypes.c_int), ("ControlType", ctypes.c_int), ("Unused", ctypes.c_char * 32)]


class _Id8(ctypes.Structure):           # ASI_ID / ASI_SN
    _fields_ = [("id", ctypes.c_ubyte * 8)]


def _text(b):
    return bytes(b).split(b"\0", 1)[0].decode("ascii", "replace").strip()


def info_dict(p):
    """An ASI_CAMERA_INFO as plain values (what the driver and the simulator share)."""
    bins = [b for b in p.SupportedBins if b > 0]
    return {"name": _text(p.Name), "id": int(p.CameraID), "width": int(p.MaxWidth), "height": int(p.MaxHeight),
            "color": bool(p.IsColorCam), "bayer": BAYER.get(int(p.BayerPattern), "RGGB"),
            "bins": bins or [1], "pixel_um": round(float(p.PixelSize), 3), "shutter": bool(p.MechanicalShutter),
            "st4": bool(p.ST4Port), "cooler": bool(p.IsCoolerCam), "usb3_host": bool(p.IsUSB3Host),
            "usb3": bool(p.IsUSB3Camera), "e_per_adu": round(float(p.ElecPerADU), 4), "bit_depth": int(p.BitDepth)}


class Sdk:
    """The real SDK. One per driver process; calls are serialised except the frame download, which has its own
    lock per camera so a long download doesn't hold up the other camera's temperature reads."""

    def __init__(self, path=DLL):
        self._dll = ctypes.CDLL(path)
        self._lock = threading.RLock()
        d = self._dll
        i, pi, li, pl = ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.c_long, ctypes.POINTER(ctypes.c_long)
        sig = {
            "ASIGetNumOfConnectedCameras": ([], i),
            "ASIGetCameraProperty": ([ctypes.POINTER(_Info), i], i),
            "ASIGetCameraPropertyByID": ([i, ctypes.POINTER(_Info)], i),
            "ASIOpenCamera": ([i], i), "ASIInitCamera": ([i], i), "ASICloseCamera": ([i], i),
            "ASIGetNumOfControls": ([i, pi], i), "ASIGetControlCaps": ([i, i, ctypes.POINTER(_Caps)], i),
            "ASIGetControlValue": ([i, i, pl, pi], i), "ASISetControlValue": ([i, i, li, i], i),
            "ASISetROIFormat": ([i, i, i, i, i], i), "ASIGetROIFormat": ([i, pi, pi, pi, pi], i),
            "ASISetStartPos": ([i, i, i], i), "ASIGetStartPos": ([i, pi, pi], i),
            "ASIStartExposure": ([i, i], i), "ASIStopExposure": ([i], i),
            "ASIGetExpStatus": ([i, pi], i), "ASIGetDataAfterExp": ([i, ctypes.c_void_p, li], i),
            "ASIPulseGuideOn": ([i, i], i), "ASIPulseGuideOff": ([i, i], i),
            "ASIGetSerialNumber": ([i, ctypes.POINTER(_Id8)], i),
            "ASIGetID": ([i, ctypes.POINTER(_Id8)], i),
            "ASIGetSDKVersion": ([], ctypes.c_char_p),
        }
        for name, (args, res) in sig.items():
            f = getattr(d, name)
            f.argtypes, f.restype = args, res

    def _call(self, name, *args):
        with self._lock:
            r = getattr(self._dll, name)(*args)
        if r != SUCCESS:
            raise AsiError(r, name)

    def sdk_version(self):
        with self._lock:
            v = self._dll.ASIGetSDKVersion()
        return (v or b"").decode("ascii", "replace").strip().replace(", ", ".")     # "1, 41, 0, 0" -> "1.41.0.0"

    # ---------------------------------------------------------------- listing (no open needed)
    def cameras(self):
        """Every camera plugged in now, as info dicts (ASIGetNumOfConnectedCameras refreshes the list)."""
        with self._lock:
            n = self._dll.ASIGetNumOfConnectedCameras()
            out = []
            for k in range(max(0, n)):
                p = _Info()
                if self._dll.ASIGetCameraProperty(ctypes.byref(p), k) == SUCCESS:
                    out.append(info_dict(p))
        return out

    # ---------------------------------------------------------------- one camera
    def open(self, id_, init=True):
        """ASIOpenCamera ("will not affect the camera which is capturing"), then ASIInitCamera unless init is False
        (the header: it "will affect the camera which is capturing", so finding a camera only opens it)."""
        self._call("ASIOpenCamera", id_)
        if init:
            self._call("ASIInitCamera", id_)

    def close(self, id_):
        self._call("ASICloseCamera", id_)

    def serial(self, id_):
        """The serial number as hex, or None where the camera has none (older USB 2 models)."""
        sn = _Id8()
        try:
            self._call("ASIGetSerialNumber", id_, ctypes.byref(sn))
        except AsiError:
            return None
        s = bytes(sn.id).hex().upper()
        return None if s.strip("0") == "" else s

    def custom_id(self, id_):
        """The custom ID set with ZWO's own tools (ASIGetID: up to 8 characters, the "Device ID" ZWO's driver shows),
        or None. Read only: ASISetID writes the camera's flash and is never called here."""
        cid = _Id8()
        try:
            self._call("ASIGetID", id_, ctypes.byref(cid))
        except AsiError:
            return None
        return _text(bytes(cid.id)) or None

    def controls(self, id_):
        """{control type: {"name", "min", "max", "default", "writable", "auto"}} for every control the camera has."""
        n = ctypes.c_int()
        self._call("ASIGetNumOfControls", id_, ctypes.byref(n))
        out = {}
        for k in range(n.value):
            c = _Caps()
            self._call("ASIGetControlCaps", id_, k, ctypes.byref(c))
            out[int(c.ControlType)] = {"name": _text(c.Name), "min": int(c.MinValue), "max": int(c.MaxValue),
                                       "default": int(c.DefaultValue), "writable": bool(c.IsWritable),
                                       "auto": bool(c.IsAutoSupported)}
        return out

    def get(self, id_, control):
        v, auto = ctypes.c_long(), ctypes.c_int()
        self._call("ASIGetControlValue", id_, control, ctypes.byref(v), ctypes.byref(auto))
        return int(v.value)

    def set(self, id_, control, value):
        """Sets a control (never auto). The SDK clamps a value outside the control's range."""
        if control in NEVER_SET:
            raise ValueError(f"control {control} is never set by this driver (asi.NEVER_SET)")
        self._call("ASISetControlValue", id_, control, int(value), 0)

    def set_roi(self, id_, width, height, binning, start_x, start_y):
        """The frame area in binned pixels, RAW16."""
        self._call("ASISetROIFormat", id_, int(width), int(height), int(binning), RAW16)
        self._call("ASISetStartPos", id_, int(start_x), int(start_y))

    def roi(self, id_):
        """(width, height, binning, image type, start x, start y) as the camera has them now."""
        w, h, b, t, x, y = (ctypes.c_int() for _ in range(6))
        self._call("ASIGetROIFormat", id_, ctypes.byref(w), ctypes.byref(h), ctypes.byref(b), ctypes.byref(t))
        self._call("ASIGetStartPos", id_, ctypes.byref(x), ctypes.byref(y))
        return w.value, h.value, b.value, t.value, x.value, y.value

    def start_exposure(self, id_, dark=False):
        self._call("ASIStartExposure", id_, 1 if dark else 0)

    def stop_exposure(self, id_):
        self._call("ASIStopExposure", id_)

    def exposure_status(self, id_):
        v = ctypes.c_int()
        self._call("ASIGetExpStatus", id_, ctypes.byref(v))
        return v.value

    def download(self, id_, buf):
        """The finished frame into buf (a writable bytes-like object of exactly width * height * 2 bytes).
        Doesn't take the SDK's lock: a 26 MP frame takes a second or more over USB."""
        addr = ctypes.addressof(ctypes.c_char.from_buffer(buf))
        r = self._dll.ASIGetDataAfterExp(id_, addr, len(buf))
        if r != SUCCESS:
            raise AsiError(r, "ASIGetDataAfterExp")

    def pulse_on(self, id_, direction):
        self._call("ASIPulseGuideOn", id_, direction)

    def pulse_off(self, id_, direction):
        self._call("ASIPulseGuideOff", id_, direction)
