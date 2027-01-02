from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterator

from .binary import FormatError, Reader


@dataclass(frozen=True)
class Parameter:
    instruction_index: int
    target_start_byte: int
    source_start_byte: int
    byte_count: int
    unknown_id: int
    offset: int


@dataclass(frozen=True)
class Instruction:
    bank: int
    id: int
    args: bytes
    offset: int
    args_offset: int
    layer_offset: int

    def words(self, signed: bool = False) -> Iterator[tuple[int, int]]:
        fmt = "<i" if signed else "<I"
        for offset in range(0, len(self.args) - 3, 4):
            yield offset, struct.unpack_from(fmt, self.args, offset)[0]

    def u32(self, offset: int) -> int:
        if offset < 0 or offset + 4 > len(self.args):
            raise FormatError("EMEVD instruction argument outside payload")
        return struct.unpack_from("<I", self.args, offset)[0]

    def i32(self, offset: int) -> int:
        if offset < 0 or offset + 4 > len(self.args):
            raise FormatError("EMEVD instruction argument outside payload")
        return struct.unpack_from("<i", self.args, offset)[0]


@dataclass(frozen=True)
class Event:
    id: int
    rest_behavior: int
    instructions: tuple[Instruction, ...]
    parameters: tuple[Parameter, ...]
    offset: int


class Emevd:
    def __init__(self, data: bytes, label: str = "EMEVD", max_events: int = 100000,
                 max_instructions: int = 2000000, max_arg_bytes: int = 64 * 1024 * 1024):
        self.data = data
        reader = Reader(data, label)
        if reader.slice(0, 4, "magic") != b"EVD\0":
            raise FormatError(f"{label}: invalid magic")
        if reader.u8(4) != 0:
            raise FormatError(f"{label}: big-endian EMEVD is not supported")
        wide = reader.u8(5) == 0xFF
        if not wide:
            raise FormatError(f"{label}: only 64-bit EMEVD offsets are supported")
        self.unicode = reader.u8(6) != 0
        self.sekiro_flags = reader.u8(7) == 0xFF
        self.version = reader.i32(8)
        if self.version not in (0xCC, 0xCD):
            raise FormatError(f"{label}: unsupported version 0x{self.version:x}")
        self.file_size = reader.i32(12)
        cursor = 16
        values = []
        for _ in range(16):
            values.append(reader.i64(cursor))
            cursor += 8
        (self.event_count, self.events_offset, self.instruction_count,
         self.instructions_offset, self.unknown_count, self.unknown_offset,
         self.layer_count, self.layers_offset, self.parameter_count,
         self.parameters_offset, self.linked_file_count, self.linked_files_offset,
         self.arguments_length, self.arguments_offset, self.strings_length,
         self.strings_offset) = values
        if not (0 <= self.event_count <= max_events):
            raise FormatError(f"{label}: invalid event count {self.event_count}")
        if not (0 <= self.instruction_count <= max_instructions):
            raise FormatError(f"{label}: invalid instruction count {self.instruction_count}")
        if self.arguments_length < 0 or self.arguments_length > max_arg_bytes:
            raise FormatError(f"{label}: invalid argument data length")
        reader.require(self.arguments_offset, self.arguments_length, "argument data")
        reader.require(self.events_offset, self.event_count * 48, "event headers")
        self.events = []
        total_instructions = 0
        total_parameters = 0
        for event_index in range(self.event_count):
            offset = self.events_offset + event_index * 48
            event_id = reader.i64(offset)
            instruction_count = reader.i64(offset + 8)
            instructions_relative = reader.i64(offset + 16)
            parameter_count = reader.i64(offset + 24)
            parameters_relative = reader.i64(offset + 32)
            rest_behavior = reader.u32(offset + 40)
            if not (0 <= instruction_count <= max_instructions):
                raise FormatError(f"{label}: invalid instruction count in event {event_id}")
            if not (0 <= parameter_count <= max_instructions):
                raise FormatError(f"{label}: invalid parameter count in event {event_id}")
            total_instructions += instruction_count
            total_parameters += parameter_count
            if total_instructions > max_instructions or total_parameters > max_instructions:
                raise FormatError(f"{label}: aggregate event data exceeds limit")
            instructions = []
            if instruction_count:
                if instructions_relative < 0:
                    raise FormatError(f"{label}: negative instruction offset in event {event_id}")
                start = self.instructions_offset + instructions_relative
                reader.require(start, instruction_count * 32, "instruction headers")
                for instruction_index in range(instruction_count):
                    instruction_offset = start + instruction_index * 32
                    bank = reader.i32(instruction_offset)
                    instruction_id = reader.i32(instruction_offset + 4)
                    args_length = reader.i64(instruction_offset + 8)
                    args_relative = reader.i64(instruction_offset + 16)
                    layer_offset = reader.i64(instruction_offset + 24)
                    if args_length < 0 or args_length > max_arg_bytes:
                        raise FormatError(f"{label}: invalid instruction argument length")
                    if args_length:
                        if args_relative < 0:
                            raise FormatError(f"{label}: negative argument offset")
                        args_offset = self.arguments_offset + args_relative
                        args = reader.slice(args_offset, args_length, "instruction arguments")
                    else:
                        args_offset = -1
                        args = b""
                    instructions.append(Instruction(
                        bank, instruction_id, args, instruction_offset,
                        args_offset, layer_offset,
                    ))
            parameters = []
            if parameter_count:
                if parameters_relative < 0:
                    raise FormatError(f"{label}: negative parameter offset in event {event_id}")
                start = self.parameters_offset + parameters_relative
                reader.require(start, parameter_count * 32, "parameter headers")
                for parameter_index in range(parameter_count):
                    parameter_offset = start + parameter_index * 32
                    parameters.append(Parameter(
                        reader.i64(parameter_offset),
                        reader.i64(parameter_offset + 8),
                        reader.i64(parameter_offset + 16),
                        reader.i32(parameter_offset + 24),
                        reader.i32(parameter_offset + 28),
                        parameter_offset,
                    ))
            self.events.append(Event(
                event_id, rest_behavior, tuple(instructions), tuple(parameters), offset,
            ))
        if total_instructions != self.instruction_count:
            raise FormatError(
                f"{label}: instruction count mismatch: header {self.instruction_count}, events {total_instructions}"
            )
        if total_parameters != self.parameter_count:
            raise FormatError(
                f"{label}: parameter count mismatch: header {self.parameter_count}, events {total_parameters}"
            )

    def calls(self, bank: int, instruction_id: int, target_event: int | None = None) -> Iterator[tuple[Event, int, Instruction]]:
        for event in self.events:
            for index, instruction in enumerate(event.instructions):
                if instruction.bank != bank or instruction.id != instruction_id:
                    continue
                if target_event is not None:
                    if len(instruction.args) < 8 or instruction.u32(4) != target_event:
                        continue
                yield event, index, instruction
