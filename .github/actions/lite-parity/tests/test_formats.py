"""Real-format positive/negative tests: Info-ZIP Web site, descriptor outer,
Lite four-file carrier, PR rehearsal identity, truthful kit assertions.

All ZIPs here are small synthetic in-memory archives built by helpers. They
exercise the same byte formats as real product/outer archives, with no external
path, product fixture, consumer checkout or network.
"""

import hashlib
import io
import json
import struct
import unittest
import zipfile

import identity
import rehearsal
import report
import zipio
from helpers import make_zip, sha256
from test_zipio import tiny_wasm


def infozip_web(version="0.24.6", *, parts=("aa",), wasm=None,
                boot=True, htaccess=True, snippets=True, dirs=True):
    """Mimic packaging/web/package.sh's zip -r site layout in memory."""
    root = "photocraft-web-" + version + "/"
    stem = "photocraft-web-testsynth"
    gz = __import__("gzip").compress(wasm or tiny_wasm())
    blobs = {}
    if dirs:
        for d in (root, root + "app/", root + "snippets/",
                  root + "snippets/eframe-d31a8450ea12dfc1/"):
            blobs[d] = b""
    blobs[root + "index.html"] = b"<html>boot</html>"
    blobs[root + "app/photocraft-web.js"] = b"// glue"
    if snippets:
        blobs[root + "snippets/eframe-d31a8450ea12dfc1/inline0.js"] = b"// snippet"
    if htaccess:
        blobs[root + ".htaccess"] = b"# sample server config"
    if boot:
        blobs[root + "photocraft-web-boot-a84ceaca6ab37a7e_bg.wasm"] = \
            b"\x00asm\x01\x00\x00\x00" + b"\x01" * 8
    n = len(parts)
    chunk = (len(gz) + n - 1) // n or 1
    pieces = [gz[i * chunk:(i + 1) * chunk] for i in range(n)]
    names = [stem + ".part-" + s for s in parts]
    blobs[root + "app/parts.txt"] = ("photocraft-parts 1\n" +
                                     "".join(x + "\n" for x in names)).encode()
    for name, piece in zip(names, pieces):
        blobs[root + "app/" + name] = piece
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in blobs.items():
            i = zipfile.ZipInfo(name)
            i.external_attr = (0o40755 if name.endswith("/") else 0o100644) << 16
            i.compress_type = zipfile.ZIP_STORED if name.endswith("/") else zipfile.ZIP_DEFLATED
            z.writestr(i, data)
    return out.getvalue()


