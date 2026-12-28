#!/usr/bin/env python3
"""Split the verified Lite delivery into self-contained CLI and WASM ZIPs.

Usage: fork-release-lite.py <out-directory> <base-version>
The original 17-member ZIP and its verification record remain unchanged.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path


LEGAL = frozenset({
    "LICENSE-MIT", "LICENSE-APACHE", "NOTICE", "ATTRIBUTION.md",
    "licenses/OFL-Inter.txt", "licenses/OFL-JetBrainsMono.txt",
})
CLI_FILES = frozenset({"photocraft-lite.mjs", "photocraft-lite.cmd", "photocraft-lite", "package.json"})
WASM_FILES = frozenset({
    "ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js",
    "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts",
})
PACKAGE_FILES = LEGAL | CLI_FILES | WASM_FILES | {"README.md", "manifest.json", "SHA256SUMS"}
SUBSETS = {
    "cli": CLI_FILES | LEGAL | {"manifest.json", "ag-psd-photocraft.js", "ag-psd-photocraft_bg.wasm"},
    "wasm": WASM_FILES | LEGAL | {"manifest.json"},
}
BLOCK = 1024 * 1024


def digest_stream(stream) -> tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    while chunk := stream.read(BLOCK):
        digest.update(chunk)
        length += len(chunk)
    return digest.hexdigest(), length


def inspect_source(archive: zipfile.ZipFile, version: str) -> tuple[dict[str, zipfile.ZipInfo], dict[str, str]]:
    prefix = f"photocraft-lite-{version}/"
    members = {}
    for info in archive.infolist():
        if not info.filename.startswith(prefix):
            raise ValueError("Lite ZIP has a member outside its version directory")
        name = info.filename[len(prefix):]
        if name in members or name not in PACKAGE_FILES or info.is_dir():
            raise ValueError("Lite ZIP has a duplicate or unexpected member")
        if info.flag_bits & 1 or info.compress_type != zipfile.ZIP_STORED:
            raise ValueError("Lite ZIP has an encrypted or compressed member")
        mode = info.external_attr >> 16
        if info.create_system != 3 or mode != (0o100755 if name == "photocraft-lite" else 0o100644):
            raise ValueError("Lite ZIP has an unexpected file type or permission")
        if info.file_size <= 0:
            raise ValueError("Lite ZIP has an empty member")
        members[name] = info
    if set(members) != PACKAGE_FILES or len(members) != 17:
        raise ValueError("Lite ZIP differs from the audited 17-member package")

    with archive.open(members["manifest.json"]) as stream:
        manifest = json.load(stream)
    if not isinstance(manifest, dict) or manifest.get("schema") != 1 or manifest.get("product") != "photocraft-lite" or manifest.get("version") != version:
        raise ValueError("Lite ZIP manifest does not match the requested version")
    with archive.open(members["SHA256SUMS"]) as stream:
        sums = stream.read().decode("utf-8")
    expected = {}
    for line in sums.splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match or match[2] in expected:
            raise ValueError("Lite ZIP has invalid SHA256SUMS")
        expected[match[2]] = match[1]
    if set(expected) != PACKAGE_FILES - {"SHA256SUMS"}:
        raise ValueError("Lite ZIP SHA256SUMS does not cover the audited members")
    for name, info in members.items():
        with archive.open(info) as stream:
            actual, length = digest_stream(stream)
        if length != info.file_size or (name != "SHA256SUMS" and actual != expected[name]):
            raise ValueError(f"Lite ZIP member {name} differs from its digest or size")
    return members, expected


def write_subset(archive: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo],
                 expected: dict[str, str], path: Path, wanted: frozenset[str]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as subset:
        for name in sorted(wanted):
            source = members[name]
            target = copy.copy(source)
            target.filename = name
            target.extra = b""
            target.comment = b""
            with archive.open(source) as reader, subset.open(target, "w", force_zip64=True) as writer:
                shutil.copyfileobj(reader, writer, length=BLOCK)
    with zipfile.ZipFile(path) as subset:
        entries = subset.infolist()
        if len(entries) != len(wanted) or {entry.filename for entry in entries} != wanted:
            raise ValueError("Lite subset has the wrong member set")
        for info in entries:
            source = members[info.filename]
            if (info.create_system, info.external_attr) != (source.create_system, source.external_attr):
                raise ValueError("Lite subset changed a member's permissions")
            with subset.open(info) as stream:
                actual, length = digest_stream(stream)
            if length != source.file_size or actual != expected[info.filename]:
                raise ValueError("Lite subset changed a member's bytes")


def split(directory: Path, version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Lite subset needs a plain public version")
    directory = Path(directory)
    source = directory / f"photocraft-lite-{version}.zip"
    destinations = {kind: directory / f"photocraft-lite-{kind}-{version}.zip" for kind in SUBSETS}
    if any(path.exists() for path in destinations.values()):
        raise ValueError("Lite subset output already exists")
    temporary = []
    try:
        with zipfile.ZipFile(source) as archive:
            members, expected = inspect_source(archive, version)
            for kind, wanted in SUBSETS.items():
                descriptor, name = tempfile.mkstemp(prefix=f".photocraft-lite-{kind}-", suffix=".zip", dir=directory)
                os.close(descriptor)
                path = Path(name)
                temporary.append(path)
                write_subset(archive, members, expected, path, wanted)
        for kind, path in zip(SUBSETS, temporary):
            path.replace(destinations[kind])
            print(f"wrote {destinations[kind]}: {len(SUBSETS[kind])} files")
    finally:
        for path in temporary:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: fork-release-lite.py <out-directory> <base-version>")
    split(Path(sys.argv[1]), sys.argv[2])
