"""Offline control logic: the parity.json producer/consumer contract.

Synthetic data only. These tests guard the release-side inventory's exact
field contract (e326be4), the six real-byte digest fields, strict per-case
PNG/RGBA equality, and the refusal of unavailable/skipped/fake results.
"""

import copy
import json
import unittest

from helpers import canonical_report, report_bytes, sha256
from test_zipio import tiny_wasm

import report

DIGEST_KEYS = ("web-artifact-sha256", "lite-artifact-sha256",
               "web-zip-sha256", "lite-zip-sha256",
               "web-wasm-sha256", "lite-wasm-sha256")


def identity():
    from identity import parse_identity
    return parse_identity({
        "version": "0.24.6", "head": "f" * 40, "tree": "e" * 40,
        "run-id": "48695652290", "run-attempt": "1", "head-branch": "v0.24.6",
        "web-artifact-id": "900001", "lite-artifact-id": "900002",
        "web-artifact-sha256": "a" * 64, "lite-artifact-sha256": "b" * 64,
    })


def real_bytes():
    """Six synthetic-but-real byte strings whose digests the producer derives."""
    return {
        "web-artifact-sha256": b"web outer archive",
        "lite-artifact-sha256": b"lite outer archive",
        "web-zip-sha256": b"web product zip",
        "lite-zip-sha256": b"lite product zip",
        "web-wasm-sha256": tiny_wasm(),
        "lite-wasm-sha256": tiny_wasm(marker="engine_render_png"),
    }


def digests(blobs):
    return {k: sha256(v) for k, v in blobs.items()}


def kit_report(report_doc):
    """The real consumer's diagnostic-shaped JSON, adapted for these tests."""
    names = [c["name"] for c in report_doc["cases"]]
    rows = []
    for c in report_doc["cases"]:
        rows.append({
            "name": c["name"], "psdSha256": c["psd-sha256"],
            "pngShaEqual": True, "rgbaShaEqual": True,
            "differentPixels": 0, "maxChannelDelta": 0, "status": "passed",
            "web": {"psdSha256": c["psd-sha256"],
                    "pngSha256": c["web-png-sha256"], "pngBytes": 510,
                    "rgbaSha256": c["rgba-sha256"], "width": 12, "height": 8,
                    "rgbaBytes": 384},
            "lite": {"psdSha256": c["psd-sha256"],
                     "pngSha256": c["lite-png-sha256"], "pngBytes": 510,
                     "rgbaSha256": c["rgba-sha256"], "width": 12, "height": 8,
                     "rgbaBytes": 384},
            "decoded": {"web": {"width": 12, "height": 8,
                                "rgbaSha256": c["rgba-sha256"]},
                        "lite": {"width": 12, "height": 8,
                                 "rgbaSha256": c["rgba-sha256"]}},
        })
    return {
        "schema": 1, "passed": True, "errors": [],
        "checks": [{"name": n, "pass": True, "detail": "synthetic control"}
                   for n in report.REQUIRED_ASSERTIONS],
        "options": {"samples": names},
        "consumer": {"head": report.CONSUMER_COMMIT,
                     "packageSha256": report.CONSUMER_PACKAGE_SHA256,
                     "lockSha256": report.CONSUMER_LOCK_SHA256},
        "modules": {"web": {"sha256": digests(real_bytes())["web-wasm-sha256"],
                            "bytes": len(tiny_wasm()), "liteMarker": False},
                    "lite": {"sha256": digests(real_bytes())["lite-wasm-sha256"],
                             "bytes": len(tiny_wasm(marker="engine_render_png")),
                             "liteMarker": True}},
        "behaviour": {
            "publicFactory": {"web": {"available": True, "samples": {}},
                              "lite": {"available": True, "samples": {}}},
            "runtime": {"web": {"available": True, "cause": None, "samples": {}},
                        "lite": {"available": True, "cause": None, "samples": {}}},
            "fonts": {"result": {"rendered": True},
                      "fonts": [{"name": "Inter-Regular.ttf"}]},
            "textBounds": {"OLD": [1, 2, 3, 4], "NEW": [1, 2, 4, 4]},
            "errors": {"empty": {"rejected": True}, "truncated": {"rejected": True},
                       "garbage": {"rejected": True}, "reuseAfterError": {"ok": True}},
            "smoke": {"exit": 0},
        },
        "compression": {
            "web": {"raw": len(tiny_wasm()), "gzip9": 1,
                    "brotliQ11Lgwin24": 2, "roundTripMatchesRaw": True},
            "lite": {"raw": len(tiny_wasm(marker="engine_render_png")),
                     "gzip9": 1, "brotliQ11Lgwin24": 2,
                     "roundTripMatchesRaw": True},
        },
        "summary": {"passed": True, "failedChecks": 0, "checks": 0,
                    "samplesPassed": 7, "samplesTotal": 7,
                    "webRuntime": {"available": True, "cause": None},
                    "liteRuntime": {"available": True, "cause": None}},
        "samples": rows,
    }


