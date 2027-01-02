from __future__ import annotations

import struct
from typing import Any


class FormatError(ValueError):
    """Raised when a game file violates the expected binary layout."""


class Reader:
    def __init__(self, data: bytes, label: str = "file"):
        self.data = data
        self.label = label

    def require(self, offset: int, size: int, label: str = "data") -> None:
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise FormatError(
                f"{self.label}: {label} outside file at 0x{offset:x} "
                f"(size 0x{size:x}, file 0x{len(self.data):x})"
            )

    def unpack(self, fmt: str, offset: int, label: str = "field") -> tuple[Any, ...]:
        size = struct.calcsize(fmt)
        self.require(offset, size, label)
        return struct.unpack_from(fmt, self.data, offset)

    def slice(self, offset: int, size: int, label: str = "data") -> bytes:
        self.require(offset, size, label)
        return self.data[offset:offset + size]

    def u8(self, offset: int) -> int:
        return self.unpack("<B", offset)[0]

    def i8(self, offset: int) -> int:
        return self.unpack("<b", offset)[0]

    def u16(self, offset: int) -> int:
        return self.unpack("<H", offset)[0]

    def i16(self, offset: int) -> int:
        return self.unpack("<h", offset)[0]

    def u32(self, offset: int) -> int:
        return self.unpack("<I", offset)[0]

    def i32(self, offset: int) -> int:
        return self.unpack("<i", offset)[0]

    def u64(self, offset: int) -> int:
        return self.unpack("<Q", offset)[0]

    def i64(self, offset: int) -> int:
        return self.unpack("<q", offset)[0]

    def f32(self, offset: int) -> float:
        return self.unpack("<f", offset)[0]

    def vec3(self, offset: int) -> tuple[float, float, float]:
        return self.unpack("<3f", offset, "vector")

    def varint(self, offset: int, wide: bool) -> tuple[int, int]:
        if wide:
            return self.i64(offset), 8
        return self.i32(offset), 4

    def ascii_z(self, offset: int, limit: int = 4096, encoding: str = "ascii") -> str:
        self.require(offset, 1, "string")
        end = self.data.find(b"\0", offset, min(len(self.data), offset + limit))
        if end < 0:
            raise FormatError(f"{self.label}: unterminated string at 0x{offset:x}")
        try:
            return self.data[offset:end].decode(encoding)
        except UnicodeDecodeError as exc:
            raise FormatError(f"{self.label}: invalid string at 0x{offset:x}: {exc}") from exc

    def utf16_z(self, offset: int, max_bytes: int = 65536) -> str:
        self.require(offset, 2, "UTF-16 string")
        end = offset
        limit = min(len(self.data), offset + max_bytes)
        while end + 1 < limit and self.data[end:end + 2] != b"\0\0":
            end += 2
        if end + 1 >= limit or self.data[end:end + 2] != b"\0\0":
            raise FormatError(f"{self.label}: unterminated UTF-16 string at 0x{offset:x}")
        try:
            return self.data[offset:end].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise FormatError(f"{self.label}: invalid UTF-16 string at 0x{offset:x}: {exc}") from exc
