#!/usr/bin/env python3
"""Bounded, read-only ZIP readers and full-Web restoration for parity.

Standard library only. The readers use local headers plus the central
directory, verify CRC32 and both size fields, and refuse unsafe paths,
duplicate/case-colliding names, links, encryption, data descriptors and
unbounded expansion. No member is ever written to disk by these readers;
`restore_web` returns the restored bytes in memory.

`restore_web` follows `packaging/web/package.sh`'s real `app/parts.txt`
contract: one format line, safe basenames, one project filename prefix,
sequential part suffixes, no duplicates or missing parts, then ONE bounded
gunzip of the concatenated stream. A root boot module is never accepted.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import re
import struct
import zlib

WASM_MAGIC = b"\x00asm\x01\x00\x00\x00"
PART_NAME_RE = re.compile(r"^([A-Za-z0-9._-]+)\.part-([a-z]{2})$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
MAX_PARTS = 64
MAX_GZIP_BYTES = 256 * 1024 * 1024


class Refuse(Exception):
    """A bounded read failed: stop, report no success."""


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _crc32(data):
    return zlib.crc32(data) & 0xffffffff


def _check_name(name, *, allow_slashes=True, allow_directory=False):
    if not isinstance(name, str) or not name:
        raise Refuse(f"unsafe ZIP member name: {name!r}")
    if allow_directory and name.endswith("/"):
        name = name[:-1]
    if not SAFE_NAME_RE.fullmatch(name):
        raise Refuse(f"unsafe ZIP member name: {name!r}")
    if name.startswith("/") or "\\" in name or ".." in name \
            or name.startswith("./") or "//" in name or name.endswith("/"):
        raise Refuse(f"unsafe ZIP member name: {name!r}")
    if not allow_slashes and "/" in name:
        raise Refuse(f"ZIP member is not a flat basename: {name!r}")
    parts = name.split("/")
    if any(not p or p == "." or p == ".." for p in parts):
        raise Refuse(f"unsafe ZIP member name: {name!r}")


def _local_entries(buf, *, allow_directories=False, allow_descriptor=False):
    """Parse local headers against the central directory into bounded rows.

    `allow_descriptor` accepts exactly the Actions outer-archive shape: local
    CRC/size fields are zero and flag 0x08 is set, with a trailing 16-byte
    (or 12-byte, no signature) data descriptor carrying the real values. The
    central directory remains authoritative. `allow_directories` accepts only
    zero-length, mode-040755 directory entries (Info-ZIP `zip -r` sites).
    """
    if len(buf) < 22:
        raise Refuse("ZIP is truncated before its end of central directory")
    eocd = buf.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 22 > len(buf):
        raise Refuse("ZIP has no end of central directory")
    count, cd_size, cd_offset = struct.unpack_from("<HII", buf, eocd + 10)
    if count == 0xffff or cd_size == 0xffffffff or cd_offset == 0xffffffff \
            or eocd + 22 != len(buf):
        raise Refuse("ZIP64, trailing data or non-canonical EOCD is not supported")
    if cd_offset + cd_size != eocd:
        raise Refuse("ZIP central directory does not end at the EOCD")
    if count == 0:
        raise Refuse("ZIP has no entries")

    central = []
    pos = cd_offset
    for _ in range(count):
        if pos + 46 > len(buf) or buf[pos:pos + 4] != b"PK\x01\x02":
            raise Refuse("truncated central directory header")
        (_version_made, _version_need, flags, method, _time, _date, crc,
         csize, size, nlen, elen, clen, _disk, _iattr, eattr, loff) = \
            struct.unpack_from("<HHHHHHIIIHHHHHII", buf, pos + 4)
        try:
            name = buf[pos + 46:pos + 46 + nlen].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Refuse("ZIP member name is not UTF-8") from exc
        pos += 46 + nlen + elen + clen
        mode = (eattr >> 16) & 0o170000
        is_dir = name.endswith("/") and size == 0 and csize == 0 and mode == 0o40000
        if is_dir and not allow_directories:
            raise Refuse(f"ZIP member is a directory: {name!r}")
        _check_name(name, allow_directory=is_dir)
        if mode not in (0, 0o100000) and not is_dir:
            raise Refuse(f"ZIP member is not a regular file: {name!r}")
        # Info-ZIP `zip -r` sets 0x2 for deflate's compression-level option;
        # 0x08 is accepted ONLY for the bounded descriptor outer shape.
        allowed_flags = 0x02 | (0x08 if allow_descriptor else 0)
        if flags & ~(allowed_flags) or method not in (0, 8):
            raise Refuse(f"unsupported ZIP flags or method for {name!r}")
        if is_dir and (flags or method != 0):
            raise Refuse(f"ZIP directory entry has unsupported flags or method: {name!r}")
        central.append({"name": name, "crc": crc, "csize": csize, "size": size,
                        "method": method, "offset": loff, "flags": flags,
                        "descriptor": bool(flags & 0x08), "directory": is_dir,
                        "creator": _version_made >> 8, "mode": (eattr >> 16) & 0o7777,
                        "file-type": mode})
    if pos != cd_offset + cd_size:
        raise Refuse("central directory has trailing or missing rows")

    seen, folded, out = set(), set(), []
    for row in central:
        if row["name"] in seen or row["name"].lower() in folded:
            raise Refuse(f"duplicate or case-colliding ZIP member: {row['name']!r}")
        seen.add(row["name"])
        folded.add(row["name"].lower())
        off = row["offset"]
        if off + 30 > len(buf) or buf[off:off + 4] != b"PK\x03\x04":
            raise Refuse(f"local header missing for {row['name']!r}")
        (_lversion, lflags, lmethod, _ltime, _ldate, lcrc, lcsize, lsize,
         nlen, elen) = struct.unpack_from("<HHHHHIIIHH", buf, off + 4)
        try:
            lname = buf[off + 30:off + 30 + nlen].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Refuse("ZIP member name is not UTF-8") from exc
        start = off + 30 + nlen + elen
        if lname != row["name"] or lmethod != row["method"]:
            raise Refuse(f"local/central mismatch for {row['name']!r}")
        allowed_lflags = 0x02 | (0x08 if row["descriptor"] else 0)
        if lflags & ~(allowed_lflags):
            raise Refuse(f"unsupported local flags for {row['name']!r}")
        if row["descriptor"]:
            # The local header declares nothing; the central directory does.
            if (lcrc, lcsize, lsize) != (0, 0, 0) or (lflags & 0x08) != 0x08:
                raise Refuse(f"descriptor entry declares real local sizes: {row['name']!r}")
            lcsize = row["csize"]
            desc = start + lcsize
            if desc + 12 > len(buf):
                raise Refuse(f"truncated data descriptor: {row['name']!r}")
            sig = buf[desc:desc + 4] == b"PK\x07\x08"
            dpos = desc + 4 if sig else desc
            dcrc, dcsize, dsize = struct.unpack_from("<III", buf, dpos)
            if (dcrc, dcsize, dsize) != (row["crc"], row["csize"], row["size"]):
                raise Refuse(f"data descriptor disagrees with central directory: {row['name']!r}")
            end = dpos + 12
        else:
            if (lcrc, lcsize, lsize) != (row["crc"], row["csize"], row["size"]):
                raise Refuse(f"local/central mismatch for {row['name']!r}")
            end = start + lcsize
        if end > len(buf):
            raise Refuse(f"truncated ZIP entry: {row['name']!r}")
        out.append((row["name"], buf[start:start + lcsize], row))
    return out


def read_zip(buf: bytes, *, max_total: int, max_member: int | None = None,
             allow_directories: bool = False, allow_descriptor: bool = False):
    """Verify a bounded ZIP and return its exact member map (bytes in memory)."""
    if not isinstance(buf, (bytes, bytearray)) or not buf:
        raise Refuse("ZIP input is empty")
    buf = bytes(buf)
    if max_total <= 0 or len(buf) > max_total + (1 << 20):
        raise Refuse("ZIP input exceeds the bounded read budget")
    out, total = {}, 0
    for name, comp, row in _local_entries(buf, allow_directories=allow_directories,
                                          allow_descriptor=allow_descriptor):
        size = row["size"]
        if row["directory"]:
            if comp or size or row["crc"]:
                raise Refuse(f"ZIP directory entry is not empty: {name!r}")
            out[name] = b""
            continue
        if size == 0:
            raise Refuse(f"empty ZIP member: {name!r}")
        total += size
        if total > max_total or (max_member is not None and size > max_member):
            raise Refuse("ZIP expansion exceeds the bounded read budget")
        if row["method"] == 0:
            data = comp
        else:
            try:
                d = zlib.decompressobj(-15)
                data = d.decompress(comp, size + 1) + d.flush()
            except zlib.error as exc:
                raise Refuse(f"bad deflate stream for {name!r}") from exc
            if len(data) != size or not d.eof or d.unconsumed_tail or d.unused_data:
                raise Refuse(f"deflate length mismatch for {name!r}")
        if len(data) != size or _crc32(data) != row["crc"]:
            raise Refuse(f"ZIP CRC or size mismatch for {name!r}")
        out[name] = data
    rows = _local_entries(buf, allow_directories=allow_directories,
                          allow_descriptor=allow_descriptor)
    if len(out) != len(rows):
        raise Refuse("ZIP member count mismatch")
    return out


LITE_CARRIER_NAMES = ("photocraft-lite-{V}.zip", "photocraft-lite-{V}.zip.sha256",
                      "ci-provenance.json", "verification.json")


def lite_carrier_names(version: str) -> tuple[str, ...]:
    return tuple(n.format(V=version) for n in LITE_CARRIER_NAMES)


def read_named_carrier(buf: bytes, names, *, max_total: int,
                       max_member: int | None = None) -> dict:
    """Actions outer ZIP with an exact set of flat, descriptor-safe members."""
    wanted = set(names)
    for name in wanted:
        _check_name(name, allow_slashes=False)
    got = read_zip(buf, max_total=max_total, max_member=max_member,
                   allow_descriptor=True)
    if set(got) != wanted:
        raise Refuse("outer artifact does not carry exactly the reviewed members")
    return got


def read_flat_carrier(buf: bytes, expected_name: str, *, max_total: int,
                      max_member: int | None = None) -> bytes:
    """An Actions outer artifact carries exactly one flat named member."""
    return read_named_carrier(buf, (expected_name,), max_total=max_total,
                              max_member=max_member)[expected_name]


def _gunzip_once(gz: bytes, max_wasm: int) -> bytes:
    """Exactly one gzip member, a complete stream and a bounded output."""
    if not gz or len(gz) > MAX_GZIP_BYTES:
        raise Refuse("concatenated part stream has an invalid length")
    # zlib's gzip wrapper rejects trailing bytes after one member; include the
    # one-byte EOF sentinel so a truncated or incomplete stream fails.
    try:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = d.decompress(gz, max_wasm + 1)
        out += d.flush()
    except zlib.error as exc:
        raise Refuse("parts are not one complete gzip stream") from exc
    if not d.eof or d.unconsumed_tail or d.unused_data:
        raise Refuse("parts are not one complete gzip stream")
    if len(out) > max_wasm:
        raise Refuse("restored WASM exceeds the bounded output")
    return out


def _wasm_exports(buf: bytes) -> set[str]:
    """Decode the WASM v1 export section's names without compiling a module."""
    if buf[:8] != WASM_MAGIC:
        raise Refuse("restored module has bad WASM magic")
    pos, names = 8, set()
    seen = set()
    while pos < len(buf):
        sid = buf[pos]
        pos += 1
        n, shift = 0, 0
        while True:
            if pos >= len(buf) or shift > 28:
                raise Refuse("invalid WASM section length")
            b = buf[pos]
            pos += 1
            n |= (b & 0x7f) << shift
            shift += 7
            if not b & 0x80:
                break
        end = pos + n
        if end > len(buf):
            raise Refuse("truncated WASM section")
        body = buf[pos:end]
        if sid != 0:
            if sid in seen:
                raise Refuse("duplicate WASM section")
            seen.add(sid)
        if sid == 7:
            p, count, shift = 0, 0, 0
            while True:
                if p >= len(body) or shift > 28:
                    raise Refuse("invalid WASM export count")
                b = body[p]
                p += 1
                count |= (b & 0x7f) << shift
                shift += 7
                if not b & 0x80:
                    break
            for _ in range(count):
                ln, shift = 0, 0
                while True:
                    if p >= len(body) or shift > 28:
                        raise Refuse("invalid WASM export name")
                    b = body[p]
                    p += 1
                    ln |= (b & 0x7f) << shift
                    shift += 7
                    if not b & 0x80:
                        break
                if p + ln + 1 >= len(body):
                    raise Refuse("truncated WASM export entry")
                try:
                    name = body[p:p + ln].decode("utf-8", errors="strict")
                except UnicodeDecodeError as exc:
                    raise Refuse("invalid UTF-8 WASM export name") from exc
                names.add(name)
                p += ln
                kind, idx, shift = body[p], 0, 0
                p += 1
                while True:
                    if p >= len(body) or shift > 28:
                        raise Refuse("invalid WASM export index")
                    b = body[p]
                    p += 1
                    idx |= (b & 0x7f) << shift
                    shift += 7
                    if not b & 0x80:
                        break
                if kind > 4:
                    raise Refuse("invalid WASM export kind")
        pos = end
    if pos != len(buf):
        raise Refuse("WASM has trailing data")
    return names


