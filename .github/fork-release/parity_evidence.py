#!/usr/bin/env python3
"""Fork inventory-side consumer of the reviewed parity.json (std-lib only).

This is a SEPARATE, pure parser: it never imports a product packager, a
candidate commit's script, a downloaded archive's code, or a consumer CLI.
It reads only the Fork's own verified inputs and the reviewed report bytes.
The producing team owns the real PNG/consumer assertions; here every summary
field is independently recomputed from the same real, independently sourced
inputs and compared to the report, so a self-reported pass cannot stand in.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import zipfile
import zlib
from pathlib import Path

if "fork_release" in __import__("sys").modules:
    import sys
    fr = sys.modules["fork_release"]
else:
    import importlib.util
    import sys
    from pathlib import Path as _P
    _spec = importlib.util.spec_from_file_location(
        "fork_release", _P(__file__).with_name("fork_release.py"))
    fr = importlib.util.module_from_spec(_spec)
    sys.modules["fork_release"] = fr
    _spec.loader.exec_module(fr)

# The reviewed six-field top-level contract, always bare lowercase hex SHA256.
DIGEST_FIELDS = ("web-artifact-sha256", "lite-artifact-sha256",
                 "web-zip-sha256", "lite-zip-sha256",
                 "web-wasm-sha256", "lite-wasm-sha256")
# One continuous gzip stream spread over ordered, bounded parts. No boot, no
# execution, and no unbounded expansion.
MAX_WASM = 256 * 1024**2
MAX_PART = 64 * 1024**2
MAX_PARTS = 64
MAX_GZIP = MAX_WASM
GZIP_CHUNK = 1024 * 1024
WASM_MAGIC = b"\x00asm"
PARTS_TXT = "photocraft-web-{V}/app/parts.txt"
PART_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.part-[a-z]{2}$")
# The Web PRODUCT ZIP is the only archive whose Info-ZIP directory entries,
# dot/underscore hosting files and root boot module are part of the fixed
# packaging/web/package.sh shape. Lite/Actions outer layers keep their own
# flat, strict member rules; nothing here relaxes them.
SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9_.+-][A-Za-z0-9._+-]*$")
SAFE_REL_RE = re.compile(
    r"^" + SAFE_SEG_RE.pattern[1:-1] + r"(/[A-Za-z0-9_.+-][A-Za-z0-9._+-]*)*$")
WASM_VERSION = 1


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while (piece := f.read(GZIP_CHUNK)):
            h.update(piece)
    return h.hexdigest()


def _safe(name: str) -> str:
    if not isinstance(name, str) or not SAFE_REL_RE.fullmatch(name) \
            or ".." in name.split("/") or "\\" in name or name.startswith("/") \
            or "\x00" in name or "//" in name:
        raise fr.Refuse(f"unsafe Web ZIP member name: {name!r}")
    return name


def _zip_info(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Strict inventory of the ONE Web product ZIP's central directory.

    `zip -r` records zero-byte directory entries beside the real files, and
    the fixed packager ships dot/underscore hosting files, docs, root boot,
    app glue and snippets. Those are legal ONLY as ordinary, non-executable
    files (or exactly-zero-length STORED directories) in this product layer;
    links, aliases, encryption, traversal, duplicates and surprising sizes
    still stop the read. No member is extracted or executed.
    """
    out, seen, lower = {}, set(), set()
    for i in zf.infolist():
        name = _safe(i.filename.rstrip("/") if i.is_dir() else i.filename)
        if i.filename.endswith("/") != i.is_dir():
            raise fr.Refuse(f"Web ZIP directory marker disagrees with its entry: {name}")
        key = name.lower()
        if name in seen or key in lower:
            raise fr.Refuse(f"duplicate or case-colliding Web ZIP member: {name}")
        seen.add(name)
        lower.add(key)
        mode = (i.external_attr >> 16) & 0o170000
        if i.flag_bits & 0x1 or mode not in (0, 0o100000, 0o40000) \
                or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise fr.Refuse(f"special or encrypted Web ZIP member: {name}")
        if i.is_dir():
            # Info-ZIP directory: no payload, no compression, directory mode.
            if mode != 0o40000 or i.file_size != 0 or i.compress_size != 0 \
                    or i.compress_type != zipfile.ZIP_STORED or i.CRC != 0:
                raise fr.Refuse(f"Web ZIP directory entry is not empty: {name}")
        elif mode == 0o40000 or i.file_size <= 0 or i.file_size > MAX_PART:
            raise fr.Refuse(f"Web ZIP member out of bounds: {name}")
        out[name] = i
    return out


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """Bounded read of ONE small member (parts.txt or one gzip part)."""
    h, size, data = hashlib.sha256(), 0, io.BytesIO()
    with zf.open(info, "r") as src:
        while (piece := src.read(GZIP_CHUNK)):
            size += len(piece)
            if size > limit or size > info.file_size:
                raise fr.Refuse(f"Web ZIP member exceeds its bound: {info.filename}")
            h.update(piece)
            data.write(piece)
    if size != info.file_size or h.hexdigest() != _sha(data.getvalue()):
        raise fr.Refuse(f"Web ZIP member length or CRC mismatch: {info.filename}")
    return data.getvalue()


