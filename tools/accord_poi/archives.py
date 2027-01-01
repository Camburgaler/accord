from __future__ import annotations

import hashlib
import os
import struct
from dataclasses import dataclass
from typing import Iterable

from .binary import FormatError, Reader

MASK64 = (1 << 64) - 1
ARCHIVE_NAMES = ("Data0", "Data1", "Data2", "Data3", "DLC")

# Public archive keys published by the Souls modding community. These are not
# secrets; the BHD format uses the public RSA operation to encode its index.
ARCHIVE_KEYS = {
    "Data0": """-----BEGIN RSA PUBLIC KEY-----
MIIBCwKCAQEA9Rju2whruXDVQZpfylVEPeNxm7XgMHcDyaaRUIpXQE0qEo+6Y36L
P0xpFvL0H0kKxHwpuISsdgrnMHJ/yj4S61MWzhO8y4BQbw/zJehhDSRCecFJmFBz
3I2JC5FCjoK+82xd9xM5XXdfsdBzRiSghuIHL4qk2WZ/0f/nK5VygeWXn/oLeYBL
jX1S8wSSASza64JXjt0bP/i6mpV2SLZqKRxo7x2bIQrR1yHNekSF2jBhZIgcbtMB
xjCywn+7p954wjcfjxB5VWaZ4hGbKhi1bhYPccht4XnGhcUTWO3NmJWslwccjQ4k
sutLq3uRjLMM0IeTkQO6Pv8/R7UNFtdCWwIERzH8IQ==
-----END RSA PUBLIC KEY-----""",
    "Data1": """-----BEGIN RSA PUBLIC KEY-----
MIIBCwKCAQEAxaBCHQJrtLJiJNdG9nq3deA9sY4YCZ4dbTOHO+v+YgWRMcE6iK6o
ZIJq+nBMUNBbGPmbRrEjkkH9M7LAypAFOPKC6wMHzqIMBsUMuYffulBuOqtEBD11
CAwfx37rjwJ+/1tnEqtJjYkrK9yyrIN6Y+jy4ftymQtjk83+L89pvMMmkNeZaPON
4O9q5M9PnFoKvK8eY45ZV/Jyk+Pe+xc6+e4h4cx8ML5U2kMM3VDAJush4z/05hS3
/bC4B6K9+7dPwgqZgKx1J7DBtLdHSAgwRPpijPeOjKcAa2BDaNp9Cfon70oC+ZCB
+HkQ7FjJcF7KaHsH5oHvuI7EZAl2XTsLEQIENa/2JQ==
-----END RSA PUBLIC KEY-----""",
    "Data2": """-----BEGIN RSA PUBLIC KEY-----
MIIBDAKCAQEA0iDVVQ230RgrkIHJNDgxE7I/2AaH6Li1Eu9mtpfrrfhfoK2e7y4O
WU+lj7AGI4GIgkWpPw8JHaV970Cr6+sTG4Tr5eMQPxrCIH7BJAPCloypxcs2BNfT
GXzm6veUfrGzLIDp7wy24lIA8r9ZwUvpKlN28kxBDGeCbGCkYeSVNuF+R9rN4OAM
RYh0r1Q950xc2qSNloNsjpDoSKoYN0T7u5rnMn/4mtclnWPVRWU940zr1rymv4Jc
3umNf6cT1XqrS1gSaK1JWZfsSeD6Dwk3uvquvfY6YlGRygIlVEMAvKrDRMHylsLt
qqhYkZNXMdy0NXopf1rEHKy9poaHEmJldwIFAP////8=
-----END RSA PUBLIC KEY-----""",
    "Data3": """-----BEGIN RSA PUBLIC KEY-----
MIIBCwKCAQEAvRRNBnVq3WknCNHrJRelcEA2v/OzKlQkxZw1yKll0Y2Kn6G9ts94
SfgZYbdFCnIXy5NEuyHRKrxXz5vurjhrcuoYAI2ZUhXPXZJdgHywac/i3S/IY0V/
eDbqepyJWHpP6I565ySqlol1p/BScVjbEsVyvZGtWIXLPDbx4EYFKA5B52uK6Gdz
4qcyVFtVEhNoMvg+EoWnyLD7EUzuB2Khl46CuNictyWrLlIHgpKJr1QD8a0ld0PD
PHDZn03q6QDvZd23UW2d9J+/HeBt52j08+qoBXPwhndZsmPMWngQDaik6FM7EVRQ
etKPi6h5uprVmMAS5wR/jQIVTMpTj/zJdwIEXszeQw==
-----END RSA PUBLIC KEY-----""",
    "DLC": """-----BEGIN RSA PUBLIC KEY-----
MIIBCwKCAQEAmYJ/5GJU4boJSvZ81BFOHYTGdBWPHnWYly3yWo01BYjGRnz8NTkz
DHUxsbjIgtG5XqsQfZstZILQ97hgSI5AaAoCGrT8sn0PeXg2i0mKwL21gRjRUdvP
Dp1Y+7hgrGwuTkjycqqsQ/qILm4NvJHvGRd7xLOJ9rs2zwYhceRVrq9XU2AXbdY4
pdCQ3+HuoaFiJ0dW0ly5qdEXjbSv2QEYe36nWCtsd6hEY9LjbBX8D1fK3D2c6C0g
NdHJGH2iEONUN6DMK9t0v2JBnwCOZQ7W+Gt7SpNNrkx8xKEM8gH9na10g9ne11Mi
O1FnLm8i4zOxVdPHQBKICkKcGS1o3C2dfwIEXw/f3w==
-----END RSA PUBLIC KEY-----""",
}