class TestKitResult(unittest.TestCase):
    def setUp(self):
        self.doc = canonical_report()
        self.kit = kit_report(self.doc)

    def test_real_consumer_result_is_accepted_and_converted(self):
        cases = report.cases_from_kit(self.kit)
        self.assertEqual([c["name"] for c in cases], list(report.CASE_NAMES))
        for c in cases:
            self.assertIs(c["png_equal"], True)
            self.assertIs(c["rgba_equal"], True)
            self.assertEqual(c["lite-png-sha256"], c["web-png-sha256"])
            self.assertEqual(c["different-pixels"], 0)
            self.assertEqual(c["max-channel-delta"], 0)

    def test_rejects_unavailable_skipped_or_failed_consumer_results(self):
        bad = []
        k = copy.deepcopy(self.kit)
        k["passed"] = False
        bad.append(k)
        for status in ("unavailable", "skipped", "failed"):
            k = copy.deepcopy(self.kit)
            k["samples"][0]["status"] = status
            bad.append(k)
        for cause in ("private-Web-layout-unsupported", "NO_INPUT"):
            k = copy.deepcopy(self.kit)
            k["behaviour"]["runtime"]["web"]["available"] = False
            k["behaviour"]["runtime"]["web"]["cause"] = cause
            bad.append(k)
        for k in bad:
            with self.subTest(kit=k.get("summary")), self.assertRaises(report.Refuse):
                report.cases_from_kit(k)

    def test_rejects_only_rgba_equality_when_png_bytes_differ(self):
        k = copy.deepcopy(self.kit)
        k["samples"][0]["lite"]["pngSha256"] = "f" * 64
        with self.assertRaises(report.Refuse):
            report.cases_from_kit(k)

    def test_rejects_missing_case_wrong_names_or_differing_pixels(self):
        variants = []
        k = copy.deepcopy(self.kit)
        k["samples"] = k["samples"][:-1]
        variants.append(k)
        k = copy.deepcopy(self.kit)
        k["samples"][0]["name"] = "other"
        variants.append(k)
        k = copy.deepcopy(self.kit)
        k["samples"][0]["differentPixels"] = 1
        variants.append(k)
        k = copy.deepcopy(self.kit)
        k["samples"][0]["decoded"]["web"]["rgbaSha256"] = "f" * 64
        variants.append(k)
        for k in variants:
            with self.subTest(), self.assertRaises(report.Refuse):
                report.cases_from_kit(k)

    def test_rejects_wrong_consumer_commit_or_lock_or_abi(self):
        variants = []
        k = copy.deepcopy(self.kit)
        k["consumer"]["head"] = "a" * 40
        variants.append(k)
        k = copy.deepcopy(self.kit)
        k["consumer"]["lockSha256"] = "f" * 64
        variants.append(k)
        for side in ("web", "lite"):
            k = copy.deepcopy(self.kit)
            k["behaviour"]["runtime"][side]["available"] = False
            variants.append(k)
        k = copy.deepcopy(self.kit)
        k["behaviour"]["errors"]["reuseAfterError"]["ok"] = False
        variants.append(k)
        for k in variants:
            with self.subTest(), self.assertRaises(report.Refuse):
                report.assertions_from_kit(k)

    def test_assertions_include_the_ten_reviewed_names(self):
        assertions = report.assertions_from_kit(self.kit)
        for name in report.PARITY_ASSERTIONS:
            self.assertIs(assertions[name], True)


