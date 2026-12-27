"""Offline control logic: bounded ZIP readers and Web parts restoration.

Synthetic archives only. Negative cases cover boot substitution, path
traversal, wrong order, incomplete gzip streams, duplicate paths and CRC
mismatch, without any real artifact or network access.
"""

import gzip
import io
import unittest
import zipfile

from helpers import make_zip, manifest_lines, sha256, zlib_crc

import zipio

WASM_MAGIC = b"\x00asm\x01\x00\x00\x00"


def tiny_wasm(*, marker=None):
    """A minimal valid WASM v1 module with an optional export name.

    Section 7 (export) is one entry of kind function index 0. Sections 1/3/10
    are not needed here: the bounded reader only decodes section headers.
    """
    name = b"" if marker is None else marker.encode()
    export = bytes([len(name)]) + name + b"\x00\x00"
    section = b"\x07" + bytes([len(export) + 1, 1]) + export
    return WASM_MAGIC + section


def web_zip(parts=("photocraft-web-testsynth.part-aa",
                   "photocraft-web-testsynth.part-ab"),
            *, order=None, root="photocraft-web-0.24.6/", gz=None,
            method=zipfile.ZIP_STORED):
    if gz is None:
        gz = gzip.compress(tiny_wasm(), mtime=0)
    chunk = (len(gz) + 1) // 2
    blobs = [gz[:chunk], gz[chunk:]]
    entries = {root + "app/parts.txt": manifest_lines(order or list(parts))}
    for n, blob in zip(parts, blobs):
        entries[root + "app/" + n] = blob
    return make_zip(entries, method=method)


CLI_NAMES = ["photocraft-lite.mjs", "photocraft-lite.cmd",
             "photocraft-lite", "package.json"]


def lite_zip(root="photocraft-lite-0.24.6/", *, wasm=None,
             extra=None, omit=None, meta=None):
    """A valid 17-member Lite product ZIP with the Unix 0100755 launcher."""
    if wasm is None:
        wasm = tiny_wasm(marker="engine_render_png")
    names = ["ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js",
             "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts",
             "README.md", "manifest.json", "LICENSE-MIT", "LICENSE-APACHE",
             "NOTICE", "ATTRIBUTION.md", "licenses/OFL-Inter.txt",
             "licenses/OFL-JetBrainsMono.txt", *CLI_NAMES]
    blobs = {root + "ag-psd-photocraft_bg.wasm": wasm}
    blobs.update({root + n: ("data:" + n).encode() for n in names[1:]})
    if extra:
        blobs.update(extra)
    lines = []
    for rel, data in sorted(blobs.items()):
        if rel.startswith(root) and rel != root + "SHA256SUMS":
            lines.append(f"{sha256(data)}  {rel[len(root):]}\n")
    blobs[root + "SHA256SUMS"] = "".join(lines).encode()
    if omit:
        for n in omit:
            del blobs[root + n]
    modes = {root + "photocraft-lite": (3, 0o755)}
    modes.update(meta or {})
    return make_zip(blobs, meta=modes)


class TestBoundedZip(unittest.TestCase):
    def test_reads_stored_and_deflated_members_with_crc(self):
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            buf = make_zip({"a.txt": b"abc", "dir/b.bin": b"\x00\x01"}, method=method)
            got = zipio.read_zip(buf, max_total=1024)
            self.assertEqual(got["a.txt"], b"abc")
            self.assertEqual(got["dir/b.bin"], b"\x00\x01")

    def test_rejects_unsafe_paths_duplicates_link_or_special_bits(self):
        bad = [
            {"../evil": b"x"}, {"/abs": b"x"},
            {"a/../../b": b"x"}, {"./a": b"x"},
        ]
        for entries in bad:
            with self.subTest(entries=entries), self.assertRaises(zipio.Refuse):
                zipio.read_zip(make_zip(entries), max_total=1024)
        # zipfile normalizes backslashes; patch the raw name bytes back in.
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(make_zip({"a/b": b"x"},
                                    raw_names=[("a/b", "a\\b")]), max_total=1024)
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(make_zip({"a": b"1"}, duplicate=("a", b"2")), max_total=1024)
        # A Unix symlink and encrypted / data-descriptor local flags.
        link = make_zip({"real": b"x", "link": b"real"})
        # Set the symlink external attribute in the central directory only.
        idx = link.rfind(b"link")
        link = bytearray(link)
        link[idx + 38:idx + 40] = (0o120777).to_bytes(2, "little")
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(bytes(link), max_total=1024)
        for flags in (0x01, 0x08):
            buf = bytearray(make_zip({"a": b"1"}))
            buf[6:8] = flags.to_bytes(2, "little")
            with self.subTest(flags=flags), self.assertRaises(zipio.Refuse):
                zipio.read_zip(bytes(buf), max_total=1024)

    def test_rejects_crc_size_mismatch_truncation_and_over_limit(self):
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(make_zip({"a": b"abc"}, force_crc=1), max_total=1024)
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(make_zip({"a": b"abc"}, force_size=99), max_total=1024)
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(make_zip({"a": b"abcdef"})[:-3], max_total=1024)
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(make_zip({"a": b"abcdefgh"}), max_total=4)

    def test_central_directory_must_match_local_headers(self):
        buf = make_zip({"a": b"one", "b": b"two"})
        # Remove the first central-directory row's name length from the EOCD
        # count, leaving a local entry with no central counterpart.
        central = buf.find(b"PK\x01\x02")
        end = buf.find(b"PK\x05\x06")
        buf = bytearray(buf)
        buf[end + 10:end + 12] = (1).to_bytes(2, "little")
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(bytes(buf), max_total=1024)
        self.assertEqual(central > 0, True)