def path_hash(path: str) -> int:
    normalized = path.strip().replace("\\", "/").lower()
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    value = 0
    for character in normalized:
        value = (value * 0x85 + ord(character)) & MASK64
    return value


def _rsa_numbers(pem: str) -> tuple[int, int]:
    try:
        from Crypto.PublicKey import RSA
    except ImportError as exc:
        raise RuntimeError("archive generation requires the 'pycryptodome' package") from exc
    key = RSA.import_key(pem)
    return key.n, key.e


def decrypt_bhd(encrypted: bytes, pem: str) -> bytes:
    modulus, exponent = _rsa_numbers(pem)
    block_size = (modulus.bit_length() + 7) // 8
    output_size = block_size - 1
    if block_size <= 1 or len(encrypted) % block_size:
        raise FormatError(f"invalid encrypted BHD length {len(encrypted)}")
    output = bytearray()
    for offset in range(0, len(encrypted), block_size):
        value = int.from_bytes(encrypted[offset:offset + block_size], "big")
        decoded = pow(value, exponent, modulus)
        try:
            output.extend(decoded.to_bytes(output_size, "big"))
        except OverflowError as exc:
            raise FormatError("RSA-decoded BHD block exceeds its output width") from exc
    return bytes(output)


@dataclass(frozen=True)
class ArchiveEntry:
    path_hash: int
    padded_size: int
    unpadded_size: int
    offset: int
    aes_key: bytes | None
    aes_ranges: tuple[tuple[int, int], ...]
    archive: str

    @property
    def size(self) -> int:
        return self.unpadded_size if self.unpadded_size > 0 else self.padded_size


def parse_bhd5(data: bytes, archive: str) -> list[ArchiveEntry]:
    reader = Reader(data, f"{archive}.bhd")
    if reader.slice(0, 4, "magic") != b"BHD5":
        raise FormatError(f"{archive}: invalid BHD5 magic")
    wide = reader.i32(0x14) == 0 and reader.i32(0x1C) == 0
    cursor = 0x10
    if wide:
        bucket_count = reader.i64(cursor)
        buckets_offset = reader.i64(cursor + 8)
        cursor += 16
    else:
        bucket_count = reader.i32(cursor)
        buckets_offset = reader.i32(cursor + 4)
        cursor += 8
    salt_size = reader.i32(cursor)
    if bucket_count < 0 or bucket_count > 1_000_000 or salt_size < 0:
        raise FormatError(f"{archive}: invalid BHD5 header counts")
    buckets = []
    cursor = buckets_offset
    for _ in range(bucket_count):
        count = reader.i32(cursor)
        cursor += 4
        if wide:
            cursor += 4
            offset = reader.i64(cursor)
            cursor += 8
        else:
            offset = reader.i32(cursor)
            cursor += 4
        if count < 0 or count > 10_000_000:
            raise FormatError(f"{archive}: invalid bucket entry count {count}")
        buckets.append((count, offset))
    entries = []
    for count, offset in buckets:
        cursor = offset
        for _ in range(count):
            hash_value = reader.u64(cursor)
            padded = reader.i32(cursor + 8)
            unpadded = reader.i32(cursor + 12)
            data_offset = reader.i64(cursor + 16)
            aes_offset = reader.i64(cursor + 32)
            cursor += 40
            if padded < 0 or unpadded < 0 or data_offset < 0:
                raise FormatError(f"{archive}: negative archive entry field")
            key = None
            ranges = []
            if aes_offset:
                key = reader.slice(aes_offset, 16, "AES key")
                range_count = reader.i32(aes_offset + 16)
                if range_count < 0 or range_count > 1024:
                    raise FormatError(f"{archive}: invalid AES range count")
                cursor_aes = aes_offset + 20
                for _ in range(range_count):
                    start = reader.i64(cursor_aes)
                    end = reader.i64(cursor_aes + 8)
                    cursor_aes += 16
                    ranges.append((start, end))
            entries.append(ArchiveEntry(
                hash_value, padded, unpadded, data_offset, key,
                tuple(ranges), archive,
            ))
    return entries


def _decrypt_ranges(data: bytearray, key: bytes, ranges: Iterable[tuple[int, int]]) -> None:
    try:
        from Crypto.Cipher import AES
    except ImportError as exc:
        raise RuntimeError("archive generation requires the 'pycryptodome' package") from exc
    cipher = AES.new(key, AES.MODE_ECB)
    for start, end in ranges:
        if start < 0 or end < 0 or start == end:
            continue
        length = (end - start) & ~0xF
        if length <= 0:
            continue
        if start + length > len(data):
            raise FormatError("archive AES range outside entry")
        data[start:start + length] = cipher.decrypt(bytes(data[start:start + length]))