def web_wasm_from_zip(web_zip: Path, version: str, *,
                      workdir: Path) -> tuple[str, str]:
    """Recover the real Web module's SHA from app/parts.txt's ONE gzip stream.

    Returns (bare wasm SHA, inner ZIP SHA). Reading is bounded by the ZIP
    central directory, MAX_PART per part and MAX_WASM for the single gzip
    decompression. No boot module is read and no content is executed; the
    real Wasm magic/version and complete gzip stream are checked. Temporary
    joined/decompressed files stay in `workdir` and are removed here.
    """
    fr._check_version(version)
    outer = _sha_file(web_zip)
    with zipfile.ZipFile(web_zip, "r") as zf:
        infos = _zip_info(zf)
        parts_name = PARTS_TXT.format(V=version)
        if parts_name not in infos:
            raise fr.Refuse("Web ZIP has no reviewed app/parts.txt")
        text = _read_member(zf, infos[parts_name], 64 * 1024)
        try:
            lines = text.decode("ascii").split("\n")
        except UnicodeDecodeError as e:
            raise fr.Refuse("parts.txt is not ASCII") from e
        if lines and lines[-1] == "":
            lines.pop()
        if not lines or lines[0] != "photocraft-parts 1" or len(lines) < 2 \
                or len(lines) - 1 > MAX_PARTS:
            raise fr.Refuse("parts.txt has no reviewed header or too many parts")
        names = lines[1:]
        if len(set(names)) != len(names):
            raise fr.Refuse("parts.txt has a repeated part")
        prefixes = set()
        for n in names:
            if not _safe(n) or "/" in n or not PART_NAME_RE.fullmatch(n):
                raise fr.Refuse(f"unsafe or unlisted part name: {n!r}")
            root = PARTS_TXT.format(V=version).rsplit("/", 1)[0]
            if root + "/" + n not in infos:
                raise fr.Refuse(f"parts.txt names a missing part: {n}")
            prefixes.add(n.split(".part-")[0])
        if len(prefixes) != 1:
            raise fr.Refuse("parts are not from one project filename prefix")
        suffixes = [n.rsplit(".part-", 1)[1] for n in names]
        # split(1) produces contiguous aa, ab, ...; out-of-order or gaps stop.
        if any(len(x) != 2 or not x.isalpha() or not x.islower() for x in suffixes) \
                or suffixes != [f"{chr(97 + i // 26)}{chr(97 + i % 26)}"
                                for i in range(len(suffixes))]:
            raise fr.Refuse("parts.txt is out of order, duplicated or has a gap")
        gzip_path = workdir / (web_zip.name + ".offline-parts.gz")
        if gzip_path.exists():
            raise fr.Refuse("offline parts scratch file already exists")
        try:
            with gzip_path.open("wb") as out:
                for n in names:
                    out.write(_read_member(zf, infos[root + "/" + n], MAX_PART))
            gz_len = gzip_path.stat().st_size
            if gz_len <= 0 or gz_len > MAX_GZIP:
                raise fr.Refuse("joined gzip stream exceeds its bound")
            wasm_path = workdir / (web_zip.name + ".offline-web.wasm")
            if wasm_path.exists():
                raise fr.Refuse("offline Web Wasm scratch file already exists")
            try:
                # ONE continuous gzip stream, decompressed with a strict bound.
                with gzip_path.open("rb") as src, wasm_path.open("wb") as out:
                    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    size = 0
                    while (piece := src.read(GZIP_CHUNK)):
                        size += len(plain := d.decompress(piece, MAX_WASM + 1))
                        if size > MAX_WASM or len(plain) > MAX_WASM:
                            raise fr.Refuse("Web Wasm exceeds the decompression bound")
                        out.write(plain)
                    size += len(tail := d.flush())
                    if size > MAX_WASM:
                        raise fr.Refuse("Web Wasm exceeds the decompression bound")
                    out.write(tail)
                    if not d.eof or d.unconsumed_tail or d.unused_data or \
                            src.read(1):
                        raise fr.Refuse("parts are not exactly one complete gzip stream")
                if size != wasm_path.stat().st_size or size <= 0:
                    raise fr.Refuse("Web Wasm is empty or truncated")
                with wasm_path.open("rb") as f:
                    magic_version = f.read(8)
                if len(magic_version) != 8 or magic_version[:4] != WASM_MAGIC \
                        or int.from_bytes(magic_version[4:8], "little") != WASM_VERSION:
                    raise fr.Refuse("Web Wasm magic or version is not the reviewed module")
                return _sha_file(wasm_path), outer
            finally:
                wasm_path.unlink(missing_ok=True)
        finally:
            gzip_path.unlink(missing_ok=True)


