"""Tiny, self-made ZIP/data builders for the offline control-logic tests.

Test-only helpers. They make small synthetic archives in memory; they never
read an artifact, a real product ZIP, a consumer checkout or the network.
"""

import hashlib
import io
import json
import struct
import zipfile


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def make_zip(entries, *, method=zipfile.ZIP_STORED, duplicate=None,
             force_crc=None, force_size=None, force_flags=None, raw_names=None,
             meta=None):
    """`entries` is an ordered dict of member name -> bytes.

    `duplicate` appends an extra local entry with the same name without adding
    a central-directory row, which is how a bounded reader sees duplicates.
    `meta` is an optional {member name: (creator_system, unix_mode,
    file_type)} mapping for tests of central-directory metadata; the default
    is DOS/0100644 with file type 0100000, exactly as zipfile writes a plain
    regular file.
    """
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = method
            given = (meta or {}).get(name, (0, 0o644, 0o100000))
            creator, mode, file_type = given if len(given) == 3 else (*given, 0o100000)
            info.create_system = creator
            info.external_attr = (file_type | mode) << 16
            z.writestr(info, data)
    buf = bytearray(out.getvalue())
    if raw_names:
        # Replace literal backslashes in member names with the raw bytes the
        # archive declared, so a reader can be tested against a real backslash.
        for before, after in raw_names:
            buf = bytearray(bytes(buf).replace(before.encode(), after.encode(), 1))
    if force_crc is not None or force_size is not None:
        # Rewrite the first local header's CRC/size fields only.
        fields = list(struct.unpack_from("<IHHHHHIIIHH", buf, 0))
        if force_crc is not None:
            fields[7] = force_crc
        if force_size is not None:
            fields[8] = force_size
            fields[9] = force_size
        struct.pack_into("<IHHHHHIIIHH", buf, 0, *fields)
    if force_flags is not None:
        struct.pack_into("<H", buf, 6, force_flags)
    if duplicate is not None:
        name, data = duplicate
        raw_name = name.encode("utf-8")
        crc = zlib_crc(data)
        local = struct.pack("<IHHHHHIIIHH", 0x04034b50, 20, 0, method,
                            0, 0, crc, len(data), len(data),
                            len(raw_name), 0) + raw_name + data
        # Insert a second local entry immediately after the first one.
        first_end = 30 + struct.unpack_from("<H", buf, 26)[0] + \
            struct.unpack_from("<H", buf, 28)[0] + \
            struct.unpack_from("<I", buf, 18)[0]
        buf = buf[:first_end] + local + buf[first_end:]
    return bytes(buf)


def zlib_crc(data):
    return zipfile.crc32(data) & 0xffffffff


def manifest_lines(names):
    return ("photocraft-parts 1\n" + "".join(n + "\n" for n in names)).encode()


def canonical_report(**overrides):
    """A complete, self-consistent *synthetic* parity.json, never a real result."""
    report = {
        "schema": 1,
        "passed": True,
        "version": "0.24.6",
        "head": "f" * 40,
        "tree": "e" * 40,
        "run-id": "48695652290",
        "run-attempt": "1",
        "web-artifact-id": "900001",
        "lite-artifact-id": "900002",
        "web-artifact-sha256": "a" * 64,
        "lite-artifact-sha256": "b" * 64,
        "web-zip-sha256": "c" * 64,
        "lite-zip-sha256": "d" * 64,
        "web-wasm-sha256": "1" * 64,
        "lite-wasm-sha256": "2" * 64,
        "consumer-commit": "28abc4eda40322866b55efbfd4f17d4e26c61f5e",
        "consumer": {"head": "28abc4eda40322866b55efbfd4f17d4e26c61f5e",
                     "package-sha256": "3" * 64, "lock-sha256": "4" * 64,
                     "dist-sha256": "5" * 64},
        "web-restore": {"format": "photocraft-parts 1", "parts": 3,
                        "gzip-bytes": 100, "gzip-sha256": "6" * 64,
                        "lite-marker": False},
        "assertions": {k: True for k in (
            "visibility-toggle", "uncached-text-redraw", "text-bounds",
            "font-registration", "reuse-after-error", "abi-interface-version",
            "abi-engine-version", "raw-size", "gzip9-size", "brotli-q11-size",
            "public-factory-web", "public-factory-lite", "runtime-web",
            "runtime-lite", "no-lite-marker-on-web", "lite-marker-on-lite",
            "full-web-private-abi", "consumer-smoke", "compiled-module-web",
            "compiled-module-lite")},
        "cases": [
            {"name": name, "png_equal": True, "rgba_equal": True,
             "psd-sha256": ("%064x" % (i + 1)),
             "lite-png-sha256": ("%064x" % (i + 101)),
             "web-png-sha256": ("%064x" % (i + 101)),
             "rgba-sha256": ("%064x" % (i + 201)),
             "different-pixels": 0, "max-channel-delta": 0}
            for i, name in enumerate(("blue", "red", "OLD", "NEW",
                                      "shadow", "bevel", "adjustments"))],
    }
    report.update(overrides)
    return report


def report_bytes(report):
    return json.dumps(report, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")
