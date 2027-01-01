from __future__ import annotations

from dataclasses import dataclass

from .binary import FormatError, Reader
from .codecs import decompress_dcx
from .regulation import Bnd4


@dataclass(frozen=True)
class FmgTable:
    name: str
    entries: dict[int, str]
    entry_offsets: dict[int, int]


def parse_fmg(data: bytes, name: str = "FMG") -> FmgTable:
    reader = Reader(data, name)
    base = 0
    if reader.u8(0) != 0:
        base = 16
        reader.require(base, 0x30, "header")
    if reader.u8(base) != 0 or reader.u8(base + 1) != 0:
        raise FormatError(f"{name}: unsupported FMG header or byte order")
    version = reader.u8(base + 2)
    if version != 2:
        raise FormatError(f"{name}: only 64-bit FMG version 2 is supported")
    unicode = reader.u8(base + 8) != 0
    if not unicode:
        raise FormatError(f"{name}: non-Unicode FMG is not supported")
    group_count = reader.i32(base + 0x0C)
    string_count = reader.i32(base + 0x10)
    if group_count < 0 or string_count < 0 or group_count > 10_000_000 or string_count > 10_000_000:
        raise FormatError(f"{name}: invalid FMG counts")
    string_offsets_offset = reader.i64(base + 0x18) + base
    groups_offset = base + 0x28
    reader.require(groups_offset, group_count * 16, "FMG groups")
    reader.require(string_offsets_offset, string_count * 8, "FMG string offsets")
    entries: dict[int, str] = {}
    entry_offsets: dict[int, int] = {}
    for group_index in range(group_count):
        group = groups_offset + group_index * 16
        offset_index = reader.i32(group)
        first_id = reader.i32(group + 4)
        last_id = reader.i32(group + 8)
        if offset_index < 0 or last_id < first_id:
            raise FormatError(f"{name}: invalid FMG group {group_index}")
        count = last_id - first_id + 1
        if count > string_count or offset_index + count > string_count:
            raise FormatError(f"{name}: FMG group {group_index} exceeds string table")
        for index in range(count):
            string_id = first_id + index
            offset_position = string_offsets_offset + (offset_index + index) * 8
            string_offset = reader.i64(offset_position) + base
            if string_offset == base:
                continue
            text = reader.utf16_z(string_offset)
            if string_id in entries and entries[string_id] != text:
                raise FormatError(f"{name}: conflicting duplicate text ID {string_id}")
            entries[string_id] = text
            entry_offsets[string_id] = string_offset
    return FmgTable(name, entries, entry_offsets)


def load_msgbnd(data: bytes, oodle=None) -> dict[str, FmgTable]:
    content = decompress_dcx(data, oodle)
    bundle = Bnd4(content, oodle, "msgbnd")
    tables = {}
    for entry in bundle.entries:
        normalized = entry.name.replace("\\", "/").rsplit("/", 1)[-1]
        if not normalized.lower().endswith(".fmg"):
            continue
        name = normalized[:-4]
        table = parse_fmg(bundle.read(entry), name)
        if name in tables:
            raise FormatError(f"duplicate FMG table {name}")
        tables[name] = table
    return tables


def merge_tables(bundles: list[dict[str, FmgTable]]) -> dict[str, dict[int, str]]:
    merged: dict[str, dict[int, str]] = {}
    for bundle in bundles:
        for name, table in bundle.items():
            base_name = name.split("_dlc")[0]
            merged.setdefault(base_name, {}).update(table.entries)
    return merged
