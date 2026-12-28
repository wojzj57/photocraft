#!/usr/bin/env python3
"""Offline regression checks for splitting a verified Lite ZIP into usable subsets."""

import hashlib
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
VERSION = "0.24.6"
PREFIX = f"photocraft-lite-{VERSION}/"
SOURCE = HERE / "fork-release-lite.py"
LEGAL = {
    "LICENSE-MIT", "LICENSE-APACHE", "NOTICE", "ATTRIBUTION.md",
    "licenses/OFL-Inter.txt", "licenses/OFL-JetBrainsMono.txt",
}
CLI = {"photocraft-lite.mjs", "photocraft-lite.cmd", "photocraft-lite", "package.json"}
WASM = {
    "ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js",
    "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts",
}
ALL = LEGAL | CLI | WASM | {"README.md", "manifest.json", "SHA256SUMS"}


def module():
    spec = importlib.util.spec_from_file_location("fork_release_lite", SOURCE)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def fake_package(path, *, omitted=None, duplicate=None, extra=None, corrupt_sums=False, symlink=False):
    files = {name: (f"owned fixture {name}\n").encode() for name in ALL - {"SHA256SUMS"}}
    files["photocraft-lite.mjs"] = (ROOT / "packaging/lite/cli/photocraft-lite.mjs").read_bytes()
    files["manifest.json"] = json.dumps({"schema": 1, "product": "photocraft-lite", "version": VERSION}).encode()
    files["package.json"] = (ROOT / "packaging/lite/cli/package.tpl.json").read_text().replace("{{VERSION}}", VERSION).encode()
    sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items()))
    files["SHA256SUMS"] = ("bad" if corrupt_sums else sums).encode()
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(files.items()):
            if name == omitted:
                continue
            entry = zipfile.ZipInfo(PREFIX + name)
            entry.create_system = 3
            entry.external_attr = (0o120777 if symlink and name == "photocraft-lite" else
                                   0o100755 if name == "photocraft-lite" else 0o100644) << 16
            archive.writestr(entry, data)
            if name == duplicate:
                archive.writestr(entry, data)
        if extra:
            archive.writestr(extra, b"unexpected")
    return files


class SplitLiteTests(unittest.TestCase):
    def test_subsets_are_usable_and_preserve_source_bytes_and_modes(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            original = out / f"photocraft-lite-{VERSION}.zip"
            files = fake_package(original)
            digest = hashlib.sha256(original.read_bytes()).digest()
            module().split(out, VERSION)
            self.assertEqual(hashlib.sha256(original.read_bytes()).digest(), digest)
            layouts = {
                "cli": CLI | LEGAL | {"manifest.json", "ag-psd-photocraft.js", "ag-psd-photocraft_bg.wasm"},
                "wasm": WASM | LEGAL | {"manifest.json"},
            }
            for kind, expected in layouts.items():
                with zipfile.ZipFile(out / f"photocraft-lite-{kind}-{VERSION}.zip") as subset:
                    self.assertEqual(set(subset.namelist()), expected)
                    self.assertIsNone(subset.testzip())
                    for member in subset.infolist():
                        self.assertEqual(subset.read(member), files[member.filename])
                        self.assertEqual(member.create_system, 3)
                        self.assertEqual(member.external_attr >> 16,
                                         0o100755 if member.filename == "photocraft-lite" else 0o100644)
            with zipfile.ZipFile(out / f"photocraft-lite-cli-{VERSION}.zip") as subset:
                subset.extract("photocraft-lite.mjs", out)
                subset.extract("manifest.json", out)
            if shutil.which("node"):
                result = subprocess.run(["node", str(out / "photocraft-lite.mjs"), "--version"],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(VERSION, result.stdout)

    def test_rejects_incomplete_or_untrusted_archive_before_writing(self):
        variants = [
            {"omitted": "ag-psd-photocraft_bg.wasm"},
            {"duplicate": "photocraft-lite.mjs"},
            {"extra": "../unexpected"},
            {"corrupt_sums": True},
            {"symlink": True},
        ]
        for variant in variants:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as temp:
                out = Path(temp)
                fake_package(out / f"photocraft-lite-{VERSION}.zip", **variant)
                with self.assertRaises(ValueError):
                    module().split(out, VERSION)
                self.assertEqual(sorted(p.name for p in out.iterdir()), [f"photocraft-lite-{VERSION}.zip"])


if __name__ == "__main__":
    unittest.main()