def archive_input_paths(game_dir: str, archives: Iterable[str] = ARCHIVE_NAMES) -> list[str]:
    paths = []
    for name in archives:
        bhd_path = os.path.join(game_dir, name + ".bhd")
        bdt_path = os.path.join(game_dir, name + ".bdt")
        if not os.path.exists(bhd_path) and not os.path.exists(bdt_path):
            continue
        if not os.path.exists(bhd_path) or not os.path.exists(bdt_path):
            raise FileNotFoundError(f"{name}: BHD/BDT pair is incomplete")
        paths.extend((bhd_path, bdt_path))
    return paths


class GameArchives:
    """Archive-only reader; loose mod files are deliberately not consulted."""

    def __init__(self, game_dir: str, archives: Iterable[str] = ARCHIVE_NAMES):
        self.game_dir = game_dir
        self.by_hash: dict[int, list[ArchiveEntry]] = {}
        self.headers: dict[str, dict] = {}
        self.input_paths: list[str] = []
        self._files = {}
        self._bhd_files = []
        try:
            for name in archives:
                bhd_path = os.path.join(game_dir, name + ".bhd")
                bdt_path = os.path.join(game_dir, name + ".bdt")
                if not os.path.exists(bhd_path) and not os.path.exists(bdt_path):
                    continue
                if not os.path.exists(bhd_path) or not os.path.exists(bdt_path):
                    raise FileNotFoundError(f"{name}: BHD/BDT pair is incomplete")
                if name not in ARCHIVE_KEYS:
                    raise RuntimeError(f"{name}: no public archive key is configured")
                bhd_handle = open(bhd_path, "rb")
                try:
                    bdt_handle = open(bdt_path, "rb")
                except BaseException:
                    bhd_handle.close()
                    raise
                self._bhd_files.append(bhd_handle)
                self._files[name] = bdt_handle
                self.input_paths.extend((bhd_path, bdt_path))
                encrypted = bhd_handle.read()
                decrypted = decrypt_bhd(encrypted, ARCHIVE_KEYS[name])
                entries = parse_bhd5(decrypted, name)
                for entry in entries:
                    self.by_hash.setdefault(entry.path_hash, []).append(entry)
                self.headers[name] = {
                    "path": name + ".bhd",
                    "sha256": hashlib.sha256(encrypted).hexdigest(),
                    "size": len(encrypted),
                    "decryptedSha256": hashlib.sha256(decrypted).hexdigest(),
                    "entryCount": len(entries),
                }
        except BaseException:
            self.close()
            raise

    def candidates(self, path: str) -> list[ArchiveEntry]:
        return list(self.by_hash.get(path_hash(path), []))

    def has(self, path: str) -> bool:
        return bool(self.candidates(path))

    def read(self, path: str, archive: str | None = None) -> tuple[bytes, ArchiveEntry]:
        candidates = self.candidates(path)
        if archive is not None:
            candidates = [entry for entry in candidates if entry.archive == archive]
        if not candidates:
            suffix = f" in {archive}" if archive else ""
            raise KeyError(f"{path} not present{suffix}")
        if len(candidates) > 1:
            raise FormatError(f"{path}: ambiguous archive entries: {[e.archive for e in candidates]}")
        entry = candidates[0]
        handle = self._files.get(entry.archive)
        if handle is None:
            handle = open(os.path.join(self.game_dir, entry.archive + ".bdt"), "rb")
            self._files[entry.archive] = handle
        handle.seek(entry.offset)
        data = bytearray(handle.read(entry.padded_size))
        if len(data) != entry.padded_size:
            raise FormatError(f"{path}: short archive read")
        if entry.aes_key:
            _decrypt_ranges(data, entry.aes_key, entry.aes_ranges)
        return bytes(data[:entry.size]), entry

    @staticmethod
    def _stat_fields(stat: os.stat_result) -> dict:
        return {
            field: getattr(stat, field)
            for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        }

    def snapshot_report(self) -> list[dict]:
        handles = [(handle.name, handle) for handle in self._bhd_files]
        handles.extend(
            (os.path.join(self.game_dir, name + ".bdt"), handle)
            for name, handle in self._files.items()
        )
        report = []
        for path, handle in handles:
            path_stat = self._stat_fields(os.stat(path))
            handle_stat = self._stat_fields(os.fstat(handle.fileno()))
            report.append({
                "path": path,
                "pathStat": path_stat,
                "handleStat": handle_stat,
                "sameFile": all(path_stat[field] == handle_stat[field]
                                for field in ("st_dev", "st_ino")),
            })
        return sorted(report, key=lambda row: row["path"])

    def close(self) -> None:
        for handle in self._files.values():
            handle.close()
        self._files.clear()
        for handle in self._bhd_files:
            handle.close()
        self._bhd_files.clear()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
