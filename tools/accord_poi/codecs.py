from __future__ import annotations

import ctypes
import os
import struct
import zlib
from typing import Callable

from .binary import FormatError, Reader

MAX_DECOMPRESSED_SIZE = 256 * 1024 * 1024
OODLE_NAMES = ("oo2core_6_win64.dll", "oo2core_8_win64.dll", "oo2core_9_win64.dll")


class Oodle:
    """Calls the Oodle decoder shipped with the user's game; nothing is vendored."""

    def __init__(self, game_dir: str):
        self.game_dir = game_dir
        self.loaded_path: str | None = None
        self._handle = None
        self._function = None

    def _load(self):
        if self._function is not None:
            return self._function
        candidates = [os.path.join(self.game_dir, name) for name in OODLE_NAMES]
        if os.name != "nt":
            shim = os.environ.get("ER_LINOODLE")
            candidates = [shim] if shim else []
        errors = []
        for path in candidates:
            try:
                self._handle = ctypes.WinDLL(path) if os.name == "nt" else ctypes.CDLL(path)
                self.loaded_path = path
                break
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        if self._handle is None:
            raise RuntimeError("could not load the game's Oodle decoder: " + "; ".join(errors))
        function = self._handle.OodleLZ_Decompress
        function.restype = ctypes.c_ssize_t
        function.argtypes = [
            ctypes.c_void_p, ctypes.c_ssize_t,
            ctypes.c_void_p, ctypes.c_ssize_t,
            ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_ssize_t,
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_ssize_t,
            ctypes.c_int,
        ]
        self._function = function
        return function

    def decompress(self, payload: bytes, expected_size: int) -> bytes:
        if expected_size < 0 or expected_size > MAX_DECOMPRESSED_SIZE:
            raise FormatError(f"invalid Oodle output size {expected_size}")
        function = self._load()
        output = ctypes.create_string_buffer(expected_size)
        result = function(
            payload, len(payload), output, expected_size,
            1, 0, 0,
            None, 0, None, None, None, 0,
            3,
        )
        if result != expected_size:
            raise FormatError(f"Oodle returned {result}, expected {expected_size}")
        return output.raw[:expected_size]


def _u32be(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise FormatError("DCX header outside file")
    return struct.unpack_from(">I", data, offset)[0]


def dcx_info(data: bytes) -> dict:
    if data[:4] != b"DCX\0":
        raise FormatError("not a DCX file")
    dcs = _u32be(data, 0x08)
    dcp = _u32be(data, 0x0C)
    if data[dcs:dcs + 4] != b"DCS\0" or data[dcp:dcp + 4] != b"DCP\0":
        raise FormatError("invalid DCX chunk offsets")
    return {
        "codec": data[dcp + 4:dcp + 8].decode("latin1"),
        "uncompressedSize": _u32be(data, dcs + 4),
        "compressedSize": _u32be(data, dcs + 8),
        "dcsOffset": dcs,
        "dcpOffset": dcp,
    }


def decompress_dcx(data: bytes, oodle: Oodle | Callable[[bytes, int], bytes] | None = None) -> bytes:
    if data[:4] != b"DCX\0":
        return data
    info = dcx_info(data)
    expected = info["uncompressedSize"]
    compressed = info["compressedSize"]
    if expected > MAX_DECOMPRESSED_SIZE:
        raise FormatError(f"DCX output size {expected} exceeds limit")
    dca = data.find(b"DCA\0", info["dcpOffset"])
    if dca < 0:
        raise FormatError("DCX has no DCA chunk")
    dca_size = _u32be(data, dca + 4)
    payload_offset = dca + dca_size
    if payload_offset < 0 or payload_offset + compressed > len(data):
        raise FormatError("DCX payload outside file")
    payload = data[payload_offset:payload_offset + compressed]
    codec = info["codec"]
    if codec == "DFLT":
        output = zlib.decompress(payload)
    elif codec == "KRAK":
        if oodle is None:
            raise RuntimeError("KRAK payload requires the game's Oodle decoder")
        output = oodle.decompress(payload, expected) if isinstance(oodle, Oodle) else oodle(payload, expected)
    elif codec == "ZSTD":
        try:
            import zstandard
        except ImportError as exc:
            raise RuntimeError("ZSTD payload requires the 'zstandard' package") from exc
        output = zstandard.ZstdDecompressor().decompress(
            payload, max_output_size=max(expected, 1)
        )
    else:
        raise FormatError(f"unsupported DCX codec {codec!r}")
    if len(output) != expected:
        raise FormatError(f"DCX output size {len(output)}, expected {expected}")
    return output