def lite_wasm_from_zip(lite_zip: Path, version: str) -> str:
    """Read ONLY the product ZIP's real `_bg.wasm`; never execute anything."""
    fr._check_version(version)
    root = f"photocraft-lite-{version}"
    want = f"{root}/ag-psd-photocraft_bg.wasm"
    with zipfile.ZipFile(lite_zip, "r") as zf:
        names = {i.filename: i for i in zf.infolist()}
        if want not in names or len(names) != len(set(names)):
            raise fr.Refuse("Lite ZIP lacks exactly one reviewed final Wasm")
        i = names[want]
        if i.file_size <= 0 or i.file_size > MAX_WASM or i.is_dir():
            raise fr.Refuse("Lite Wasm size is out of bounds")
        h, size = hashlib.sha256(), 0
        with zf.open(i, "r") as src:
            first = src.read(8)
            size += len(first)
            h.update(first)
            while (piece := src.read(GZIP_CHUNK)):
                size += len(piece)
                if size > i.file_size:
                    raise fr.Refuse("Lite Wasm stream exceeds its declared size")
                h.update(piece)
        if size != i.file_size or first[:4] != WASM_MAGIC \
                or int.from_bytes(first[4:8], "little") != WASM_VERSION:
            raise fr.Refuse("Lite Wasm magic, version or length is not the reviewed module")
        return h.hexdigest()


def verify_digests(report: dict, *, web_artifact_sha256: str,
                   lite_artifact_sha256: str, web_zip_sha256: str,
                   lite_zip_sha256: str, web_zip_path: Path,
                   lite_zip_path: Path, version: str,
                   workdir: Path) -> dict:
    """Recompute the six reviewed fields from the real, independent inputs.

    `web_artifact_sha256`/`lite_artifact_sha256` are the Action outer digests,
    `web_zip_sha256`/`lite_zip_sha256` the two product ZIP digests, and the
    two Wasm digests are recomputed here: Web from its ordered app/parts.txt
    single gzip stream, Lite from the actual module inside the product ZIP.
    Each report field must be present and exactly equal; no self-report, alias
    or semantically duplicate field name is accepted.
    """
    if not isinstance(report, dict):
        raise fr.Refuse("parity report is not an object")
    web_wasm_sha256, _ = web_wasm_from_zip(web_zip_path, version, workdir=workdir)
    lite_wasm_sha256 = lite_wasm_from_zip(lite_zip_path, version)
    expected = (web_artifact_sha256, lite_artifact_sha256, web_zip_sha256,
                lite_zip_sha256, web_wasm_sha256, lite_wasm_sha256)
    for k, v in zip(DIGEST_FIELDS, expected):
        fr._check_sha256(v)
        if k not in report or report[k] != v:
            raise fr.Refuse(f"parity report disagrees with the real input on {k}")
    return {k: report[k] for k in DIGEST_FIELDS}


def check_cases(report: dict) -> None:
    """Strict per-case equality: both PNG bytes and decoded RGBA, not claims."""
    cases = report.get("cases")
    if not isinstance(cases, list) or len(cases) != len(fr.PARITY_CASE_NAMES) \
            or {c.get("name") if isinstance(c, dict) else None
                for c in cases} != set(fr.PARITY_CASE_NAMES):
        raise fr.Refuse("parity report lacks the seven named product cases")
    for c in cases:
        if not isinstance(c, dict):
            raise fr.Refuse("malformed parity case")
        if c.get("png_equal") is not True or c.get("rgba_equal") is not True:
            raise fr.Refuse("parity case did not prove both PNG bytes and RGBA equality")
        for k in fr.PARITY_CASE_FIELDS:
            if k.endswith("sha256"):
                fr._check_sha256(c.get(k))
            elif type(c.get(k)) is not int or c[k] < 0:
                raise fr.Refuse(f"parity case has no real integer {k}")
        if c["lite-png-sha256"] != c["web-png-sha256"]:
            raise fr.Refuse("parity case has different PNG bytes on the two sides")
        if c["different-pixels"] != 0 or c["max-channel-delta"] != 0:
            raise fr.Refuse("parity case reports a real pixel or channel difference")
