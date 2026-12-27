"""Offline interface contract test against a read-only OUT-OF-REPO copy of the
frozen release-side parser (`2ac1ab5b39f342ad9efa88996ce6eed792c65641`).

The checked-in test does not import that copy by default: it runs only when
`LITE_PARITY_INVENTORY_DIR` names a directory holding the frozen
`fork_release.py` and `parity_evidence.py`. All identity/case bytes here are
SYNTHETIC contract fixtures, not a real parity result. The six digest fields
are recomputed from two real, independently read same-source ZIPs to exercise
the release-side `verify_digests` path, and are clearly labelled as a
cross-source synthetic pairing (never a real archive-success claim).
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import identity
import report
from helpers import canonical_report, report_bytes


def ident():
    """The same synthetic identity as canonical_report, for field checks."""
    return {"version": "0.24.6", "head": "f" * 40, "tree": "e" * 40,
            "run-id": "48695652290", "run-attempt": "1",
            "web-artifact-id": "900001", "lite-artifact-id": "900002"}


class InventoryContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.environ.get("LITE_PARITY_INVENTORY_DIR")
        if not root:
            raise unittest.SkipTest("set LITE_PARITY_INVENTORY_DIR to the frozen out-of-repo copy")
        sys.path.insert(0, root)
        import fork_release
        cls.fr = fork_release
        cls.pe = fork_release.pe

    def test_report_passes_frozen_strict_parser(self):
        doc = canonical_report()
        self.fr._json(report_bytes(doc).decode("utf-8"))
        self.assertIs(doc.get("passed"), True)
        for k in self.fr.pe.DIGEST_FIELDS:
            self.fr._check_sha256(doc.get(k))
        for k, v in {"version": ident()["version"], "head": ident()["head"],
                     "tree": ident()["tree"], "run-id": ident()["run-id"],
                     "run-attempt": ident()["run-attempt"]}.items():
            self.assertEqual(doc.get(k), v)
        self.pe.check_cases(doc)
        self.assertTrue(all(doc["assertions"].get(k) is True
                            for k in self.fr.PARITY_ASSERTIONS))
        self.assertEqual(doc["consumer-commit"], self.fr.CONSUMER_COMMIT)

    def test_report_with_extra_true_assertions_is_accepted(self):
        doc = canonical_report()
        self.assertGreater(len(report.REQUIRED_ASSERTIONS), len(self.fr.PARITY_ASSERTIONS))
        self.pe.check_cases(doc)

    def test_real_independent_zip_digests_match_release_side_recompute(self):
        web = os.environ.get("LITE_PARITY_REAL_WEB_ZIP")
        lite = os.environ.get("LITE_PARITY_REAL_LITE_ZIP")
        if not web or not lite:
            raise unittest.SkipTest("set the two real same-source ZIP paths for digest recompute")
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            kwargs = dict(web_artifact_sha256="1" * 64,
                          lite_artifact_sha256="2" * 64,
                          web_zip_sha256=report.sha256_bytes(Path(web).read_bytes()),
                          lite_zip_sha256=report.sha256_bytes(Path(lite).read_bytes()),
                          web_zip_path=Path(web), lite_zip_path=Path(lite),
                          version="0.24.6", workdir=work)
            # The real independent module digests come from our bounded readers.
            import zipio
            web_wasm, _ = zipio.restore_web(Path(web).read_bytes(), "0.24.6",
                                            max_wasm=zipio.MAX_GZIP_BYTES)
            lite_wasm, _ = zipio.read_lite_zip(Path(lite).read_bytes(), "0.24.6")
            doc = {"web-artifact-sha256": "1" * 64,
                   "lite-artifact-sha256": "2" * 64,
                   "web-zip-sha256": kwargs["web_zip_sha256"],
                   "lite-zip-sha256": kwargs["lite_zip_sha256"],
                   "web-wasm-sha256": report.sha256_bytes(web_wasm),
                   "lite-wasm-sha256": report.sha256_bytes(lite_wasm)}
            got = self.pe.verify_digests(doc, **kwargs)
            self.assertEqual(got, {k: doc[k] for k in self.fr.pe.DIGEST_FIELDS})
            self.assertEqual(got["web-zip-sha256"], doc["web-zip-sha256"])
            self.assertEqual(got["lite-zip-sha256"], doc["lite-zip-sha256"])
            self.assertNotEqual(got["web-wasm-sha256"], got["lite-wasm-sha256"])
            # A mismatched self-reported digest must be refused by the frozen side.
            bad = dict(doc, **{"web-wasm-sha256": "a" * 64})
            with self.assertRaises(self.fr.Refuse):
                self.pe.verify_digests(bad, **kwargs)


if __name__ == "__main__":
    unittest.main()
