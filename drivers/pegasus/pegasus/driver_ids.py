"""The USB IDs (VID, PID) Pegasus' power boxes use."""
FTDI = frozenset({(0x0403, 0x6015), (0x0403, 0x6001)})     # an ordinary FTDI chip, used by other makers too
V3 = frozenset({(0x303A, 0x9005)})                         # the Ultimate Powerbox v3's own