def descriptor_outer(entries, *, flags=0x08):
    """Actions-style outer ZIP with zero local sizes and a data descriptor."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in entries.items():
            i = zipfile.ZipInfo(name)
            i.compress_type = zipfile.ZIP_DEFLATED
            i.flag_bits = flags  # zipfile will write a data descriptor
            z.writestr(i, data)
    return out.getvalue()


class WebSiteTests(unittest.TestCase):
    def test_real_infozip_site_layout_restores_app_without_selecting_boot(self):
        z = infozip_web()
        wasm, info = zipio.restore_web(z, "0.24.6", max_wasm=1 << 20)
        self.assertEqual(info["wasm-sha256"], sha256(wasm))
        self.assertFalse(info["lite-marker"])
        self.assertTrue(info["boot-present"])
        self.assertTrue(info["htaccess-present"])
        self.assertGreaterEqual(info["directory-count"], 2)
        self.assertEqual(info["format"], "photocraft-parts 1")

    def test_legal_zero_length_directories_and_boot_are_allowed_only_on_web(self):
        self.assertIn("photocraft-web-0.24.6/",
                      zipio.read_zip(infozip_web(), max_total=1 << 20,
                                     allow_directories=True))
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(infozip_web(), max_total=1 << 20)

    def test_link_or_nonempty_directory_or_traversal_is_refused(self):
        z = bytearray(infozip_web())
        # turn one directory's external mode into a symlink
        pos = z.find(b"PK\x01\x02")
        struct.pack_into("<I", z, pos + 38, 0o120777 << 16)
        with self.assertRaises(zipio.Refuse):
            zipio.read_zip(bytes(z), max_total=1 << 20, allow_directories=True)
        for raw in ("../evil", "app/../../x", "a\\b"):
            buf = bytearray(infozip_web())
            buf = bytearray(bytes(buf).replace(b"app/parts.txt", raw.encode(), 1))
            with self.assertRaises(zipio.Refuse):
                zipio.read_zip(bytes(buf), max_total=1 << 20, allow_directories=True)

    def test_boot_never_becomes_the_compared_module(self):
        app = tiny_wasm(marker="app_export")
        z = infozip_web(parts=("aa",), wasm=app)
        wasm, _ = zipio.restore_web(z, "0.24.6", max_wasm=1 << 20)
        self.assertEqual(wasm, app)
        self.assertEqual(wasm[:8], zipio.WASM_MAGIC)
        self.assertNotEqual(wasm, tiny_wasm(marker="boot_export"))

    def test_bad_parts_and_placeholder_are_refused(self):
        good = b"\x00asm\x01\x00\x00\x00" + b"\x03" * 8
        cases = [
            infozip_web(parts=("ab",)),
            infozip_web(parts=("aa", "aa")),
            infozip_web(parts=("aa", "ac")),
            infozip_web(wasm=b"12345678"),
        ]
        for z in cases:
            with self.assertRaises(zipio.Refuse):
                zipio.restore_web(z, "0.24.6", max_wasm=1 << 20)


class DescriptorOuterTests(unittest.TestCase):
    def test_descriptor_carrier_reads_flat_member_by_central_directory(self):
        payload = b"real product ZIP bytes"
        z = descriptor_outer({"photocraft-web-0.24.6.zip": payload})
        got = zipio.read_flat_carrier(z, "photocraft-web-0.24.6.zip",
                                      max_total=1 << 20)
        self.assertEqual(got, payload)

    def test_descriptor_carrier_rejects_wrong_name_or_extra_member(self):
        z = descriptor_outer({"a.zip": b"x", "b.zip": b"y"})
        with self.assertRaises(zipio.Refuse):
            zipio.read_flat_carrier(z, "a.zip", max_total=1 << 20)

    def test_descriptor_carrier_rejects_crc_and_size_forgery(self):
        z = bytearray(descriptor_outer({"a.zip": b"hello world"}))
        pos = z.find(b"PK\x01\x02")
        struct.pack_into("<I", z, pos + 16, 1)
        with self.assertRaises(zipio.Refuse):
            zipio.read_flat_carrier(bytes(z), "a.zip", max_total=1 << 20)

    def test_lite_four_file_carrier_is_exact_and_bound(self):
        z = descriptor_outer({
            "photocraft-lite-0.24.6.zip": b"ZIP",
            "photocraft-lite-0.24.6.zip.sha256": b"%064x  photocraft-lite-0.24.6.zip\n" % 7,
            "ci-provenance.json": b"{}",
            "verification.json": b"{}",
        })
        names = zipio.lite_carrier_names("0.24.6")
        got = zipio.read_named_carrier(z, names, max_total=1 << 20)
        self.assertEqual(set(got), set(names))
        self.assertEqual(got["photocraft-lite-0.24.6.zip"], b"ZIP")
        with self.assertRaises(zipio.Refuse):
            zipio.read_named_carrier(descriptor_outer({"a": b"x", "b": b"y"}),
                                     zipio.lite_carrier_names("0.24.6"),
                                     max_total=1 << 20)

    def test_sidecar_and_provenance_bind_to_real_zip_digest(self):
        zbytes = b"ZIP"
        sidecar = ("%s  photocraft-lite-0.24.6.zip\n" % sha256(zbytes)).encode()
        ident = {"version": "0.24.6", "head": "f" * 40, "tree": "e" * 40,
                 "head-branch": "v0.24.6", "run-id": "48695652290", "run-attempt": "1",
                 "lite-artifact-name": "lite-0.24.6-ffffffffffff-48695652290-1"}
        provenance = json.dumps({
            "zip-sha256": sha256(zbytes), "version": "0.24.6",
            "zip-name": "photocraft-lite-0.24.6.zip", "artifact-name": ident["lite-artifact-name"],
            "source-sha": "f" * 40, "source-tree": "e" * 40, "merge-sha": "",
            "source-ref": "refs/tags/v0.24.6", "event-name": "workflow_dispatch",
            "run-id": "48695652290", "run-attempt": "1",
            "caller_github_repository": identity.REPOSITORY,
            "caller_github_repository_id": identity.REPOSITORY_ID,
            "caller_github_run_id": "48695652290", "caller_github_run_attempt": "1",
            "caller_github_sha": "f" * 40, "caller_github_ref": "refs/tags/v0.24.6",
            "caller_github_event_name": "workflow_dispatch",
        }).encode()
        verdict = json.dumps({"schema": 1, "version": "0.24.6",
                              "head": "f" * 40, "tree": "e" * 40,
                              "source": {"kind": "git", "commit": "f" * 40,
                                         "tree": "e" * 40},
                              "zip": {"sha256": sha256(zbytes), "bytes": len(zbytes)},
                              "verification": {"errors": [], "summary": {"passed": 1, "total": 1, "failed": 0},
                                               "checks": [{"name": "x", "pass": True}]}}).encode()
        got = {"photocraft-lite-0.24.6.zip": zbytes,
               "photocraft-lite-0.24.6.zip.sha256": sidecar,
               "ci-provenance.json": provenance, "verification.json": verdict}
        ok = identity.check_lite_carrier(got, ident, event_name="workflow_dispatch")
        self.assertEqual(ok["zip-sha256"], sha256(zbytes))
        bad = dict(got, **{"ci-provenance.json": provenance.replace(b'"1"', b'"2"')})
        with self.assertRaises(identity.Refuse):
            identity.check_lite_carrier(bad, ident, event_name="workflow_dispatch")


class RehearsalIdentityTests(unittest.TestCase):
    def base(self):
        return {"scope": "pr-rehearsal", "event-name": "pull_request",
                "repository": "wojzj57/photocraft",
                "repository-id": "1416703228", "actor": "wojzj57",
                "head-branch": "wojzj57/photocraft-lite-rehearsal-pr-2",
                "head": "f" * 40, "tree": "e" * 40, "merge-sha": "d" * 40,
                "pr-number": "17", "version": "0.24.6",
                "run-id": "48695652290", "run-attempt": "1",
                "web-artifact-id": "900001", "lite-artifact-id": "900002",
                "web-artifact-sha256": "1" * 64,
                "lite-artifact-sha256": "2" * 64}

    def test_rehearsal_parses_and_derives_names(self):
        ident = rehearsal.parse_identity(self.base())
        self.assertEqual(ident["scope"], "pr-rehearsal")
        self.assertEqual(ident["web-artifact-name"],
                         "rehearsal-web-0.24.6-ffffffffffff-48695652290-1")
        self.assertEqual(ident["lite-artifact-name"],
                         "lite-0.24.6-ffffffffffff-48695652290-1")
        self.assertEqual(ident["evidence-artifact-name"],
                         "rehearsal-parity-ffffffffffff-48695652290-1")
        self.assertEqual(ident["head-branch"], "wojzj57/photocraft-lite-rehearsal-pr-2")

    def test_production_identity_still_requires_exact_tag(self):
        values = dict(self.base())
        values.pop("pr-number")
        with self.assertRaises(identity.Refuse):
            identity.parse_identity(values)
        prod = {"version": "0.24.6", "head": "f" * 40, "tree": "e" * 40,
                "run-id": "48695652290", "run-attempt": "1",
                "head-branch": "v0.24.6",
                "web-artifact-id": "900001", "lite-artifact-id": "900002",
                "web-artifact-sha256": "1" * 64, "lite-artifact-sha256": "2" * 64}
        self.assertEqual(identity.parse_identity(prod)["web-artifact-name"], "release-web")

    def test_rehearsal_refuses_wrong_repo_actor_pr_or_branch(self):
        for key, value in [("repository", "other/repo"), ("actor", "someone"),
                           ("pr-number", "0"), ("run-attempt", "2"),
                           ("head-branch", "main"), ("event-name", "push"),
                           ("scope", "production")]:
            d = dict(self.base(), **{key: value})
            with self.assertRaises(rehearsal.Refuse):
                rehearsal.parse_identity(d)

    def test_rehearsal_metadata_checks_head_and_branch(self):
        ident = rehearsal.parse_identity(self.base())
        meta = {"id": "900001", "name": ident["web-artifact-name"],
                "expired": False, "expires_at": "2099-01-01T00:00:00Z",
                "size_in_bytes": 100, "digest": "sha256:" + "1" * 64,
                "workflow_run": {"id": "48695652290", "head_sha": "f" * 40,
                                 "head_branch": "wojzj57/photocraft-lite-rehearsal-pr-2",
                                 "repository_id": "1416703228",
                                 "head_repository_id": "1416703228"}}
        rehearsal.check_artifact_metadata(meta, ident, "web")
        meta["workflow_run"]["head_branch"] = "v0.24.6"
        with self.assertRaises(rehearsal.Refuse):
            rehearsal.check_artifact_metadata(meta, ident, "web")

    def test_rehearsal_output_is_not_release_eligible(self):
        doc = rehearsal.build_rehearsal(self.base(), {"passed": True},
                                         {"k": "v"})
        self.assertFalse(doc["releaseEligible"])
        self.assertEqual(doc["scope"], "pr-rehearsal")
        self.assertNotIn("passed", doc)
        self.assertIn("algorithm", doc)
        self.assertEqual(rehearsal.REHEARSAL_FILE, "rehearsal.json")


class TruthfulAssertionTests(unittest.TestCase):
    def test_missing_or_false_top_level_check_does_not_fill_true(self):
        kit = {"consumer": {"head": identity.CONSUMER_COMMIT,
                            "packageSha256": identity.CONSUMER_PACKAGE_SHA256,
                            "lockSha256": identity.CONSUMER_LOCK_SHA256},
               "behaviour": {}}
        with self.assertRaises(report.Refuse):
            report.assertions_from_kit(kit)
        full = json.loads(json.dumps(kit))
        full["behaviour"] = {
            "runtime": {"web": {"available": True}, "lite": {"available": True}},
            "publicFactory": {"web": {"available": True}, "lite": {"available": True}},
            "fonts": {"fonts": [{"name": "x"}], "result": {"rendered": True}},
            "errors": {"empty": {"rejected": True}, "truncated": {"rejected": True},
                       "garbage": {"rejected": True}, "reuseAfterError": {"ok": True}},
            "textBounds": {"OLD": [1, 2, 3, 4], "NEW": [2, 3, 4, 5]},
            "smoke": {"exit": 0}}
        full["checks"] = [{"name": n, "pass": True}
                          for n in report.REQUIRED_ASSERTIONS]
        full["modules"] = {"web": {"bytes": 10, "liteMarker": False},
                           "lite": {"bytes": 11, "liteMarker": True}}
        full["compression"] = {
            "web": {"raw": 10, "gzip9": 1, "brotliQ11Lgwin24": 1, "roundTripMatchesRaw": True},
            "lite": {"raw": 11, "gzip9": 1, "brotliQ11Lgwin24": 1, "roundTripMatchesRaw": True}}
        got = report.assertions_from_kit(full)
        self.assertTrue(all(got.values()))
        full["checks"] = [{"name": "consumer-smoke", "pass": False}]
        with self.assertRaises(report.Refuse):
            report.assertions_from_kit(full)


if __name__ == "__main__":
    unittest.main()