class TestFlatCarrier(unittest.TestCase):
    def test_exact_zip_name_is_required(self):
        buf = make_zip({"photocraft-web-0.24.6.zip": b"z"})
        got = zipio.read_flat_carrier(buf, "photocraft-web-0.24.6.zip",
                                      max_total=1024)
        self.assertEqual(got, b"z")

    def test_rejects_extra_member_nested_path_or_wrong_name(self):
        for entries in (
            {"photocraft-web-0.24.6.zip": b"z", "extra": b"x"},
            {"dir/photocraft-web-0.24.6.zip": b"z"},
            {"other.zip": b"z"},
        ):
            with self.subTest(entries=entries), self.assertRaises(zipio.Refuse):
                zipio.read_flat_carrier(make_zip(entries),
                                        "photocraft-web-0.24.6.zip", max_total=1024)


class TestRestoreWeb(unittest.TestCase):
    def test_restores_one_full_stream_from_ordered_parts(self):
        zipped = web_zip()
        gz = gzip.compress(tiny_wasm(), mtime=0)
        wasm, info = zipio.restore_web(zipped, "0.24.6",
                                       max_wasm=1024)
        self.assertEqual(wasm, tiny_wasm())
        self.assertEqual(info["wasm-sha256"], sha256(tiny_wasm()))
        self.assertEqual(info["gzip-sha256"], sha256(gz))
        self.assertEqual([p["name"] for p in info["parts"]],
                         ["photocraft-web-testsynth.part-aa",
                          "photocraft-web-testsynth.part-ab"])
        self.assertIs(info["lite-marker"], False)

    def test_rejects_boot_module_and_wrong_or_missing_parts(self):
        # A root boot WASM is never a comparison target.
        boot = make_zip({"app/parts.txt": manifest_lines([]),
                         "photocraft-web_bg.wasm": tiny_wasm()},
                        ).replace(b"PK\x03\x04", b"PK\x03\x04", 1)
        with self.assertRaises(zipio.Refuse):
            zipio.restore_web(boot, "0.24.6", max_wasm=1024)
        bad = [
            web_zip(method=zipfile.ZIP_DEFLATED),  # also valid; replaced below
        ]
        del bad
        gz = gzip.compress(tiny_wasm(), mtime=0)
        cases = [
            web_zip(order=["photocraft-web-testsynth.part-ab",
                           "photocraft-web-testsynth.part-aa"]),
            web_zip(order=["photocraft-web-testsynth.part-aa"]),
            web_zip(order=["photocraft-web-testsynth.part-aa",
                           "photocraft-web-testsynth.part-aa"]),
            web_zip(order=["other.part-aa", "photocraft-web-testsynth.part-ab"]),
            web_zip(gz=gz[:-1]),               # incomplete gzip stream
            web_zip(gz=b"not gzip at all"),
        ]
        for buf in cases:
            with self.subTest(size=len(buf)), self.assertRaises(zipio.Refuse):
                zipio.restore_web(buf, "0.24.6", max_wasm=1024)

    def test_accepts_deflated_product_zip(self):
        buf = web_zip(method=zipfile.ZIP_DEFLATED)
        wasm, _ = zipio.restore_web(buf, "0.24.6", max_wasm=1024)
        self.assertEqual(wasm, tiny_wasm())

    def test_rejects_lite_marker_and_bad_magic_in_restored_stream(self):
        # A gzip stream whose payload has a bad WASM magic must be refused.
        with self.assertRaises(zipio.Refuse):
            zipio.restore_web(web_zip(gz=gzip.compress(b"12345678", mtime=0)),
                              "0.24.6", max_wasm=1024)

    def test_bounded_single_gunzip(self):
        big = gzip.compress(b"x" * 4096, mtime=0)
        with self.assertRaises(zipio.Refuse):
            zipio.restore_web(web_zip(gz=big), "0.24.6",
                              max_wasm=64)


