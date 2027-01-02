#!/usr/bin/env python3
"""Generate Accord's deterministic static vanilla POI dataset from a game installation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os

from accord_poi.archives import GameArchives, archive_input_paths
from accord_poi.codecs import OODLE_NAMES, Oodle
from accord_poi.coordinates import LegacyConverter
from accord_poi.extract_emevd import EmevdIndex
from accord_poi.extract_msb import MsbExtractor
from accord_poi.extract_params import Names, ParamExtractor
from accord_poi.model import DatasetBuilder
from accord_poi.output import path_identity, paths_alias
from accord_poi.regulation import Layouts, Regulation

PACKAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accord_poi")
DEFAULT_MAP_LIST = os.path.join(PACKAGE_DIR, "vanilla-2.7.2-maps.tsv")
DEFAULT_EMEVD_LIST = os.path.join(PACKAGE_DIR, "vanilla-2.7.2-emevd.tsv")
DEFAULT_LAYOUTS = os.path.join(PACKAGE_DIR, "layouts.json")
VANILLA_REGULATION_SHA256 = "b8cdab84c0772f66811fdc5176a381877ca6657b37d420cc2c1562a90d63870e"
VANILLA_MAP_LIST_SHA256 = "a176642128871af4edf78dd723ba0db508ac7eaf098ddca3a2dd7e7e08582b9a"
VANILLA_EMEVD_LIST_SHA256 = "a7a31caabdbe7ee213438275d29e34305f0e6013ec18e5cf7c5d2c9e48b06c65"
VANILLA_LAYOUTS_SHA256 = "14f113dcd0e521c3c88d74b1e6361c329b9dcb2b3d1b836e5a6cc02fe43fbae0"


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def file_identity(path: str) -> tuple:
    stat = os.stat(path)
    return tuple(getattr(stat, field) for field in (
        "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns",
    ))


def read_list(path: str) -> list[list[str]]:
    with open(path, encoding="ascii") as source:
        return [line.rstrip("\n").split("\t") for line in source if line.strip()]


def validate_list_rows(rows: list[list[str]], expected_count: int, label: str) -> None:
    if len(rows) != expected_count:
        raise ValueError(f"expected the exhaustive {expected_count:,}-row {label} list, found {len(rows)}")
    if any(len(row) != 3 or not row[0] for row in rows):
        raise ValueError(f"{label} list contains a malformed row")
    identities = [row[0] for row in rows]
    if len(set(identities)) != len(identities):
        raise ValueError(f"{label} list contains duplicate identities")


def check_output_aliases(output_paths: list[str], input_paths) -> None:
    for index, output_path in enumerate(output_paths):
        for other in output_paths[index + 1:]:
            if paths_alias(output_path, other):
                raise ValueError(f"output paths alias each other: {output_path} and {other}")
        for input_path in input_paths:
            if paths_alias(output_path, input_path):
                raise ValueError(f"output path aliases an input: {output_path} and {input_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-dir", required=True)
    parser.add_argument("--game-version", required=True)
    parser.add_argument("--output", default=os.path.join("data", "pois", "vanilla-v1.json"))
    parser.add_argument("--accounting-output",
                        help="full-detail accounting sidecar; defaults to the output basename with .accounting.json")
    parser.add_argument("--full-audit-output",
                        help="optional scratch path for embedded full-detail POI/source audit")
    parser.add_argument("--map-list", default=DEFAULT_MAP_LIST)
    parser.add_argument("--emevd-list", default=DEFAULT_EMEVD_LIST)
    parser.add_argument("--layouts", default=DEFAULT_LAYOUTS)
    parser.add_argument("--expected-regulation-sha256", default=VANILLA_REGULATION_SHA256)
    parser.add_argument("--expected-map-list-sha256", default=VANILLA_MAP_LIST_SHA256)
    parser.add_argument("--expected-emevd-list-sha256", default=VANILLA_EMEVD_LIST_SHA256)
    parser.add_argument("--expected-layouts-sha256", default=VANILLA_LAYOUTS_SHA256)
    args = parser.parse_args()
    accounting_output = args.accounting_output or (
        os.path.splitext(args.output)[0] + ".accounting.json"
    )
    game_dir = os.path.abspath(args.game_dir)
    regulation_path = os.path.join(game_dir, "regulation.bin")
    executable_path = os.path.join(game_dir, "eldenring.exe")
    try:
        archive_paths = archive_input_paths(game_dir)
    except FileNotFoundError as error:
        parser.error(str(error))
    oodle_paths = [os.path.join(game_dir, name) for name in OODLE_NAMES
                   if os.path.isfile(os.path.join(game_dir, name))]
    if os.name != "nt" and os.environ.get("ER_LINOODLE"):
        oodle_paths.append(os.environ["ER_LINOODLE"])
    input_paths = ((regulation_path, executable_path, args.map_list, args.emevd_list, args.layouts)
                   + tuple(archive_paths) + tuple(oodle_paths))
    for path in input_paths:
        if not os.path.isfile(path):
            parser.error(f"required input does not exist: {path}")
    output_paths = [path for path in (
        args.output, accounting_output, args.full_audit_output,
    ) if path]
    try:
        check_output_aliases(output_paths, input_paths)
    except ValueError as error:
        parser.error(str(error))
    archive_identities = {path: file_identity(path) for path in archive_paths}
    expected_inputs = [
        (regulation_path, args.expected_regulation_sha256, "regulation"),
        (executable_path, None, "executable"),
        (args.map_list, args.expected_map_list_sha256, "map list"),
        (args.emevd_list, args.expected_emevd_list_sha256, "EMEVD list"),
        (args.layouts, args.expected_layouts_sha256, "layouts"),
    ]
    expected_inputs.extend((path, None, "archive BHD") for path in archive_paths
                           if path.endswith(".bhd"))
    expected_inputs.extend((path, None, "Oodle decoder") for path in oodle_paths)
    input_hashes = []
    for path, expected, label in expected_inputs:
        actual = file_sha256(path)
        if expected is not None and actual != expected:
            parser.error(
                f"{label} SHA-256 mismatch: expected {expected}, actual {actual}; "
                "refusing to label this as the validated vanilla dataset"
            )
        input_hashes.append((path, actual))
    input_hash_map = dict(input_hashes)
    regulation_sha256 = input_hashes[0][1]
    executable_sha256 = input_hashes[1][1]
    map_list_sha256 = input_hashes[2][1]
    emevd_list_sha256 = input_hashes[3][1]
    layouts_sha256 = input_hashes[4][1]
    map_rows = read_list(args.map_list)
    emevd_rows = read_list(args.emevd_list)
    try:
        validate_list_rows(map_rows, 1347, "MSB")
        validate_list_rows(emevd_rows, 587, "EMEVD")
    except ValueError as error:
        parser.error(str(error))

    builder = DatasetBuilder(args.game_version, regulation_sha256)
    builder.metadata["inputLists"] = {
        "msb": {"file": os.path.basename(args.map_list), "sha256": map_list_sha256, "rows": len(map_rows)},
        "emevd": {"file": os.path.basename(args.emevd_list), "sha256": emevd_list_sha256, "rows": len(emevd_rows)},
        "layouts": {"file": os.path.basename(args.layouts), "sha256": layouts_sha256},
    }
    builder.metadata["gameVersionProvenance"] = "user-supplied version string; executable SHA-256 is recorded independently"
    builder.add_source("executable", "eldenring.exe",
                       sha256=executable_sha256,
                       size=os.path.getsize(executable_path),
                       versionString=args.game_version)
    builder.add_source("regulation", "regulation.bin",
                       sha256=regulation_sha256,
                       size=os.path.getsize(regulation_path))

    layouts = Layouts(args.layouts)
    oodle = Oodle(game_dir)
    archives = GameArchives(game_dir)
    try:
        preflight_archive_set = {path_identity(path) for path in archive_paths}
        actual_archive_set = {path_identity(path) for path in archives.input_paths}
        if actual_archive_set != preflight_archive_set:
            raise ValueError("game archive file set changed between preflight and open-handle acquisition")
        for path, expected in archive_identities.items():
            if file_identity(path) != expected:
                raise ValueError(f"game archive changed before its snapshot was acquired: {path}")
        archive_snapshot = archives.snapshot_report()
        builder.metadata["archiveIdentity"] = {
            "scope": "open-handle path/identity snapshots, whole-BHD SHA-256, and SHA-256 for every consumed entry; whole BDT files are not hashed",
            "wholeBdtHashesComputed": False,
            "vanillaAttestation": "regulation hash, pinned manifests, and consumed-entry provenance; not a whole-archive attestation",
            "files": sorted(os.path.relpath(path, game_dir) for path in archives.input_paths),
        }
        for name, header in sorted(archives.headers.items()):
            builder.add_source("archiveHeader", header["path"],
                               **{key: value for key, value in header.items() if key != "path"})
            builder.add_source(
                "archiveData", name + ".bdt",
                size=os.path.getsize(os.path.join(game_dir, name + ".bdt")),
                wholeFileSha256=None,
                identityScope="open-handle snapshot; every consumed entry is hashed individually",
            )
        regulation = Regulation(game_dir, layouts, oodle)
        builder.layout_reports = regulation.layout_reports
        builder.add_source("regulationContent", "regulation.bin/BND4",
                           decryptedSha256=regulation.decrypted_sha256,
                           contentSha256=regulation.content_sha256,
                           contentSize=len(regulation.content),
                           entryCount=len(regulation.bnd.entries))
        for report in regulation.entry_reports:
            builder.add_source("regulationParam", report["path"],
                               **{key: value for key, value in report.items() if key != "path"})
        names = Names(builder, archives, oodle)
        builder.metadata["messageFiles"] = names.files
        builder.metadata["messageTableSizes"] = names.merged_sizes
        converter = LegacyConverter.from_param(
            regulation.param("WorldMapLegacyConvParam"),
            layouts.tables["WorldMapLegacyConvParam"],
        )
        builder.metadata["legacyConversion"] = {
            "blockCount": len(converter.by_block),
            "maximumDepth": 4,
            "anchorSelection": "destination overworld, isBasePoint, explicit source anchor, explicit destination anchor, row ID",
            "specialReviewBlocks": ["m13_00_00", "m25_00_00", "m15_00_00"],
        }

        emevd = EmevdIndex(builder, regulation, layouts, names, converter, oodle)
        emevd.run(archives, args.emevd_list)
        params = ParamExtractor(builder, regulation, layouts, names, converter, emevd.boss_names)
        params.extract_all()
        msb = MsbExtractor(builder, regulation, layouts, names, params, converter, oodle, emevd)
        msb.run(archives, args.map_list)
        emevd.set_entity_index(msb.entity_index)
        emevd.extract_templates()
        params.usage.update(emevd.reference_usage)
        params.account_reference_rows()

        if oodle.loaded_path:
            builder.add_source(
                "oodle", os.path.basename(oodle.loaded_path),
                sha256=input_hash_map[oodle.loaded_path],
                size=os.path.getsize(oodle.loaded_path),
                identityScope="loaded decoder; input path rehashed after generation",
            )
        if archives.snapshot_report() != archive_snapshot:
            raise ValueError("game archive path or open-handle identity changed during generation")
        for path, expected in input_hashes:
            actual = file_sha256(path)
            if actual != expected:
                raise ValueError(f"input changed during generation: {path}")
        actual_input_paths = list(input_paths) + list(archives.input_paths)
        if oodle.loaded_path:
            actual_input_paths.append(oodle.loaded_path)
        check_output_aliases(output_paths, actual_input_paths)
        dataset, accounting_records, _ = builder.write_generation(
            args.output, accounting_output, args.full_audit_output,
        )
        accounting_fingerprint = dataset["accountingFingerprint"]
        output_sha256 = file_sha256(args.output)
        full_audit = None
        if args.full_audit_output:
            full_audit = {
                "output": os.path.abspath(args.full_audit_output),
                "outputSha256": file_sha256(args.full_audit_output),
                "size": os.path.getsize(args.full_audit_output),
            }
        print(json.dumps({
            "output": os.path.abspath(args.output),
            "outputSha256": output_sha256,
            "size": os.path.getsize(args.output),
            "contentFingerprint": dataset["contentFingerprint"],
            "sourceFingerprint": dataset["sourceFingerprint"],
            "accounting": {
                "output": os.path.abspath(accounting_output),
                "outputSha256": file_sha256(accounting_output),
                "size": os.path.getsize(accounting_output),
                "contentFingerprint": accounting_fingerprint,
                "recordCount": len(accounting_records),
            },
            "summary": dataset["summary"],
            "fullAudit": full_audit,
            "bossNameExtraction": builder.metadata.get("bossNameExtraction"),
        }, ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    finally:
        archives.close()


if __name__ == "__main__":
    raise SystemExit(main())
