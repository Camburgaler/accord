"""Path-safety and atomic output helpers for Accord's data tools."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from typing import Any, Iterable


def path_identity(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def paths_alias(first: str, second: str) -> bool:
    if path_identity(first) == path_identity(second):
        return True
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _remove_file(path: str | None) -> None:
    if path is None:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _stage_bytes(destination: str, payload: bytes) -> str:
    directory = os.path.dirname(destination)
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix="." + os.path.basename(destination) + ".",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(descriptor, "wb") as target:
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        digest = hashlib.sha256()
        size = 0
        with open(temporary, "rb") as written:
            for block in iter(lambda: written.read(1024 * 1024), b""):
                size += len(block)
                digest.update(block)
        if size != len(payload) or digest.hexdigest() != hashlib.sha256(payload).hexdigest():
            raise OSError(f"output readback mismatch for {destination}")
        return temporary
    except BaseException:
        _remove_file(temporary)
        raise


def _backup_path(destination: str) -> str:
    descriptor, backup = tempfile.mkstemp(
        prefix="." + os.path.basename(destination) + ".",
        suffix=".backup",
        dir=os.path.dirname(destination),
    )
    os.close(descriptor)
    os.unlink(backup)
    return backup


def write_bytes_atomic_many(items: Iterable[tuple[str, bytes]]) -> None:
    prepared = [(os.path.abspath(path), payload) for path, payload in items]
    for index, (path, _) in enumerate(prepared):
        for other, _ in prepared[index + 1:]:
            if paths_alias(path, other):
                raise ValueError(f"output paths alias each other: {path} and {other}")
    staged: list[tuple[str, str]] = []
    committed: list[tuple[str, str | None]] = []
    in_flight: tuple[str, str | None] | None = None
    try:
        for destination, payload in prepared:
            staged.append((destination, _stage_bytes(destination, payload)))
        for destination, temporary in staged:
            backup = _backup_path(destination) if os.path.exists(destination) else None
            in_flight = (destination, backup)
            if backup is not None:
                os.replace(destination, backup)
            os.replace(temporary, destination)
            committed.append((destination, backup))
            in_flight = None
    except BaseException as error:
        rollback_errors = []
        rollback = ([in_flight] if in_flight is not None else []) + list(reversed(committed))
        for destination, backup in rollback:
            try:
                if backup is not None and os.path.exists(backup):
                    _remove_file(destination)
                    os.replace(backup, destination)
                elif backup is None:
                    _remove_file(destination)
            except OSError as rollback_error:
                rollback_errors.append(f"{destination} (backup {backup}): {rollback_error}")
        for _, temporary in staged:
            _remove_file(temporary)
        if rollback_errors:
            raise RuntimeError(f"output rollback failed; backups preserved: {rollback_errors}") from error
        raise
    for _, backup in committed:
        _remove_file(backup)


def write_bytes_atomic(path: str, payload: bytes) -> None:
    write_bytes_atomic_many([(path, payload)])


def _json_payload(value: Any, pretty: bool) -> bytes:
    if pretty:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          indent=2, allow_nan=False)
    else:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    return (text + "\n").encode("utf-8")


def write_json_atomic_many(items: Iterable[tuple[str, Any]]) -> None:
    write_bytes_atomic_many((path, _json_payload(value, False)) for path, value in items)


def write_json_atomic(path: str, value: Any, pretty: bool = False) -> None:
    write_bytes_atomic(path, _json_payload(value, pretty))