class TestBuildAndVerify(unittest.TestCase):
    def setUp(self):
        self.ident = identity()
        self.blobs = real_bytes()
        self.digests = digests(self.blobs)
        self.kit = kit_report(canonical_report())

    def build(self):
        return report.build_report(self.ident, self.digests, self.kit,
                                   consumer_dist_sha256="5" * 64,
                                   web_restore={"format": "photocraft-parts 1",
                                                "parts": 2, "gzip-bytes": 10,
                                                "gzip-sha256": "6" * 64,
                                                "lite-marker": False})

    def test_builds_a_release_side_bound_report_from_real_digests(self):
        doc = self.build()
        self.assertIs(doc["passed"], True)
        self.assertEqual(doc["version"], "0.24.6")
        self.assertEqual(doc["head"], "f" * 40)
        self.assertEqual(doc["tree"], "e" * 40)
        self.assertEqual(doc["run-id"], "48695652290")
        self.assertEqual(doc["run-attempt"], "1")
        self.assertEqual(doc["web-artifact-id"], "900001")
        self.assertEqual(doc["lite-artifact-id"], "900002")
        self.assertEqual(doc["consumer-commit"], report.CONSUMER_COMMIT)
        for key in DIGEST_KEYS:
            self.assertEqual(doc[key], self.digests[key])
        verify_report(doc, self.ident, self.blobs)

    def test_report_bytes_are_canonical_and_duplicate_key_free(self):
        raw = report_bytes(self.build())
        parsed = report.json_loads(raw.decode())
        self.assertIs(parsed["passed"], True)
        self.assertEqual(sha256(raw), sha256(report_bytes(parsed)))

    def test_recompute_rejects_a_self_reported_or_mismatched_digest(self):
        for key in DIGEST_KEYS:
            doc = self.build()
            doc[key] = "0" * 64
            with self.subTest(key=key), self.assertRaises(report.Refuse):
                verify_report(doc, self.ident, self.blobs)

    def test_recompute_rejects_identical_or_missing_digest_fields(self):
        doc = self.build()
        del doc["web-wasm-sha256"]
        with self.assertRaises(report.Refuse):
            verify_report(doc, self.ident, self.blobs)
        doc = self.build()
        doc["lite-wasm-sha256"] = doc["web-wasm-sha256"]
        with self.assertRaises(report.Refuse):
            verify_report(doc, self.ident, self.blobs)

    def test_build_requires_real_digests_not_copied_from_the_kit(self):
        wrong = dict(self.digests)
        wrong["web-wasm-sha256"] = "0" * 64
        with self.assertRaises(report.Refuse):
            report.build_report(self.ident, wrong, self.kit,
                                consumer_dist_sha256="5" * 64,
                                web_restore={"format": "photocraft-parts 1",
                                             "parts": 2, "gzip-bytes": 10,
                                             "gzip-sha256": "6" * 64,
                                             "lite-marker": False})

    def test_release_side_checks_reject_forged_or_partial_reports(self):
        doc = self.build()
        variants = []
        for key, value in (("passed", 1), ("passed", "true"),
                           ("version", "0.24.7"), ("head", "a" * 40),
                           ("run-attempt", "2"), ("web-artifact-id", "9"),
                           ("consumer-commit", "a" * 40)):
            c = copy.deepcopy(doc)
            c[key] = value
            variants.append(c)
        c = copy.deepcopy(doc)
        c["cases"][0]["png_equal"] = 1
        variants.append(c)
        c = copy.deepcopy(doc)
        c["cases"][0]["lite-png-sha256"] = "f" * 64
        variants.append(c)
        c = copy.deepcopy(doc)
        c["cases"][0]["different-pixels"] = True
        variants.append(c)
        c = copy.deepcopy(doc)
        c["assertions"]["text-bounds"] = 1
        variants.append(c)
        c = copy.deepcopy(doc)
        c["cases"] = c["cases"][:-1]
        variants.append(c)
        for c in variants:
            with self.subTest(), self.assertRaises(report.Refuse):
                verify_report(c, self.ident, self.blobs)


def verify_report(doc, ident, blobs):
    """Local adapter for the pure verify helpers used by both sides."""
    report.verify_release_fields(doc, ident)
    report.verify_cases(doc, ident)
    report.verify_digests(doc, {k: sha256(v) for k, v in blobs.items()})


if __name__ == "__main__":
    unittest.main()