class TestLiteZip(unittest.TestCase):
    def test_extracts_final_wasm_with_verified_sums(self):
        wasm, info = zipio.read_lite_zip(lite_zip(), "0.24.6")
        self.assertEqual(wasm, tiny_wasm(marker="engine_render_png"))
        self.assertEqual(info["wasm-sha256"], sha256(tiny_wasm(marker="engine_render_png")))
        self.assertEqual(info["member-count"], 17)
        self.assertEqual(info["cli-members"], sorted(CLI_NAMES))

    def test_rejects_wrong_root_missing_sums_tampered_member_or_traversal(self):
        cases = [
            lite_zip(root="other/"),
            lite_zip(omit=["SHA256SUMS"]),
            lite_zip(omit=["ag-psd-photocraft_bg.wasm"]),
            lite_zip(extra={"photocraft-lite-0.24.6/../evil": b"x"}),
            make_zip({"photocraft-lite-0.24.6/ag-psd-photocraft_bg.wasm": tiny_wasm(),
                      "photocraft-lite-0.24.6/SHA256SUMS":
                          ("0" * 64 + "  ag-psd-photocraft_bg.wasm\n").encode()}),
        ]
        for buf in cases:
            with self.subTest(size=len(buf)), self.assertRaises(zipio.Refuse):
                zipio.read_lite_zip(buf, "0.24.6")

    def test_rejects_old_13_member_layout_and_every_missing_cli_file(self):
        for name in CLI_NAMES:
            with self.subTest(missing=name), self.assertRaises(zipio.Refuse):
                zipio.read_lite_zip(lite_zip(omit=[name]), "0.24.6")
        # The old 13-file layout is no longer a complete product ZIP.
        old = lite_zip(omit=CLI_NAMES)
        with self.assertRaises(zipio.Refuse):
            zipio.read_lite_zip(old, "0.24.6")

    def test_rejects_extra_member_and_tampered_or_duplicated_sums(self):
        root = "photocraft-lite-0.24.6/"
        good = lite_zip()
        with self.assertRaises(zipio.Refuse):
            zipio.read_lite_zip(lite_zip(extra={root + "extra.bin": b"x"}), "0.24.6")
        # Swapping any one covered byte breaks its exact SHA256SUMS line.
        import io as _io
        import zipfile as _zf
        with _zf.ZipFile(_io.BytesIO(good)) as zf:
            blobs = {i.filename: zf.read(i) for i in zf.infolist()}
        for name, data in blobs.items():
            if name.endswith("SHA256SUMS"):
                continue
            bad = dict(blobs, **{name: data + b"x"})
            with self.subTest(tampered=name), self.assertRaises(zipio.Refuse):
                zipio.read_lite_zip(
                    make_zip(bad, meta={root + "photocraft-lite": (3, 0o755)}),
                    "0.24.6")
        sums = blobs[root + "SHA256SUMS"].decode()
        dup = dict(blobs, **{root + "SHA256SUMS": (sums + sums.splitlines()[0] + "\n").encode()})
        with self.assertRaises(zipio.Refuse):
            zipio.read_lite_zip(make_zip(dup, meta={root + "photocraft-lite": (3, 0o755)}),
                                "0.24.6")

    def test_rejects_bad_launcher_mode_creator_and_link(self):
        root = "photocraft-lite-0.24.6/"
        cases = [
            lite_zip(meta={root + "photocraft-lite": (3, 0o644)}),
            lite_zip(meta={root + "photocraft-lite": (0, 0o755)}),
            lite_zip(meta={root + "photocraft-lite.mjs": (3, 0o755)}),
            # DOS creator=0 with mode=0 or with no POSIX file type.
            lite_zip(meta={root + "photocraft-lite.mjs": (0, 0)}),
            lite_zip(meta={root + "photocraft-lite.mjs": (0, 0o644, 0)}),
        ]
        for buf in cases:
            with self.subTest(size=len(buf)), self.assertRaises(zipio.Refuse):
                zipio.read_lite_zip(buf, "0.24.6")
        # A symlink at the launcher's name is refused by the bounded reader.
        link = bytearray(lite_zip())
        pos = link.find(b"PK\x01\x02")
        while pos >= 0:
            nlen = int.from_bytes(link[pos + 28:pos + 30], "little")
            if link[pos + 46:pos + 46 + nlen] == (root + "photocraft-lite").encode():
                link[pos + 38:pos + 42] = (0o120777 << 16).to_bytes(4, "little")
                break
            pos = link.find(b"PK\x01\x02", pos + 1)
        with self.assertRaises(zipio.Refuse):
            zipio.read_lite_zip(bytes(link), "0.24.6")


if __name__ == "__main__":
    unittest.main()