def restore_web(zip_bytes: bytes, version: str, *, max_wasm: int):
    """Restore the complete app WASM from a `photocraft-web-<V>.zip`.

    Returns (wasm, info) with the real ZIP/part/gzip/module identity. The
    caller decides where to write the returned bytes; this function does not.
    """
    root = "photocraft-web-" + version + "/"
    budget = MAX_GZIP_BYTES + 64 * 1024 * 1024
    # `packaging/web/package.sh` uses `zip -r`, which emits zero-length
    # directory entries and legal dotfiles (.htaccess, _headers), the root
    # boot module, app glue and snippets. Those are allowed to EXIST here;
    # only the ordered `app/parts.txt` stream can become the compared app.
    entries = read_zip(zip_bytes, max_total=budget, max_member=MAX_GZIP_BYTES,
                       allow_directories=True)
    parts_key = root + "app/parts.txt"
    if parts_key not in entries:
        raise Refuse("Web ZIP has no app/parts.txt at the reviewed root")
    for name in entries:
        if not name.startswith(root):
            raise Refuse(f"Web ZIP has a member outside the reviewed root: {name!r}")
        if name.endswith("/") or name.endswith("_bg.wasm"):
            continue
        if "/" in name[len(root):] or name[len(root):].startswith("."):
            continue
        # All other root members are legal static-site companions.
    boot = [n for n in entries if n.startswith(root) and "/" not in n[len(root):]
            and n.endswith("_bg.wasm")]
    if len(boot) > 1:
        raise Refuse("Web ZIP has more than one root boot module")
    text = entries[parts_key].decode("utf-8")
    if "\r" in text or not text.endswith("\n") or "\x00" in text:
        raise Refuse("Web parts manifest has an invalid text format")
    lines = text.split("\n")[:-1]
    if not lines or lines[0] != "photocraft-parts 1":
        raise Refuse("unsupported Web parts manifest format")
    names = lines[1:]
    if not names or len(names) > MAX_PARTS:
        raise Refuse("unexpected Web part count")
    prefixes, suffixes = set(), []
    for name in names:
        if not SAFE_NAME_RE.fullmatch(name) or "/" in name or "\\" in name \
                or ".." in name:
            raise Refuse(f"unsafe Web part name: {name!r}")
        m = PART_NAME_RE.fullmatch(name)
        if not m:
            raise Refuse(f"unexpected Web part name: {name!r}")
        prefixes.add(m.group(1))
        suffixes.append(m.group(2))
        if root + "app/" + name not in entries:
            raise Refuse(f"missing Web part: {name!r}")
    if len(prefixes) != 1:
        raise Refuse("Web parts do not share one project filename prefix")
    expected = [chr(97 + i // 26) + chr(97 + i % 26) for i in range(len(names))]
    if suffixes != expected or len(set(names)) != len(names):
        raise Refuse("Web parts are out of order, missing or duplicated")
    part_records = []
    gz_parts = []
    for name in names:
        data = entries[root + "app/" + name]
        part_records.append({"name": name, "bytes": len(data),
                             "sha256": _sha256(data)})
        gz_parts.append(data)
    gz = b"".join(gz_parts)
    if len(gz) > MAX_GZIP_BYTES:
        raise Refuse("concatenated Web gzip stream exceeds the bounded input")
    wasm = _gunzip_once(gz, max_wasm)
    exports = _wasm_exports(wasm)
    if "engine_render_png" in exports:
        raise Refuse("restored Web module unexpectedly carries the Lite marker")
    info = {
        "schema": 1, "root": root, "parts-file": parts_key,
        "format": lines[0], "parts": part_records,
        "gzip-bytes": len(gz), "gzip-sha256": _sha256(gz),
        "wasm-bytes": len(wasm), "wasm-sha256": _sha256(wasm),
        "wasm-magic": wasm[:8].hex(), "wasm-export-count": len(exports),
        "lite-marker": False,
        "boot-present": bool(boot),
        "htaccess-present": root + ".htaccess" in entries,
        "directory-count": sum(1 for n in entries if n.endswith("/")),
        # Shapes expected by the test kit and the release-side report.
        "wasm": {"bytes": len(wasm), "sha256": _sha256(wasm),
                 "magic": wasm[:8].hex(), "liteMarker": False},
        "zip": {"sha256": _sha256(zip_bytes), "bytes": len(zip_bytes)},
    }
    return wasm, info


LITE_CLI_NAMES = ("photocraft-lite.mjs", "photocraft-lite.cmd",
                  "photocraft-lite", "package.json")
LITE_EXECUTABLE = "photocraft-lite"


def read_lite_zip(zip_bytes: bytes, version: str, *, max_total=64 * 1024 * 1024):
    """Return the final Lite WASM and its exact 17-member ZIP identity.

    The four added CLI files are ordinary files under the same single root;
    only the root POSIX launcher is executable, with Unix (3) creator-system
    metadata. No ZIP member is ever executed or written to disk here.
    """
    root = f"photocraft-lite-{version}/"
    expected = {
        "ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js",
        "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts",
        "README.md", "manifest.json", "SHA256SUMS", "LICENSE-MIT",
        "LICENSE-APACHE", "NOTICE", "ATTRIBUTION.md",
        "licenses/OFL-Inter.txt", "licenses/OFL-JetBrainsMono.txt",
        *LITE_CLI_NAMES,
    }
    entries = read_zip(zip_bytes, max_total=max_total)
    if set(entries) != {root + n for n in expected}:
        raise Refuse("Lite ZIP does not have exactly the reviewed 17 members")
    rows = {row["name"]: row for _, _, row in
            _local_entries(zip_bytes)}
    for name in expected:
        row = rows[root + name]
        if row["file-type"] != 0o100000:
            raise Refuse(f"Lite ZIP member is not a regular POSIX file: {name!r}")
        if name == LITE_EXECUTABLE:
            if row["creator"] != 3 or row["mode"] != 0o755:
                raise Refuse("POSIX CLI launcher is not Unix 0100755")
        elif row["file-type"] != 0o100000 or row["mode"] != 0o644:
            raise Refuse(f"Lite ZIP member is not a regular 0100644 file: {name!r}")
    text = entries[root + "SHA256SUMS"].decode("utf-8")
    if "\r" in text or not text.endswith("\n") or "\x00" in text:
        raise Refuse("Lite SHA256SUMS has an invalid text format")
    covered = set()
    for line in text.split("\n")[:-1]:
        m = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._/-]+)", line)
        if not m or m.group(2) == "SHA256SUMS":
            raise Refuse("invalid Lite SHA256SUMS line")
        rel = m.group(2)
        _check_name(rel)
        key = root + rel
        if key not in entries or _sha256(entries[key]) != m.group(1) or rel in covered:
            raise Refuse(f"Lite SHA256SUMS mismatch or duplicate for {rel!r}")
        covered.add(rel)
    if covered != expected - {"SHA256SUMS"}:
        raise Refuse("Lite SHA256SUMS does not cover exactly the other 16 files")
    wasm = entries[root + "ag-psd-photocraft_bg.wasm"]
    exports = _wasm_exports(wasm)
    if "engine_render_png" not in exports:
        raise Refuse("Lite final module has no consumer-visible Lite marker")
    info = {"zip-bytes": len(zip_bytes), "zip-sha256": _sha256(zip_bytes),
            "member-count": len(entries), "root": root,
            "wasm-bytes": len(wasm), "wasm-sha256": _sha256(wasm),
            "lite-marker": True, "cli-members": sorted(LITE_CLI_NAMES),
            "cli-launcher-mode": "0100755"}
    return wasm, info
