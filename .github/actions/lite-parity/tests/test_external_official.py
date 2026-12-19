"""Optional, repo-external official public Web ZIP: structure + real ABI failure.

This test NEVER brings a sample into the repository. It reads a public official
Web product ZIP only when the caller explicitly sets LITE_PARITY_OFFICIAL_ZIP
(and optionally LITE_PARITY_OFFICIAL_ABI_PROBE), verifies the real Info-ZIP
site structure and the frozen restored app digest 7ea95e08…, and treats the
official app's real fixed-consumer ABI probe as a FAILURE use case: both `ok`s
false must be refused even at exit 0. It does not claim any Fork/PR eligibility.
"""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gate
import zipio

APP_SHA = "7ea95e082b66d94898eb5a58046e338dc83c7d9a11d2bf5e9ae93a28e210c974"
OUTER_SHA = "70021a1f6c209a2aed6f408faa65baafe6c84981c2ad9200513ebeefaa9348d8"
ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(os.environ.get("LITE_PARITY_OFFICIAL_ZIP"),
                     "external official public ZIP is not configured")
class OfficialStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.zip_path = Path(os.environ["LITE_PARITY_OFFICIAL_ZIP"])
        cls.zip_bytes = cls.zip_path.read_bytes()

    def test_outer_digest_and_real_web_site_structure(self):
        self.assertEqual(hashlib.sha256(self.zip_bytes).hexdigest(), OUTER_SHA)
        entries = zipio.read_zip(self.zip_bytes, max_total=1 << 29,
                                 max_member=1 << 28, allow_directories=True)
        root = "photocraft-web-0.24.6/"
        self.assertIn(root, entries)
        self.assertIn(root + ".htaccess", entries)
        self.assertIn(root + "app/parts.txt", entries)
        self.assertTrue(any(n.startswith(root + "snippets/") for n in entries))
        self.assertTrue(any(n.endswith("_bg.wasm") and "/" not in n[len(root):]
                            for n in entries))
        wasm, info = zipio.restore_web(self.zip_bytes, "0.24.6",
                                       max_wasm=zipio.MAX_GZIP_BYTES)
        self.assertEqual(info["wasm-sha256"], APP_SHA)
        self.assertEqual(len(wasm), 86378101)
        self.assertTrue(info["boot-present"])
        self.assertFalse(info["lite-marker"])


@unittest.skipUnless(os.environ.get("LITE_PARITY_OFFICIAL_ABI_PROBE"),
                     "external official ABI failure probe is not configured")
class OfficialAbiFailureTests(unittest.TestCase):
    def test_real_official_abi_failure_is_refused_even_at_exit_zero(self):
        p = os.environ["LITE_PARITY_OFFICIAL_ABI_PROBE"]
        with self.assertRaises(gate.report.Refuse):
            gate._check_probe(gate._json(p), "0")
        doc = gate._json(p)
        self.assertEqual(doc["sha256"], APP_SHA)
        self.assertIs(doc["patchWebModule"]["ok"], False)
        self.assertIs(doc["createWasmRuntime"]["ok"], False)
        # The same failure through the real CLI is nonzero and writes no report.
        out = Path(os.environ.get("LITE_PARITY_OFFICIAL_GATE_OUT", "")) / "parity.json"
        if os.environ.get("LITE_PARITY_OFFICIAL_GATE_OUT"):
            r = subprocess.run([sys.executable, str(ROOT / "gate.py"), "gate",
                                "--probe", p, "--probe-exit", "0",
                                "--identity", "none", "--out", str(out)],
                               capture_output=True, text=True, check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
