from __future__ import annotations

import hashlib
import json
import os
import struct
from dataclasses import dataclass
from typing import Any, Iterable

from .binary import FormatError, Reader
from .codecs import Oodle, decompress_dcx

REGULATION_KEY = bytes.fromhex(
    "99BFFC366A6BC8C6F5827D093602D676C42892A01C207FB024D3AF4E493FEF99"
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decrypt_regulation(path: str) -> bytes:
    try:
        from Crypto.Cipher import AES
    except ImportError as exc:
        raise RuntimeError("regulation generation requires the 'pycryptodome' package") from exc
    with open(path, "rb") as source:
        data = source.read()
    if len(data) < 32:
        raise FormatError("regulation.bin is too small")
    ciphertext = data[16:]
    ciphertext = ciphertext[:len(ciphertext) - (len(ciphertext) % 16)]
    return AES.new(REGULATION_KEY, AES.MODE_CBC, data[:16]).decrypt(ciphertext)


def _reverse_bits(value: int) -> int:
    return int(f"{value:08b}"[::-1], 2)


@dataclass(frozen=True)
class BndEntry:
    index: int
    name: str
    id: int
    data_offset: int
    size: int
    uncompressed_size: int
    flags: int


class Bnd4:
    def __init__(self, data: bytes, oodle=None, label: str = "BND4"):
        self.data = data
        self.oodle = oodle
        reader = Reader(data, label)
        if reader.slice(0, 4, "magic") != b"BND4":
            raise FormatError(f"{label}: invalid magic")
        if reader.u8(0x09) != 0:
            raise FormatError(f"{label}: big-endian BND4 is not supported")
        self.file_count = reader.i32(0x0C)
        if self.file_count < 0 or self.file_count > 1_000_000:
            raise FormatError(f"{label}: invalid file count")
        if reader.i64(0x10) != 0x40:
            raise FormatError(f"{label}: unexpected header size")
        self.version = reader.slice(0x18, 8).rstrip(b"\0").decode("latin1")
        self.file_header_size = reader.i64(0x20)
        self.unicode = reader.u8(0x30) != 0
        raw_format = reader.u8(0x31)
        bit_big_endian = reader.u8(0x0A) == 0
        reverse = bit_big_endian or ((raw_format & 1) != 0 and (raw_format & 0x80) == 0)
        self.format = _reverse_bits(raw_format) if not reverse else raw_format
        self.extended = reader.u8(0x32)
        self.entries = []
        cursor = 0x40
        for index in range(self.file_count):
            start = cursor
            flags = reader.u8(cursor)
            cursor += 8  # flags, three reserved bytes, and the reserved int32
            compressed_size = reader.i64(cursor)
            cursor += 8
            uncompressed_size = -1
            if self.format & 0x20:
                uncompressed_size = reader.i64(cursor)
                cursor += 8
            if self.format & 0x10:
                data_offset = reader.i64(cursor)
                cursor += 8
            else:
                data_offset = reader.u32(cursor)
                cursor += 4
            entry_id = -1
            if self.format & 0x02:
                entry_id = reader.i32(cursor)
                cursor += 4
            name = ""
            if self.format & 0x0C:
                name_offset = reader.u32(cursor)
                cursor += 4
                if name_offset:
                    name = (reader.utf16_z(name_offset) if self.unicode
                            else reader.ascii_z(name_offset, encoding="shift_jis"))
            if self.format == 0x04:
                cursor += 8
            if cursor - start != self.file_header_size:
                raise FormatError(
                    f"{label}: entry {index} header size {cursor - start} != {self.file_header_size}"
                )
            if compressed_size < 0 or data_offset < 0:
                raise FormatError(f"{label}: negative entry {index} offset or size")
            reader.require(data_offset, compressed_size, f"entry {index} data")
            self.entries.append(BndEntry(
                index, name, entry_id, data_offset, compressed_size,
                uncompressed_size, flags,
            ))

    def read(self, entry: BndEntry) -> bytes:
        raw = self.data[entry.data_offset:entry.data_offset + entry.size]
        return decompress_dcx(raw, self.oodle) if raw[:4] == b"DCX\0" else raw

    def by_short_name(self, name: str) -> BndEntry | None:
        normalized = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
        for entry in self.entries:
            candidate = entry.name.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if candidate == normalized or candidate == normalized + ".param":
                return entry
        return None


@dataclass(frozen=True)
class ParamRow:
    id: int
    name: str
    data: bytes
    data_offset: int

    @property
    def sha256(self) -> str:
        return sha256(self.data)


class Param:
    def __init__(self, data: bytes, name: str = "", expected_row_size: int | None = None):
        self.raw = data
        self.name = name
        reader = Reader(data, name or "param")
        reader.require(0, 0x30, "header")
        self.strings_offset = reader.u32(0x00)
        self.short_data_offset = reader.u16(0x04)
        self.paramdef_data_version = reader.u16(0x08)
        self.row_count = reader.u16(0x0A)
        self.format2d = reader.u8(0x2D)
        self.format2e = reader.u8(0x2E)
        self.paramdef_format_version = reader.u8(0x2F)
        self.wide = bool(self.format2d & 0x04)
        self.param_type = self._read_param_type(reader)
        self.rows = self._read_rows(reader, expected_row_size)
        self.row_size = len(self.rows[0].data) if self.rows else (expected_row_size or 0)
        self.by_id = {row.id: row for row in self.rows}
        if len(self.by_id) != len(self.rows):
            raise FormatError(f"{name}: duplicate param row IDs")

    def _read_param_type(self, reader: Reader) -> str:
        if self.format2d & 0x80:
            offset = reader.u64(0x10)
            return reader.ascii_z(offset, limit=256)
        return reader.ascii_z(0x0C, limit=32)

    def _read_rows(self, reader: Reader, expected_row_size: int | None) -> list[ParamRow]:
        entry_size = 24 if self.wide else 12
        base = 0x40 if self.wide else 0x30
        reader.require(base, self.row_count * entry_size, "row index")
        index = []
        for i in range(self.row_count):
            offset = base + i * entry_size
            if self.wide:
                row_id = reader.i32(offset)
                data_offset = reader.u64(offset + 8)
                name_offset = reader.u64(offset + 16)
            else:
                row_id = reader.i32(offset)
                data_offset = reader.u32(offset + 4)
                name_offset = reader.u32(offset + 8)
            index.append((row_id, data_offset, name_offset))
        offsets = sorted({item[1] for item in index})
        gaps = [b - a for a, b in zip(offsets, offsets[1:]) if b > a]
        if expected_row_size is not None:
            row_size = expected_row_size
            if any(gap != row_size for gap in gaps):
                raise FormatError(f"{self.name}: non-uniform row offsets for expected size {row_size}")
        elif gaps:
            row_size = min(gaps)
        else:
            raise FormatError(f"{self.name}: cannot infer row size without a layout")
        if row_size <= 0:
            raise FormatError(f"{self.name}: invalid row size {row_size}")
        rows = []
        for row_id, data_offset, name_offset in index:
            raw = reader.slice(data_offset, row_size, f"row {row_id}")
            name = reader.utf16_z(name_offset) if name_offset else ""
            rows.append(ParamRow(row_id, name, raw, data_offset))
        return rows


TYPE_FORMATS = {
    "s8": "b", "u8": "B", "dummy8": "B",
    "s16": "h", "u16": "H",
    "s32": "i", "u32": "I", "b32": "i",
    "f32": "f", "angle32": "f", "f64": "d",
}


@dataclass(frozen=True)
class LayoutField:
    offset: int
    bit_offset: int
    bits: int
    type: str
    count: int


class LayoutTable:
    def __init__(self, name: str, record: dict):
        self.name = name
        self.record = record
        self.fields = {
            field_name: LayoutField(
                value["offset"], value["bitOffset"], value["bits"],
                value["type"], value["count"],
            )
            for field_name, value in record["fields"].items()
        }

    def validate(self, table: Param) -> None:
        expected = self.record
        actual = {
            "rows": table.row_count,
            "rowSize": table.row_size,
            "dataVersion": table.paramdef_data_version,
            "paramType": table.param_type,
        }
        for key, value in actual.items():
            if expected[key] != value:
                raise FormatError(
                    f"{self.name}: {key} mismatch: layout {expected[key]!r}, actual {value!r}"
                )
        if expected["definitionRowSize"] != table.row_size:
            raise FormatError(f"{self.name}: definition and actual row sizes differ")

    def get(self, row: ParamRow | bytes, field_name: str) -> Any:
        data = row.data if isinstance(row, ParamRow) else row
        field = self.fields[field_name]
        if field.type.startswith("fixstr"):
            size = field.count * (2 if field.type == "fixstrW" else 1)
            return data[field.offset:field.offset + size]
        code = TYPE_FORMATS.get(field.type)
        if code is None:
            raise FormatError(f"{self.name}: unsupported field type {field.type}")
        size = struct.calcsize("<" + code)
        if field.offset < 0 or field.offset + size * field.count > len(data):
            raise FormatError(f"{self.name}: field {field_name} outside row")
        if field.bits:
            raw = struct.unpack_from("<" + code.upper(), data, field.offset)[0]
            return (raw >> field.bit_offset) & ((1 << field.bits) - 1)
        if field.count > 1:
            return struct.unpack_from("<" + code * field.count, data, field.offset)
        return struct.unpack_from("<" + code, data, field.offset)[0]

    def values(self, row: ParamRow | bytes, names: Iterable[str] | None = None) -> dict[str, Any]:
        return {name: self.get(row, name) for name in (names or self.fields)}


class Layouts:
    def __init__(self, path: str):
        with open(path, encoding="utf-8") as source:
            self.raw = json.load(source)
        self.tables = {
            name: LayoutTable(name, record)
            for name, record in self.raw["tables"].items()
        }

    def validate(self, params: dict[str, Param]) -> list[dict]:
        reports = []
        for name, layout in self.tables.items():
            if name not in params:
                raise FormatError(f"required param {name} is missing")
            layout.validate(params[name])
            reports.append({
                "name": name,
                "rows": params[name].row_count,
                "rowSize": params[name].row_size,
                "dataVersion": params[name].paramdef_data_version,
                "paramType": params[name].param_type,
                "definitionDataVersion": layout.record["definitionDataVersion"],
                "acceptedDefinitionDataVersionMismatch": (
                    layout.record["definitionDataVersion"] != params[name].paramdef_data_version
                ),
            })
        return reports


class Regulation:
    def __init__(self, game_dir: str, layouts: Layouts, oodle: Oodle | None = None):
        self.game_dir = game_dir
        self.path = os.path.join(game_dir, "regulation.bin")
        with open(self.path, "rb") as source:
            self.raw = source.read()
        self.raw_sha256 = sha256(self.raw)
        decrypted = decrypt_regulation(self.path)
        self.decrypted_sha256 = sha256(decrypted)
        self.content = decompress_dcx(decrypted, oodle)
        self.content_sha256 = sha256(self.content)
        self.bnd = Bnd4(self.content, oodle, "regulation.bin")
        self.params: dict[str, Param] = {}
        self.entry_reports = []
        for entry in self.bnd.entries:
            short = entry.name.replace("\\", "/").rsplit("/", 1)[-1]
            if short.endswith(".param"):
                short = short[:-6]
            if not short:
                continue
            expected = layouts.tables.get(short)
            data = self.bnd.read(entry)
            report = {
                "path": entry.name,
                "shortName": short,
                "contentSize": len(data),
                "contentSha256": sha256(data),
                "parsed": expected is not None,
            }
            if expected is not None:
                table = Param(data, short, expected.record["rowSize"])
                self.params[short] = table
                report.update({
                    "rowCount": table.row_count,
                    "rowSize": table.row_size,
                    "dataVersion": table.paramdef_data_version,
                    "paramType": table.param_type,
                })
            self.entry_reports.append(report)
        self.layout_reports = layouts.validate(self.params)

    def param(self, name: str) -> Param:
        return self.params[name]

    def layout(self, layouts: Layouts, name: str) -> LayoutTable:
        return layouts.tables[name]
