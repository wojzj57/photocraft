"""End-to-end offline rehearsal of the real entrypoint CLI.

Every archive/identity here is a small synthetic in-memory fixture that uses
the REAL formats (Info-ZIP Web site, Actions descriptor outer, Lite four-file
carrier, strict identity JSON). No consumer WASM is executed, no network, no
worktree-external path and no real sample is committed. Wrong ZIP, wrong ID and
failed JSON must be nonzero with no success report; a stale success file must
never be exposed as this run's success.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rehearsal
from test_formats import descriptor_outer, infozip_web

ROOT = Path(__file__).resolve().parent.parent
ENTRYPOINT = ROOT / "entrypoint.py"
V = "0.24.6"
H = "a" * 40
Y = "b" * 40
P = "c" * 40
R = "48637608089"
B = "1"
WID, LID = "149483587195", "149483587196"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def lite_product_zip():
    """A minimal valid 17-member Lite product ZIP (real format, tiny bytes)."""
    from test_zipio import tiny_wasm
    import zipfile, io
    root = f"photocraft-lite-{V}/"
    names = ["ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js",
             "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts",
             "README.md", "manifest.json", "LICENSE-MIT", "LICENSE-APACHE",
             "NOTICE", "ATTRIBUTION.md", "licenses/OFL-Inter.txt",
             "licenses/OFL-JetBrainsMono.txt",
             "photocraft-lite.mjs", "photocraft-lite.cmd",
             "photocraft-lite", "package.json"]
    blobs = {root + n: b"x" * 8 for n in names}
    blobs[root + "ag-psd-photocraft_bg.wasm"] = tiny_wasm(marker="engine_render_png")
    sums = "".join(sha(v) + "  " + k[len(root):] + "\n"
                   for k, v in sorted(blobs.items()))
    blobs[root + "SHA256SUMS"] = sums.encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for k, v in blobs.items():
            i = zipfile.ZipInfo(k)
            i.compress_type = zipfile.ZIP_STORED
            if k == root + "photocraft-lite":
                i.create_system = 3
                i.external_attr = 0o100755 << 16
            else:
                i.external_attr = 0o100644 << 16
            z.writestr(i, v)
    return out.getvalue()


def cli_acceptance(zip_bytes):
    """A synthetic cliAcceptance record bound to the real tiny ZIP bytes."""
    import io, zipfile
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        blobs = {i.filename: zf.read(i) for i in zf.infolist()}
    root = f"photocraft-lite-{V}/"
    keys = {"wasmSha256": "ag-psd-photocraft_bg.wasm",
            "packageJsonSha256": "package.json",
            "entrySha256": "photocraft-lite.mjs",
            "cmdSha256": "photocraft-lite.cmd",
            "launcherSha256": "photocraft-lite"}
    doc = {"schema": 1, "version": V,
           **{k: sha(blobs[root + n]) for k, n in keys.items()},
           "checks": [{"name": n, "pass": True} for n in ("cli-help", "cli-render")],
           "cases": [{"label": "missing-input", "exit": 2, "category": "usage"}],
           "summary": {"total": 2, "passed": 2, "failed": 0}, "errors": []}
    return doc


def verdict(zip_bytes, ident):
    digest = sha(zip_bytes)
    return {
        "schema": 1, "version": V, "head": H, "tree": Y,
        "source": {"kind": "git", "commit": H, "tree": Y},
        "packager": "photocraft-lite",
        "zip": {"sha256": digest, "bytes": len(zip_bytes)},
        "verification": {"errors": [], "summary": {"passed": 3, "failed": 0, "total": 3},
                         "checks": [{"name": n, "pass": True}
                                    for n in ("source", "zip", "abi")]},
        "cliAcceptance": cli_acceptance(zip_bytes),
    }


def provenance(zip_bytes, ident):
    digest = sha(zip_bytes)
    return {"artifact-name": ident["lite-artifact-name"],
            "zip-name": f"photocraft-lite-{V}.zip", "zip-sha256": digest,
            "version": V, "source-sha": H, "source-tree": Y,
            "merge-sha": P, "run-id": R, "run-attempt": B,
            "caller_github_repository": "wojzj57/photocraft",
            "caller_github_repository_id": "1416703228",
            "caller_github_run_id": R, "caller_github_run_attempt": B,
            "caller_github_event_name": "pull_request", "event-name": "pull_request",
            "source-ref": rehearsal.HEAD_BRANCH, "caller_github_ref": "refs/pull/26/merge",
            "caller_github_sha": P}


def lite_outer(zip_bytes, ident, prov=None):
    digest = sha(zip_bytes)
    return descriptor_outer({
        f"photocraft-lite-{V}.zip": zip_bytes,
        f"photocraft-lite-{V}.zip.sha256": f"{digest}  photocraft-lite-{V}.zip\n".encode(),
        "ci-provenance.json": json.dumps(provenance(zip_bytes, ident) if prov is None else prov).encode(),
        "verification.json": json.dumps(verdict(zip_bytes, ident)).encode(),
    })


def metadata(meta_id, name, digest, size, branch):
    return {"id": meta_id, "name": name, "expired": False,
            "expires_at": "2999-01-01T00:00:00Z", "size_in_bytes": size,
            "digest": "sha256:" + digest,
            "workflow_run": {"id": R, "head_sha": H, "head_branch": branch,
                             "repository_id": "1416703228",
                             "head_repository_id": "1416703228"}}


def rehearsal_identity(web_digest, lite_digest):
    return {"scope": "pr-rehearsal", "event-name": "pull_request",
            "repository": "wojzj57/photocraft", "repository-id": "1416703228",
            "actor": "wojzj57", "head-branch": "wojzj57/photocraft-lite-rehearsal-pr-2",
            "head": H, "tree": Y, "merge-sha": P, "pr-number": "26",
            "version": V, "run-id": R, "run-attempt": B,
            "web-artifact-id": WID, "lite-artifact-id": LID,
            "web-artifact-sha256": web_digest,
            "lite-artifact-sha256": lite_digest}


class RehearsalE2ETests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pc-e2e-")
        self.d = Path(self.tmp.name)
        self.scratch = self.d / "scratch"
        self.out = self.d / "out"
        self.scratch.mkdir()
        self.out.mkdir()
        self.web_zip = infozip_web()
        self.lite_zip = lite_product_zip()
        self.ident = rehearsal.parse_identity(rehearsal_identity("0" * 64, "1" * 64))
        self.web_outer = descriptor_outer({f"photocraft-web-{V}.zip": self.web_zip})
        self.lo = lite_outer(self.lite_zip, self.ident)
        self.ident["web-artifact-sha256"] = sha(self.web_outer)
        self.ident["lite-artifact-sha256"] = sha(self.lo)
        self.write_inputs()

    def tearDown(self):
        self.tmp.cleanup()

    def write_inputs(self):
        w = self.d / "web.outer.zip"
        l = self.d / "lite.outer.zip"
        w.write_bytes(self.web_outer)
        l.write_bytes(self.lo)
        self.w, self.l = w, l
        self.ip = self.d / "identity.json"
        self.ip.write_text(json.dumps({
            k: v for k, v in self.ident.items() if k in rehearsal.REQUIRED_KEYS}))
        self.wm = self.d / "web.meta.json"
        self.lm = self.d / "lite.meta.json"
        self.wm.write_text(json.dumps(metadata(
            WID, self.ident["web-artifact-name"], sha(self.web_outer),
            len(self.web_outer), "wojzj57/photocraft-lite-rehearsal-pr-2")))
        self.lm.write_text(json.dumps(metadata(
            LID, self.ident["lite-artifact-name"], sha(self.lo),
            len(self.lo), "wojzj57/photocraft-lite-rehearsal-pr-2")))

    def run_entry(self, *, expect_success=False, allow_stale=False):
        argv = [sys.executable, str(ENTRYPOINT), "--mode", "pr-rehearsal",
                "--identity", str(self.ip), "--web-outer", str(self.w),
                "--lite-outer", str(self.l), "--web-metadata", str(self.wm),
                "--lite-metadata", str(self.lm), "--consumer", str(self.d),
                "--consumer-lock", str(self.d / "none"),
                "--fixtures", str(self.d), "--scratch", str(self.scratch),
                "--report-out", str(self.out)]
        r = subprocess.run(argv, capture_output=True, text=True, check=False)
        if expect_success:
            self.assertEqual(r.returncode, 0, r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0)
            if not allow_stale:
                self.assertFalse((self.out / "rehearsal.json").exists())
        return r

    def test_provenance_is_bound_to_the_actual_entry_even_after_repacking(self):
        import argparse
        import entrypoint
        import identity
        import rehearsal_caller
        import rehearsal_identity as resolver

        def compose(event, change=None):
            branch = {"pull_request": rehearsal.HEAD_BRANCH, "push": "wojzj57/photocraft-lite-distribution",
                      "workflow_dispatch": "v" + V}[event]
            ref = {"pull_request": "refs/pull/26/merge", "push": "refs/heads/" + branch,
                   "workflow_dispatch": "refs/tags/" + branch}[event]
            pr = event == "pull_request"
            prov = provenance(self.lite_zip, self.ident)
            prov.update({"source-ref": branch if pr else ref, "caller_github_ref": ref,
                         "event-name": event, "caller_github_event_name": event,
                         "merge-sha": P if pr else "", "caller_github_sha": P if pr else H})
            if change:
                key, value = change
                if value is missing:
                    del prov[key]
                else:
                    prov[key] = value
            # Recompute the outer digest and REST size so only the inner claim is wrong.
            lo = lite_outer(self.lite_zip, self.ident, prov)
            self.l.write_bytes(lo)
            web = metadata(WID, self.ident["web-artifact-name"] if pr else "release-web",
                           sha(self.web_outer), len(self.web_outer), branch)
            lite = metadata(LID, self.ident["lite-artifact-name"], sha(lo), len(lo), branch)
            self.wm.write_text(json.dumps(web))
            self.lm.write_text(json.dumps(lite))
            ident = rehearsal_identity(sha(self.web_outer), sha(lo))
            if event == "push":
                ident, _, _ = resolver.resolve([web, lite], {
                    "VERSION": V, "SOURCE_SHA": H, "TREE_SHA": Y, "GITHUB_RUN_ID": R,
                    "LITE_ID": LID, "LITE_NAME": lite["name"], "LITE_DIGEST": sha(lo)})
            elif not pr:
                ident = {k: ident[k] for k in identity.REQUIRED_KEYS}
                ident["head-branch"] = branch
            self.ip.write_text(json.dumps(ident))
            args = argparse.Namespace(identity=self.ip, web_outer=self.w, lite_outer=self.l,
                                      web_metadata=self.wm, lite_metadata=self.lm, scratch=self.scratch,
                                      consumer=self.d, consumer_lock=self.d / "none", fixtures=self.d,
                                      report_out=self.out, out=self.out / "parity.json")
            if event == "push":
                rehearsal_caller.compose(args)
            else:
                entrypoint.compose(args, entrypoint.PR_REHEARSAL if pr else entrypoint.PRODUCTION)

        missing = object()
        for event in ("push", "pull_request", "workflow_dispatch"):
            # A valid carrier reaches the next independent input. No Node or fake report.
            with self.subTest(event=event):
                with self.assertRaises(FileNotFoundError) as error:
                    compose(event)
                self.assertEqual(Path(error.exception.filename), self.d / "package.json")
            wrong_event = "workflow_dispatch" if event == "push" else "push"
            for key, value in (
                ("merge-sha", missing), ("merge-sha", None), ("merge-sha", False),
                ("merge-sha", H), ("merge-sha", "" if event == "pull_request" else P),
                ("merge-sha", "d" * 40), ("source-ref", "other"), ("source-sha", P),
                ("source-tree", H), ("caller_github_sha", H if event == "pull_request" else P),
                ("caller_github_ref", "refs/heads/other"), ("event-name", wrong_event),
                ("caller_github_event_name", wrong_event), ("caller_github_event_name", "workflow_call"),
                ("run-id", "123"), ("caller_github_run_id", "123"), ("caller_github_repository", None),
                ("caller_github_run_attempt", 1), ("zip-sha256", "0" * 64),
            ):
                with self.subTest(event=event, key=key, value=value), self.assertRaisesRegex(
                        identity.Refuse, "Lite provenance disagrees on " + key):
                    compose(event, (key, value))
        self.assertEqual(list(self.out.iterdir()), [])

    def test_wrong_web_zip_is_nonzero_with_no_success_report(self):
        self.web_zip = infozip_web(parts=("ab",))
        self.web_outer = descriptor_outer({f"photocraft-web-{V}.zip": self.web_zip})
        self.ident["web-artifact-sha256"] = sha(self.web_outer)
        self.write_inputs()
        r = self.run_entry()
        self.assertIn("refused", r.stderr)

    def test_wrong_artifact_id_is_nonzero_with_no_success_report(self):
        self.wm.write_text(json.dumps(metadata(
            "999", self.ident["web-artifact-name"], sha(self.web_outer),
            len(self.web_outer), "wojzj57/photocraft-lite-rehearsal-pr-2")))
        r = self.run_entry()
        self.assertIn("refused", r.stderr)

    def test_failed_json_exit_zero_is_nonzero_with_no_success_report(self):
        # A malformed strict JSON identity (duplicate key) must fail closed.
        self.ip.write_text('{"scope":"pr-rehearsal","scope":"pr-rehearsal"}')
        r = self.run_entry()
        self.assertIn("refused", r.stderr)

    def test_stale_success_report_is_not_reused_or_exposed(self):
        stale = self.out / "rehearsal.json"
        stale.write_text('{"releaseEligible":true,"passed":true}')
        r = self.run_entry(allow_stale=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(stale.exists(), "user/caller original file is not deleted")
        self.assertEqual(stale.read_text(), '{"releaseEligible":true,"passed":true}')
        self.assertIn("already contains", r.stderr)

    def test_rehearsal_identity_strictly_checks_same_repo_actor_pr_and_archives(self):
        base = {k: v for k, v in self.ident.items() if k in rehearsal.REQUIRED_KEYS}
        for key, bad in (("repository", "other/repo"), ("actor", "someone"),
                         ("pr-number", "27"), ("head", "d" * 40),
                         ("tree", "d" * 40), ("merge-sha", "d" * 40),
                         ("version", "0.24.7"), ("run-id", "1"),
                         ("run-attempt", "2"), ("repository-id", "1"),
                         ("scope", "production"),
                         ("event-name", "push"),
                         ("head-branch", "v0.24.6")):
            doc = dict(base); doc[key] = bad
            if key in ("repository", "repository-id", "actor", "scope",
                       "event-name", "head-branch", "run-attempt"):
                with self.assertRaises(rehearsal.Refuse):
                    rehearsal.parse_identity(doc)
                continue
            parsed = rehearsal.parse_identity(doc)
            self.assertEqual(parsed[key], bad)
            self.assertNotEqual(parsed.get("web-artifact-name"),
                                self.ident["web-artifact-name"] if key in
                                ("head", "version", "run-id", "run-attempt") else None)
        # The strict identity parser derives names from H/Y/P/V/R/B; binding
        # those names to the two archives is what refuses a mismatch.
        self.assertEqual(self.ident["lite-artifact-name"],
                         f"lite-{V}-{H[:12]}-{R}-{B}")
        self.assertEqual(self.ident["web-artifact-name"],
                         f"rehearsal-web-{V}-{H[:12]}-{R}-{B}")
        self.assertEqual(self.ident["evidence-artifact-name"],
                         f"rehearsal-parity-{H[:12]}-{R}-{B}")


if __name__ == "__main__":
    unittest.main()
