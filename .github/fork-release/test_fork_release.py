#!/usr/bin/env python3
"""Offline behaviour tests for the Fork release control logic.

Everything here is local fake data: miniature real ZIP archives (built in
memory with zipfile), an injected fake transport, and in-memory API snapshots.
No network, no tokens, no subprocess, no real tag/Release/draft, no writes to
the repository. Run:

    python3 -m unittest discover -s .github/fork-release -p 'test_*.py'
"""

from importlib.machinery import SourceFileLoader
from pathlib import Path
import hashlib
import io
import json
import gzip
import tempfile
import unittest
import zipfile
import zlib

fr = SourceFileLoader("fork_release", str(Path(__file__).with_name("fork_release.py"))).load_module()
sim = SourceFileLoader("offline_simulator", str(Path(__file__).with_name("offline_simulator.py"))).load_module()

V = "0.24.7"
T = "a" * 40
M = "b" * 40
F = "c" * 40
Y = "d" * 40
WORKFLOW = sim.workflow_contents(main=False)
WSHA = WORKFLOW["sha"]
R = "51000000001"
B = "1"
U = "477390301"
TAG = "v" + V
REF = "refs/tags/" + TAG
INV_ID = "16470000001"
PLAN_SHA = "1" * 64
SUMS_SHA = "2" * 64
PARITY_SHA = "3" * 64
ZIP_SHA = "9" * 64  # replaced by the real fixture ZIP digest
LITE_ID = "16470000002"


def workflow_refs(ref=REF):
    pin = "88148a57ef09ef407d73c0f385e04cc7f4c2720a"
    return [{"path": "storytold/craft-common-actions/.github/workflows/refresh-contributors.yml@"
                     + pin, "sha": pin},
            *[{"path": f"{fr.REPOSITORY}/.github/workflows/{name}@{F}", "sha": F, "ref": ref}
              for name in ("fork-platforms.yml", "lite.yml")]]


def zip_bytes(members: dict[str, bytes], *, stored=False, comment=b"") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 18, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
            zi.external_attr = 0o100644 << 16
            zf.writestr(zi, data)
        zf.comment = comment
    return buf.getvalue()


def cli_acceptance(version, inner):
    """Synthetic cliAcceptance record bound to the 17-member sample's own bytes.

    Shape only: the ba484022 CLI contract's 32 checks and 15 negative cases
    are read-only static data here; the five digests are computed from this
    locally built sample, never from a real product ZIP or a real attachment.
    The adapter's `_check_cli_acceptance` remains the production check.
    """
    checks = [{"name": n, "pass": True}
              for n in sorted(fr.LITE_CLI_CHECK_NAMES)]
    cases = [{"label": label, "category": category, "exit": exit}
             for label, category, exit in sorted(fr.LITE_CLI_CASES)]
    return {"schema": 1, "version": version,
            "wasmSha256": hashlib.sha256(inner["ag-psd-photocraft_bg.wasm"]).hexdigest(),
            "packageJsonSha256": hashlib.sha256(inner["package.json"]).hexdigest(),
            "entrySha256": hashlib.sha256(inner["photocraft-lite.mjs"]).hexdigest(),
            "cmdSha256": hashlib.sha256(inner["photocraft-lite.cmd"]).hexdigest(),
            "launcherSha256": hashlib.sha256(inner["photocraft-lite"]).hexdigest(),
            "errors": [], "checks": checks, "cases": cases,
            "summary": {"total": len(checks), "passed": len(checks), "failed": 0}}

def web_zip_bytes(version=V, *, dirs=True, dotfiles=True, boot=True,
                  extra_stream=False, order=None, gap=False) -> tuple[bytes, str, str]:
    """Small REAL Info-ZIP shape of packaging/web/package.sh, never executed."""
    wasm = b"\x00asm\x01\x00\x00\x00" + b"web-module-bytes"
    gz = gzip.compress(wasm, compresslevel=9, mtime=0)
    half = (len(gz) + 1) // 2
    names = [f"photocraft-web-{version}.part-{x}" for x in ("aa", "ab")]
    root = f"photocraft-web-{version}"
    app = root + "/app/"
    buf = io.BytesIO()

    def entry(name, data=b"", *, directory=False, stored=False):
        zi = zipfile.ZipInfo(name, date_time=(2026, 12, 18, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_STORED if (directory or stored) else \
            zipfile.ZIP_DEFLATED
        zi.external_attr = (0o40755 if directory else 0o100644) << 16
        return zi, data

    with zipfile.ZipFile(buf, "w") as zf:
        if dirs:
            for d in (root + "/", app, root + "/snippets/"):
                zi, data = entry(d, directory=True)
                zf.writestr(zi, data)
        lines = ["photocraft-parts 1"] + (order if order is not None else names)
        zi, data = entry(app + "parts.txt", ("\n".join(lines) + "\n").encode())
        zf.writestr(zi, data)
        parts = {names[0]: gz[:half], names[1]: gz[half:]}
        if gap:
            parts.pop(names[1])
        if extra_stream:
            parts[names[1]] += gzip.compress(b"extra-stream", compresslevel=9, mtime=0)
        for n, data in parts.items():
            zi, _ = entry(app + n, data, stored=True)
            zf.writestr(zi, data)
        if dotfiles:
            for n in (".htaccess", "_headers"):
                zi, data = entry(root + "/" + n, (n + "-config").encode())
                zf.writestr(zi, data)
        if boot:
            zi, data = entry(root + "/boot.js", b"boot module (never evidence)")
            zf.writestr(zi, data)
        for n, data in ((root + "/index.html", b"index"),
                        (root + "/HOSTING.md", b"hosting notes"),
                        (app + "photocraft-web.js", b"app glue"),
                        (root + "/snippets/inline0.js", b"snippet")):
            zi, _ = entry(n, data)
            zf.writestr(zi, data)
    blob = buf.getvalue()
    return blob, hashlib.sha256(wasm).hexdigest(), hashlib.sha256(blob).hexdigest()


def inner_web_zip(version=V) -> tuple[bytes, str, str]:
    return web_zip_bytes(version)


def encrypted_central_flag(blob: bytes, name: str) -> bytes:
    """Set ONLY the central-directory encryption bit of one member."""
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        i = next(x for x in zf.infolist() if x.filename == name)
        central = i.header_offset
    # Local file header: find its central record by signature, then patch the
    # flag field at +8 in both records so zipfile's own CRC/decompress works.
    import struct
    eocd = blob.rfind(b"PK\x05\x06")
    cd = struct.unpack_from("<I", blob, eocd + 16)[0]
    out = bytearray(blob)
    p = cd
    while blob[p:p + 4] == b"PK\x01\x02":
        n = struct.unpack_from("<H", blob, p + 28)[0]
        if blob[p + 46:p + 46 + n].decode() == name:
            local = struct.unpack_from("<I", blob, p + 42)[0]
            struct.pack_into("<H", out, local + 6, 0x1)
            struct.pack_into("<H", out, p + 8, 0x1)
            break
        p += 46 + n + struct.unpack_from("<H", blob, p + 30)[0] + \
            struct.unpack_from("<H", blob, p + 32)[0]
    return bytes(out)


def inner_lite(version=V, head=F, tree=Y) -> bytes:
    """Synthetic 17-member CLI+WASM Lite ZIP (ba484022 contract, no real bytes).

    Four plain CLI members join the original 13 under the same root; the
    extensionless POSIX launcher alone is 0100755 and Unix-created, every
    other member is 0100644. This is a local synthetic sample: no product is
    built, no downloaded ZIP is executed and no real attachment is handled.
    """
    root = f"photocraft-lite-{version}"
    names = ["ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js",
             "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts",
             "README.md", "LICENSE-MIT", "LICENSE-APACHE", "NOTICE",
             "ATTRIBUTION.md", "licenses/OFL-Inter.txt",
             "licenses/OFL-JetBrainsMono.txt"]
    cli = ["photocraft-lite.mjs", "photocraft-lite.cmd",
           "photocraft-lite", "package.json"]
    blobs = {n: (b"\x00asm\x01\x00\x00\x00" + (n + "-bytes").encode())
             if n == "ag-psd-photocraft_bg.wasm" else (n + "-bytes").encode()
             for n in names + cli}
    source = {"kind": "git", "commit": head, "tree": tree,
              "recipeId": fr.LITE_RECIPE_ID,
              "adaptedLockSha256": "3" * 64,
              "adaptedSourceSha256": "4" * 64}
    packager = {"version": fr.LITE_TOOL_VERSION,
                "kitSha256": fr.LITE_KIT_SHA256,
                "recipeSha256": fr.LITE_RECIPE_SHA256,
                "adaptedLockSha256": "3" * 64,
                "adaptedSourceSha256": "4" * 64,
                "recipeId": fr.LITE_RECIPE_ID}
    blobs["manifest.json"] = json.dumps({
        "product": "photocraft-lite", "schema": 1, "interface": 1, "version": version,
        "target": "wasm32-unknown-unknown", "source": source,
        "packager": packager,
        "limits": {"export": "flat PNG only", "gui": False, "import": "PSD bytes only",
                   "renderer": "CPU"},
        "cli": {"schema": 1, "version": version, "entry": "photocraft-lite.mjs",
                "requires": {"node": ">=22"},
                "commands": ["render", "text-bounds"]}}, sort_keys=True).encode()
    blobs["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in sorted(blobs.items())
    ).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, b in blobs.items():
            zi = zipfile.ZipInfo(root + "/" + n, date_time=(2026, 12, 18, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3 if n == "photocraft-lite" else 0
            zi.external_attr = (0o100755 if n == "photocraft-lite" else 0o100644) << 16
            zf.writestr(zi, b)
    return buf.getvalue()


def parity_report(web_id, lite_id, digests):
    """A complete, bound report shape owned by the real parity job."""
    report = {"passed": True, "version": V, "head": F, "tree": Y,
              "run-id": R, "run-attempt": B,
              "web-artifact-id": web_id, "lite-artifact-id": lite_id,
              "consumer-commit": fr.CONSUMER_COMMIT,
              "assertions": {k: True for k in fr.PARITY_REQUIRED_ASSERTIONS},
              "cases": [{"name": n, "png_equal": True, "rgba_equal": True,
                         "psd-sha256": "a" * 64, "lite-png-sha256": "b" * 64,
                         "web-png-sha256": "b" * 64, "rgba-sha256": "c" * 64,
                         "different-pixels": 0, "max-channel-delta": 0}
                        for n in fr.PARITY_CASE_NAMES]}
    report.update({k: v for k, v in zip(fr.pe.DIGEST_FIELDS, digests)})
    return report


class Base(unittest.TestCase):
    def setUp(self):
        self.source = fr.Source(
            ref=REF, tag=TAG, version=V, upstream_release_id=U, upstream_commit=T,
            fork_main_commit=M, source_sha=F, tree_sha=Y, run_id=R, workflow_sha=WSHA,
            published_at="2026-12-18T02:00:00Z", enabled_since="2026-12-18T00:00:00Z",
            excluded_history=("v0.24.6", "477390300", "v0.24.0-rc.1", "v0.24.0-rc.2"),
            verdicts=fr.REQUIRED_VERDICTS, inventory_id=INV_ID,
            inventory_outer_sha256="4" * 64, plan_sha256=None,
            sums_sha256="0" * 64, parity_sha256="0" * 64,
        )
        lite = fr.lite_artifact_name(V, F, R, B)
        self.lite_name = lite
        self.inv_name = fr.inventory_artifact_name(R)
        self.par_name = fr.parity_artifact_name(R)
        self.groups = fr.expected_groups(V)
        self.platform_ids = {n: str(20000000000 + i) for i, n in enumerate(sorted(self.groups))}
        self.ids = {**self.platform_ids, lite: LITE_ID, self.inv_name: "16470000003",
                    self.par_name: "16470000004", "contributor-snapshot-" + R + "-1": "16470000005"}
        self.digests = {}
        self.archives = []
        self.assets = {}
        self._build_archives()
        self._build_snapshot()

    # --- fixture construction ------------------------------------------------
    def _add_archive(self, name, members, *, data=None, digest=None, aid=None, wr=None):
        blob = data if data is not None else zip_bytes(members)
        d = digest or hashlib.sha256(blob).hexdigest()
        self.digests[name] = d
        self.archives.append(fr.Archive(
            artifact_id=str(aid or self.ids[name]), name=name,
            size_in_bytes=len(blob), digest=d, expires_at="2999-01-01T00:00:00Z",
            expired=False,
            workflow_run=wr or {"id": R, "head_sha": F, "head_branch": TAG,
                               "repository_id": fr.REPOSITORY_ID,
                               "head_repository_id": fr.REPOSITORY_ID},
            data=blob))
        for n, b in (members or {}).items():
            self.assets[n] = b

    def _build_archives(self):
        web_zip, self.web_wasm_sha, web_zip_sha = inner_web_zip()
        for name, members in sorted(self.groups.items()):
            self._add_archive(name, {m: (web_zip if m == f"photocraft-web-{V}.zip"
                                        else (name + "/" + m).encode())
                                    for m in members})
        zip_blob = inner_lite()
        real_zip_sha = hashlib.sha256(zip_blob).hexdigest()
        self.zip_sha = real_zip_sha
        sidecar = f"{real_zip_sha}  photocraft-lite-{V}.zip\n".encode()
        self.inner = fr._zip_members(zip_blob, root=f"photocraft-lite-{V}",
                                     subdirs=("licenses",))
        self.verification = {
            "schema": 1, "version": V, "head": F, "tree": Y,
            "source": {"kind": "git", "commit": F, "tree": Y,
                       "recipeId": fr.LITE_RECIPE_ID,
                       "adaptedLockSha256": "3" * 64,
                       "adaptedSourceSha256": "4" * 64},
            "packager": {"version": fr.LITE_TOOL_VERSION,
                          "kitSha256": fr.LITE_KIT_SHA256,
                          "recipeSha256": fr.LITE_RECIPE_SHA256,
                          "adaptedLockSha256": "3" * 64,
                          "adaptedSourceSha256": "4" * 64,
                          "recipeId": fr.LITE_RECIPE_ID},
            "zip": {"sha256": real_zip_sha, "bytes": len(zip_blob)},
            "abi": {"interfaceVersion": 1, "engineVersion": 1,
                    "hasLiteMarker": True},
            "finalWasm": {"sha256": hashlib.sha256(
                self.inner["ag-psd-photocraft_bg.wasm"]).hexdigest(),
                "bytes": len(self.inner["ag-psd-photocraft_bg.wasm"])},
            "verification": {
                "summary": {"total": len(fr.LITE_WASM_CHECK_NAMES),
                            "passed": len(fr.LITE_WASM_CHECK_NAMES), "failed": 0},
                "checks": [{"pass": True, "name": n} for n in
                           sorted(fr.LITE_WASM_CHECK_NAMES)],
                "errors": [],
            },
            "cliAcceptance": cli_acceptance(V, self.inner),
        }
        self.provenance = {
            "caller_github_repository": fr.REPOSITORY,
            "caller_github_repository_id": fr.REPOSITORY_ID,
            "caller_github_event_name": fr.EVENT, "caller_github_ref": REF,
            "caller_github_sha": F, "caller_github_run_id": R,
            "caller_github_run_attempt": B,
            "source-ref": REF, "source-sha": F, "merge-sha": "",
            "event-name": fr.EVENT, "run-id": R, "run-attempt": B,
            "artifact-name": self.lite_name,
            "zip-name": f"photocraft-lite-{V}.zip", "zip-sha256": real_zip_sha,
            "version": V, "source-tree": Y,
        }
        self.lite_outputs = {
            "verified": "true", "artifact-id": LITE_ID, "artifact-name": self.lite_name,
            "artifact-digest": "0" * 64, "zip-name": f"photocraft-lite-{V}.zip",
            "zip-sha256": real_zip_sha, "version": V, "source-sha": F, "merge-sha": "",
            "run-id": R, "run-attempt": B,
            "artifact-url": f"https://github.com/{fr.REPOSITORY}/actions/runs/{R}/artifacts/{LITE_ID}",
        }
        self._add_archive(self.lite_name, {
            f"photocraft-lite-{V}.zip": zip_blob,
            f"photocraft-lite-{V}.zip.sha256": sidecar,
            "verification.json": json.dumps(self.verification).encode(),
            "ci-provenance.json": json.dumps(self.provenance).encode(),
        })
        # Bind the Lite outputs' digest to the real fixture bytes, then build
        # the report from the six INDEPENDENTLY recomputed real digests.
        a = next(x for x in self.archives if x.name == self.lite_name)
        self.lite_outputs["artifact-digest"] = a.digest
        self.lite_wasm_sha = hashlib.sha256(
            self.inner["ag-psd-photocraft_bg.wasm"]).hexdigest()
        digests = (self.digests["release-web"], a.digest, web_zip_sha,
                   real_zip_sha, self.web_wasm_sha, self.lite_wasm_sha)
        self.parity = parity_report(self.platform_ids["release-web"], LITE_ID,
                                    digests)
        self._add_archive(self.par_name, {"parity.json": json.dumps(self.parity).encode()})
        self._add_archive(self.inv_name, {"plan.json": b"placeholder", "SHA256SUMS.txt": b"sums"})
        # Only the 28 published files form the global sums input. Other archive
        # members (verification.json, ci-provenance.json, parity.json, ...) are
        # inner evidence, never release assets.
        matrix = {m: self.assets[m] for members in self.groups.values() for m in members}
        matrix[f"photocraft-lite-{V}.zip"] = zip_blob
        matrix[f"photocraft-lite-{V}.zip.sha256"] = sidecar
        self.assertEqual(len(matrix), 28)
        sums = fr.sums_bytes(matrix)
        inv_archive = next(x for x in self.archives if x.name == self.inv_name)
        self.trusted = fr.Source(**{**self.source.__dict__,
                                    "inventory_id": inv_archive.artifact_id,
                                    "inventory_outer_sha256": inv_archive.digest,
                                    "sums_sha256": hashlib.sha256(sums).hexdigest(),
                                    "parity_sha256": hashlib.sha256(
                                        json.dumps(self.parity).encode()).hexdigest()})

    def _artifacts_meta(self):
        return [{"name": a.name, "id": a.artifact_id, "size_in_bytes": a.size_in_bytes,
                 "digest": "sha256:" + a.digest, "expired": a.expired,
                 "expires_at": a.expires_at, "workflow_run": a.workflow_run}
                for a in self.archives]

    def _build_snapshot(self):
        self.jobs = [{"id": str(100 + i), "run_attempt": B, "run_id": R, "head_sha": F,
                      "name": n, "conclusion": "success", "status": "completed",
                      "check_run_id": str(70000000000 + i)}
                     for i, n in enumerate(sorted(fr.EXPECTED_PRODUCTION_JOBS))]
        self.jobs += [{"id": str(900 + i), "run_attempt": B, "run_id": R, "head_sha": F,
                       "name": n, "conclusion": "skipped", "status": "completed",
                       "check_run_id": str(80000000000 + i)}
                      for i, n in enumerate(sorted(fr.EXPECTED_SKIPPED_JOBS))]
        self.snapshot = {
            "upstream": {"id": U, "draft": False, "tag_name": TAG, "prerelease": False,
                         "published_at": self.source.published_at, "tag_commit": T,
                         "repository": "storytold/photocraft"},
            "run": {"id": R, "workflow_id": fr.WORKFLOW_ID, "path": fr.WORKFLOW_PATH,
                    "event": fr.EVENT, "head_branch": TAG, "head_sha": F,
                    "repository_id": fr.REPOSITORY_ID, "head_repository_id": fr.REPOSITORY_ID,
                    "run_attempt": B, "triggering_actor": fr.ACTOR, "actor": fr.ACTOR,
                    "actor_id": fr.ACTOR_ID, "actor_type": fr.ACTOR_TYPE,
                    "status": "completed", "conclusion": "success",
                    "workflow_contents": WORKFLOW, "referenced_workflows": workflow_refs(),
                    "upstream_release_id": U, "tree_sha": Y, "workflow_sha": WSHA,
                    "ref_type": "tag", "prerelease": False,
                    "trailers": {"Upstream-Release-ID": U, "Upstream-Tag": TAG,
                                 "Upstream-Commit": T, "Fork-Main-Commit": M}},
            "jobs": self.jobs,
            "artifacts": self._artifacts_meta() + [
                {"name": "contributor-snapshot-" + R + "-1", "id": self.ids["contributor-snapshot-" + R + "-1"],
                 "size_in_bytes": 10, "digest": "sha256:" + "5" * 64, "expired": False,
                 "expires_at": "2999-01-01T00:00:00Z",
                 "workflow_run": {"id": R, "head_sha": F, "head_branch": TAG,
                                  "repository_id": fr.REPOSITORY_ID,
                                  "head_repository_id": fr.REPOSITORY_ID}}],
            "lite_outputs": self.lite_outputs,
        }

    # --- helpers -------------------------------------------------------------
    def inventory(self, s=None, snap=None, archives=None, parity_report=None):
        s = s or self.trusted
        with tempfile.TemporaryDirectory(prefix="photocraft-parity-") as td:
            return fr.build_inventory(s, snap or self.snapshot, archives or self.archives,
                                      parity_report or self.parity_copy(), workdir=Path(td))

    def parity_copy(self):
        return {**self.parity, "_raw_bytes": json.dumps(self.parity).encode()}

    def receipt(self, s=None, inv=None):
        rc = SourceFileLoader("receipt", str(Path(__file__).with_name("receipt.py"))).load_module()
        return rc.receipt_from_inventory(s or self.s, inv or self.inv)

    def full_assets(self):
        inv = self.inventory()
        # The externally reviewed plan SHA names the immutable plan.json bytes.
        s = fr.Source(**{**self.trusted.__dict__,
                         "plan_sha256": hashlib.sha256(inv["plan_bytes"]).hexdigest()})
        inv2 = fr.build_inventory(s, self.snapshot, self.archives, self.parity_copy(),
                                  workdir=Path(tempfile.mkdtemp()))
        return s, inv2["assets"], inv2

    def asset_meta(self, name, data, *, aid=None, digest=None, state="uploaded", size=None):
        if aid is None:
            self._aid = getattr(self, "_aid", 40000000000) + 1
            aid = self._aid
        return {"id": str(aid), "name": name,
                "state": state, "size": len(data) if size is None else size,
                "digest": digest if digest is not None else "sha256:" + hashlib.sha256(data).hexdigest()}

    def draft(self, s, expected, view):
        return fr.draft_plan(s, self.snapshot, expected, view,
                             receipt=self.receipt(s))

class TestMatrix(Base):
    def test_fixed_matrix_is_12_groups_26_files_29_assets(self):
        self.assertEqual(len(fr.expected_groups(V)), 12)
        self.assertEqual(sum(len(v) for v in fr.expected_groups(V).values()), 26)
        self.assertEqual(len(fr.expected_asset_names(V)), 29)
        self.assertEqual(len(set(fr.expected_asset_names(V))), 29)
        self.assertIn("SHA256SUMS.txt", fr.expected_asset_names(V))
        # Cross-check against the real 12-group, 26-member historical evidence.
        historical = {
            "release-windows-x64": ("photocraft-0.24.6-windows-x64.msi",
                                    "photocraft-0.24.6-windows-x64-portable.zip",
                                    "photocraft-0.24.6-windows-x64-symbols.zip"),
            "release-web": ("photocraft-web-0.24.6.zip",),
        }
        g = fr.expected_groups("0.24.6")
        for name, members in historical.items():
            self.assertEqual(set(g[name]), set(members))
        self.assertEqual(len(g), 12)  # exact 12-group non-Mac matrix, no macOS group

    def test_global_sums_is_28_sorted_lines_and_excludes_itself(self):
        inv = self.inventory()
        lines = inv["sums"].decode().splitlines()
        self.assertEqual(len(lines), 28)
        names = [l.split("  ", 1)[1] for l in lines]
        self.assertEqual(names, sorted(names))
        self.assertNotIn("SHA256SUMS.txt", names)
        for l in lines:
            h, n = l.split("  ", 1)
            self.assertRegex(h, r"^[0-9a-f]{64}$")
            self.assertEqual(h, hashlib.sha256(inv["assets"][n]).hexdigest())

    def test_full_offline_inventory_builds_29_verified_assets(self):
        s, assets, inv = self.full_assets()
        self.assertEqual(tuple(sorted(assets)), fr.expected_asset_names(V))
        self.assertEqual(len(inv["asset_order"]), 29)
        self.assertEqual(inv["asset_order"][-1], "SHA256SUMS.txt")
        self.assertEqual(inv["plan"]["parity"]["cases"], 7)
        self.assertEqual(len(inv["plan"]["assets"]), 29)
        self.assertEqual(hashlib.sha256(inv["plan_bytes"]).hexdigest(), s.plan_sha256)


class TestSourceBinding(Base):
    def change(self, section, key, value):
        snap = json.loads(json.dumps(self.snapshot))
        snap[section][key] = value
        return snap

    def test_tag_run_requires_the_reviewed_declaration_and_actual_calls(self):
        fr.validate_source(self.source, self.snapshot)
        for key, value in (("workflow_contents", None), ("referenced_workflows", None),
                           ("referenced_workflows", workflow_refs("refs/heads/main")),
                           ("referenced_workflows", workflow_refs()[:-1])):
            with self.subTest(key=key), self.assertRaises(fr.Refuse):
                fr.validate_source(self.source, self.change("run", key, value))

    def test_wrong_repository_event_or_tag_is_refused(self):
        bad = [("event", "pull_request"), ("ref_type", "branch"), ("ref", "refs/heads/main"),
               ("repository", "evil/photocraft"), ("actor", "someone-else")]
        for k, v in bad:
            with self.subTest(k=k):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(fr.Source(**{**self.source.__dict__, k: v}), self.snapshot)

    def test_upstream_draft_nightly_wrong_id_or_old_time_refused(self):
        for v in ("v0.24.7-nightly.1", "v0.24.6", "v0.24.8"):
            with self.subTest(tag=v):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(fr.Source(**{**self.source.__dict__, "tag": v}), self.snapshot)
        for key, val in (("draft", True), ("tag_name", "v0.24.6"), ("id", "477390300"),
                         ("published_at", ""), ("tag_commit", "f" * 40),
                         ("repository", "evil/upstream")):
            with self.subTest(key=key):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(self.source, self.change("upstream", key, val))
        with self.assertRaises(fr.Refuse):
            fr.validate_source(fr.Source(**{**self.source.__dict__,
                                            "excluded_history": (TAG,)}), self.snapshot)
        with self.assertRaises(fr.Refuse):
            fr.validate_source(fr.Source(**{**self.source.__dict__,
                                            "enabled_since": "2026-12-19T00:00:00Z"}), self.snapshot)

    def test_trailers_must_match_exactly_once(self):
        for trailers in ({}, {"Upstream-Release-ID": U}, {"Upstream-Release-ID": U + "\n",
                         "Upstream-Tag": TAG, "Upstream-Commit": T, "Fork-Main-Commit": M},
                         {"upstream-release-id": U, "Upstream-Tag": TAG,
                          "Upstream-Commit": T, "Fork-Main-Commit": M}):
            with self.subTest(trailers=list(trailers)):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(self.source, self.change("run", "trailers", trailers))

    def test_run_readback_must_match_R_F_U_and_workflow(self):
        for key, val in (("id", "48695652290"), ("head_sha", "f" * 40),
                         ("head_branch", "main"), ("event", "schedule"),
                         ("workflow_id", "1"), ("path", ".github/workflows/release.yml"),
                         ("triggering_actor", "bot"), ("status", "in_progress"),
                         ("tree_sha", "f" * 40), ("workflow_sha", "f" * 40),
                         ("upstream_release_id", "1")):
            with self.subTest(key=key):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(self.source, self.change("run", key, val))

    def test_lite_outputs_verified_false_merge_sha_or_wrong_id_refused(self):
        for key, val in (("verified", "false"), ("verified", ""), ("merge-sha", "f" * 40),
                         ("source-sha", "f" * 40), ("version", "0.24.6"),
                         ("run-id", "48695652290"), ("run-attempt", "2"),
                         ("artifact-id", "1"),
                         ("artifact-url", "https://example.com/x")):
            snap = json.loads(json.dumps(self.snapshot))
            snap["lite_outputs"][key] = val
            with self.subTest(key=key):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(self.source, snap)
        # Swapped inner/outer digests are rejected by real metadata binding.
        snap = json.loads(json.dumps(self.snapshot))
        snap["lite_outputs"]["artifact-digest"] = snap["lite_outputs"]["zip-sha256"]
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)

    def test_provenance_mismatch_refused(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["provenance"] = dict(self.provenance)
        snap["provenance"]["run-id"] = "48695652290"
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)

    def test_artifact_metadata_errors_refused(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["artifacts"].append(dict(snap["artifacts"][0]))
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)  # duplicate fixed name
        for key, val in (("expired", True), ("size_in_bytes", 0), ("digest", "md5:abc")):
            snap = json.loads(json.dumps(self.snapshot))
            snap["artifacts"][0][key] = val
            with self.subTest(key=key):
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(self.source, snap)
        snap = json.loads(json.dumps(self.snapshot))
        snap["artifacts"][0]["workflow_run"]["head_sha"] = "f" * 40
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)
        snap = json.loads(json.dumps(self.snapshot))
        snap["artifacts"][0]["name"] = "release-lite"
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)

    def test_job_skips_verdicts_and_B2_production_rerun_refused(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["jobs"][0]["conclusion"] = "failure"
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)
        snap = json.loads(json.dumps(self.snapshot))
        snap["jobs"].append({"id": "901", "run_attempt": "2", "run_id": R,
                             "head_sha": F, "name": "platforms / Linux x86_64",
                             "conclusion": "success"})
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)
        for v in (("validate:success", "parity:success"),):
            s = fr.Source(**{**self.source.__dict__, "verdicts": v})
            with self.assertRaises(fr.Refuse):
                fr.validate_source(s, self.snapshot)

    def test_J2_draft_only_retry_is_accepted(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["jobs"].append({"id": "901", "run_attempt": "2", "run_id": R,
                             "head_sha": F, "name": "draft", "conclusion": "success",
                             "status": "completed", "check_run_id": "90000000001"})
        snap["write_attempt"] = 2   # J is the reviewed real run_attempt
        self.assertEqual(fr.validate_source(self.source, snap)["write_attempt"], 2)
        snap["jobs"][-1]["head_sha"] = "f" * 40
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.source, snap)


class TestArchiveGroups(Base):
    def replacing(self, target, **kwargs):
        out = []
        for a in self.archives:
            out.append(fr.Archive(**{**a.__dict__, **kwargs}) if a.name == target else a)
        return out

    def test_missing_extra_duplicate_or_cross_run_archive_refused(self):
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=[a for a in self.archives if a.name != "release-web"])
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.archives + [self.archives[0]])
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.replacing("release-web", name="release-web-extra"))
        wrong_wr = {**self.archives[0].workflow_run, "head_sha": "f" * 40}
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.replacing("release-web", workflow_run=wrong_wr))
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.replacing("release-web", artifact_id="1"))

    def test_zero_byte_wrong_outer_sha_or_bad_zip_refused(self):
        for kw in ({"digest": "0" * 64}, {"size_in_bytes": 0},
                   {"expired": True}, {"data": b"not a zip"}, {"data": b""}):
            with self.subTest(kw=list(kw)):
                with self.assertRaises(fr.Refuse):
                    self.inventory(archives=self.replacing("release-web", **kw))

    def test_member_set_mismatch_is_refused_even_with_26_total(self):
        # Move one file between two groups: the total count stays 26.
        g1, g2 = "release-arch-x86_64", "release-arch-aarch64"
        m1 = set(self.groups[g1]); m2 = set(self.groups[g2])
        a1 = next(a for a in self.archives if a.name == g1)
        a2 = next(a for a in self.archives if a.name == g2)
        swapped = {m: a2.data for m in [None]}
        blob1 = zip_bytes({m: b"x" for m in (m1 - set(m1)) | m2})
        blob2 = zip_bytes({m: b"x" for m in m1})
        out = []
        for a in self.archives:
            if a.name == g1:
                out.append(fr.Archive(**{**a.__dict__, "data": blob1,
                                         "size_in_bytes": len(blob1),
                                         "digest": hashlib.sha256(blob1).hexdigest()}))
            elif a.name == g2:
                out.append(fr.Archive(**{**a.__dict__, "data": blob2,
                                         "size_in_bytes": len(blob2),
                                         "digest": hashlib.sha256(blob2).hexdigest()}))
            else:
                out.append(a)
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=out)

    def test_unsafe_zip_member_paths_types_and_crc_refused(self):
        good = self.groups["release-web"][0]
        bad_members = [
            {"../" + good: b"x"}, {"/" + good: b"x"}, {"dir/" + good: b"x"},
            {good: b""}, {good: b"x", good.upper(): b"y"},
        ]
        for members in bad_members:
            blob = zip_bytes(members)
            with self.subTest(members=list(members)):
                with self.assertRaises(fr.Refuse):
                    self.inventory(archives=self.replacing(
                        "release-web", data=blob, size_in_bytes=len(blob),
                        digest=hashlib.sha256(blob).hexdigest()))
        # A symlink entry: its external_attr mode is 0o120000.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zi = zipfile.ZipInfo(good)
            zi.external_attr = 0o120777 << 16
            zf.writestr(zi, b"x")
        blob = buf.getvalue()
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.replacing(
                "release-web", data=blob, size_in_bytes=len(blob),
                digest=hashlib.sha256(blob).hexdigest()))
        # CRC damage: flip a byte inside the stored member payload.
        blob = zip_bytes({good: b"payload"}, stored=True)
        idx = blob.find(b"payload")
        damaged = bytearray(blob); damaged[idx] ^= 1
        blob = bytes(damaged)
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.replacing(
                "release-web", data=blob, size_in_bytes=len(blob),
                digest=hashlib.sha256(blob).hexdigest()))

    def test_lite_sidecar_verification_and_provenance_negatives(self):
        zip_name = f"photocraft-lite-{V}.zip"
        sidecar_name = zip_name + ".sha256"
        base = {x.name: x for x in self.archives}[self.lite_name]
        inner = fr._zip_members(base.data)
        def with_lite(**changes):
            members = {**inner, **changes}
            blob = zip_bytes(members)
            return self.inventory(archives=self.replacing(
                self.lite_name, data=blob, size_in_bytes=len(blob),
                digest=hashlib.sha256(blob).hexdigest()))
        with self.assertRaises(fr.Refuse):
            with_lite(**{sidecar_name: f"{self.zip_sha}  {zip_name}\r\n".encode()})
        with self.assertRaises(fr.Refuse):
            with_lite(**{sidecar_name: f"{self.zip_sha}  {zip_name}".encode()})
        with self.assertRaises(fr.Refuse):
            with_lite(**{sidecar_name: f"{'0' * 64}  {zip_name}\n".encode()})
        with self.assertRaises(fr.Refuse):
            with_lite(**{"verification.json": b'{"schema":1,"schema":1}'})
        for key, val in (("schema", 2), ("head", "f" * 40), ("tree", "f" * 40),
                         ("version", "0.24.6")):
            v = dict(self.verification); v[key] = val
            with self.subTest(verification=key):
                with self.assertRaises(fr.Refuse):
                    with_lite(**{"verification.json": json.dumps(v).encode()})
        def with_inner_report(**changes):
            v = dict(self.verification)
            v["verification"] = {**v["verification"], **changes}
            return with_lite(**{"verification.json": json.dumps(v).encode()})
        with self.assertRaises(fr.Refuse):
            with_inner_report(summary={"total": len(fr.LITE_WASM_CHECK_NAMES),
                                  "passed": len(fr.LITE_WASM_CHECK_NAMES) - 1,
                                  "failed": 1})
        with self.assertRaises(fr.Refuse):
            with_inner_report(checks=[{"pass": 1}])
        with self.assertRaises(fr.Refuse):
            with_inner_report(errors=["boom"])
        v = dict(self.verification); v["verification"] = {}
        with self.assertRaises(fr.Refuse):
            with_lite(**{"verification.json": json.dumps(v).encode()})
        v = dict(self.verification); v["abi"] = {"interfaceVersion": 2, "engineVersion": 1}
        with self.assertRaises(fr.Refuse):
            with_lite(**{"verification.json": json.dumps(v).encode()})
        for key in ("source", "packager", "finalWasm"):
            v = dict(self.verification); v[key] = {}
            with self.subTest(real_verification_key=key):
                with self.assertRaises(fr.Refuse):
                    with_lite(**{"verification.json": json.dumps(v).encode()})
        v = dict(self.verification); v["finalWasm"] = {"sha256": "0" * 64,
                                                       "bytes": len(self.inner["ag-psd-photocraft_bg.wasm"])}
        with self.assertRaises(fr.Refuse):
            with_lite(**{"verification.json": json.dumps(v).encode()})
        p = dict(self.provenance); p["source-sha"] = "f" * 40
        with self.assertRaises(fr.Refuse):
            with_lite(**{"ci-provenance.json": json.dumps(p).encode()})
        # Extra or missing inner files in the Lite artifact.
        with self.assertRaises(fr.Refuse):
            with_lite(**{"extra.txt": b"x"})
        members = dict(inner); members.pop("verification.json")
        blob = zip_bytes(members)
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=self.replacing(
                self.lite_name, data=blob, size_in_bytes=len(blob),
                digest=hashlib.sha256(blob).hexdigest()))
        # Inner SHA256SUMS that does not cover the real inner bytes.
        iz = fr._zip_members(inner[zip_name], root=f"photocraft-lite-{V}", subdirs=("licenses",))
        iz2 = dict(iz); iz2["SHA256SUMS"] = iz["SHA256SUMS"] + b"0" * 64 + b"  bogus\n"
        bad_inner = zip_bytes(iz2)
        with self.assertRaises(fr.Refuse):
            with_lite(**{zip_name: bad_inner})

    def test_parity_report_is_bound_and_never_fabricated(self):
        pa = {x.name: x for x in self.archives}[self.par_name]
        def with_parity(report, *, raw=None):
            blob = zip_bytes({"parity.json": raw or json.dumps(report).encode()})
            return self.inventory(archives=self.replacing(
                self.par_name, data=blob, size_in_bytes=len(blob),
                digest=hashlib.sha256(blob).hexdigest(), ))
        for key, val in (("passed", "true"), ("head", "f" * 40), ("version", "0.24.6"),
                         ("run-id", "48695652290"), ("tree", "f" * 40)):
            p = dict(self.parity); p[key] = val
            with self.subTest(parity=key):
                with self.assertRaises(fr.Refuse):
                    with_parity(p)
        p = dict(self.parity); p["cases"] = [{"png_equal": True, "rgba_equal": False}]
        with self.assertRaises(fr.Refuse):
            with_parity(p)
        p = dict(self.parity); p["cases"] = []
        with self.assertRaises(fr.Refuse):
            with_parity(p)
        with self.assertRaises(fr.Refuse):
            with_parity(self.parity, raw=b'{"passed":true,"passed":true}')
        with self.assertRaises(fr.Refuse):
            self.inventory(parity_report={"passed": False})


class TestDraftPlan(Base):
    def setUp(self):
        super().setUp()
        self.s, self.expected, self.inv = self.full_assets()
        self.flag = fr.marker(self.s)
        self.did = "70000000001"
        self.releases = [{"id": self.did, "tag_name": TAG, "draft": True,
                          "prerelease": False, "target_commitish": F,
                          "author": fr.DRAFT_AUTHOR, "body": "notes\n" + self.flag,
                          "repository": fr.REPOSITORY}]
        self.view = fr.ReadView(releases=self.releases, assets=[],
                               release_by_id=self.releases[0],
                               trusted_record={"draft-id": self.did, "R": R, "B": B,
                                               "inventory-id": self.inv.get("inventory-id", self.s.inventory_id),
                                               "inventory-outer-sha256": self.s.inventory_outer_sha256,
                                               "plan-sha256": self.s.plan_sha256,
                                               "sums-sha256": self.s.sums_sha256})
        self.empty_view = fr.ReadView(releases=[], assets=[], trusted_record={})

    def complete_view(self, *, exclude=(), conflicts=()):
        assets = [self.asset_meta(n, b) for n, b in self.expected.items() if n not in exclude]
        return fr.ReadView(releases=self.releases, assets=list(assets) + list(conflicts),
                           release_by_id=self.releases[0], trusted_record=self.view.trusted_record)

    def test_empty_remote_creates_one_draft_and_29_uploads_then_zero_writes(self):
        p = self.draft(self.s, self.expected, self.empty_view)
        self.assertEqual(p["outcome"], "create")
        self.assertEqual(len(p["writes"]), 30)  # 1 create + 28 assets + sums
        self.assertEqual(p["writes"][0]["kind"], "create-draft")
        self.assertEqual(p["writes"][-1]["name"], "SHA256SUMS.txt")
        self.assertEqual(p["publish"], 0)
        self.assertEqual([w["name"] for w in p["writes"][1:]], self.inv["asset_order"])
        self.assertIsNone(p["persist"])  # the real ID is persisted only by the adapter
        # Same state replayed read-only: zero write intentions.
        full = self.complete_view()
        q = self.draft(self.s, self.expected, full)
        self.assertEqual(q["outcome"], "complete")
        self.assertEqual(q["writes"], [])
        self.assertEqual(q["publish"], 0)
        self.assertEqual(q["draft-id"], self.did)

    def test_partial_draft_only_uploads_missing_k_assets_in_fixed_order(self):
        missing = [f"photocraft-{V}-windows-x64.msi", f"photocraft-lite-{V}.zip.sha256",
                   "SHA256SUMS.txt"]
        p = self.draft(self.s, self.expected, self.complete_view(exclude=missing))
        self.assertEqual(p["outcome"], "partial")
        self.assertEqual([w["name"] for w in p["writes"]],
                         [n for n in self.inv["asset_order"] if n in missing])
        # Complete sums but one missing asset: only that asset is uploaded.
        q = self.draft(self.s, self.expected,
                       self.complete_view(exclude=[f"photocraft-{V}-windows-x64.msi"]))
        self.assertEqual([w["name"] for w in q["writes"]], [f"photocraft-{V}-windows-x64.msi"])
        self.assertEqual(q["writes"][0]["sha256"],
                         hashlib.sha256(self.expected[f"photocraft-{V}-windows-x64.msi"]).hexdigest())

    def test_conflict_anywhere_blocks_every_write_and_keeps_unknown_assets(self):
        unknown = self.asset_meta("unknown.txt", b"x", aid="999")
        dup = self.asset_meta(f"photocraft-{V}-windows-x64.msi", b"other", aid="998",
                              digest="sha256:" + "0" * 64)
        case_collision = self.asset_meta("SHA256SUMS.TXT", b"x", aid="997")
        starter = self.asset_meta(f"photocraft-{V}-windows-x64.msi",
                                  self.expected[f"photocraft-{V}-windows-x64.msi"],
                                  state="starter", aid="996")
        for name, conflicts in (("unknown", (unknown,)), ("duplicate", (dup,)),
                                ("case", (case_collision,)), ("starter", (starter,))):
            with self.subTest(name=name):
                p = self.draft(self.s, self.expected,
                               self.complete_view(exclude=[f"photocraft-{V}-windows-x64.msi"],
                                                  conflicts=conflicts))
                self.assertEqual(p["outcome"], "conflict")
                self.assertEqual(p["writes"], [])
                self.assertEqual(p["publish"], 0)
        # A conflict only at the LAST asset still stops all writes.
        p = self.draft(self.s, self.expected,
                       self.complete_view(exclude=[f"photocraft-{V}-windows-x64.msi"],
                                          conflicts=(unknown,)))
        self.assertEqual(p["writes"], [])

    def test_published_complete_is_read_only_and_damaged_published_is_alarm(self):
        pub = fr.ReadView(releases=[{**self.releases[0], "draft": False}],
                          assets=[self.asset_meta(n, b) for n, b in self.expected.items()],
                          trusted_record=self.view.trusted_record)
        p = self.draft(self.s, self.expected, pub)
        self.assertEqual(p["outcome"], "published-complete")
        self.assertEqual(p["writes"], [])
        broken = fr.ReadView(**{**pub.__dict__, "assets": pub.assets[:-1]})
        q = self.draft(self.s, self.expected, broken)
        self.assertEqual(q["outcome"], "conflict")
        self.assertEqual(q["writes"], [])

    def test_unknown_published_draft_history_or_manual_draft_never_modified(self):
        for changes in ({"author": "someone-else"}, {"body": "manual draft"},
                        {"body": "notes\n" + self.flag + "\n" + self.flag},
                        {"prerelease": True}, {"target_commitish": "f" * 40},
                        {"tag_name": "v0.24.6"}):
            rel = {**self.releases[0], **changes}
            v = fr.ReadView(releases=[rel], assets=[], release_by_id=rel,
                            trusted_record=self.view.trusted_record)
            with self.subTest(changes=list(changes)):
                p = self.draft(self.s, self.expected, v)
                self.assertIn(p["outcome"], ("conflict", "published-complete"))
                self.assertEqual(p["writes"], [])
        # Two drafts with the same tag, or a same tag from another fork.
        dup = fr.ReadView(releases=self.releases + [dict(self.releases[0], id="70000000002")],
                          assets=[], trusted_record=self.view.trusted_record)
        self.assertEqual(self.draft(self.s, self.expected, dup)["outcome"], "conflict")
        other = fr.ReadView(releases=[dict(self.releases[0], repository="evil/photocraft")],
                            assets=[], trusted_record=self.view.trusted_record)
        self.assertEqual(self.draft(self.s, self.expected, other)["outcome"], "conflict")

    def test_B2_recovery_discovers_confirmed_id_then_persists_it(self):
        # Create succeeded but the ID was lost before any persistent record.
        rec = {"create-attempted": True, "R": R, "B": B, "inventory-id": self.inv.get("inventory-id", self.s.inventory_id),
                                               "inventory-outer-sha256": self.s.inventory_outer_sha256,
               "plan-sha256": self.s.plan_sha256, "sums-sha256": self.s.sums_sha256}
        v = fr.ReadView(releases=self.releases, assets=[], release_by_id=self.releases[0],
                        trusted_record=rec)
        p = self.draft(self.s, self.expected, v)
        self.assertEqual(p["outcome"], "partial")
        self.assertEqual(p["draft-id"], self.did)
        self.assertEqual(p["persist"]["draft-id"], self.did)
        self.assertEqual(len(p["writes"]), 29)  # only missing assets, never recreate
        # With a trusted record for a DIFFERENT frozen plan, discovery stops.
        v2 = fr.ReadView(**{**v.__dict__, "trusted_record": {**rec, "plan-sha256": "0" * 64}})
        self.assertEqual(self.draft(self.s, self.expected, v2)["outcome"], "conflict")
        # Marker-only discovery without a trusted create attempt: stop for review.
        v3 = fr.ReadView(releases=self.releases, assets=[], release_by_id=self.releases[0],
                         trusted_record={})
        self.assertEqual(self.draft(self.s, self.expected, v3)["outcome"], "conflict")
        # Known ID differs from the read-back, or no GET-by-ID read-back.
        v4 = fr.ReadView(**{**self.view.__dict__,
                            "trusted_record": {"draft-id": "70000000009"}})
        self.assertEqual(self.draft(self.s, self.expected, v4)["outcome"], "conflict")
        v5 = fr.ReadView(**{**self.view.__dict__, "release_by_id": None})
        self.assertEqual(self.draft(self.s, self.expected, v5)["outcome"], "conflict")
        # Never resolve by latest same-name archive or a reconstructed plan:
        # an unknown artifact ID is already refused by build_inventory.
        out = []
        for a in self.archives:
            out.append(fr.Archive(**{**a.__dict__, "artifact_id": "1"})
                       if a.name == "release-web" else a)
        with self.assertRaises(fr.Refuse):
            self.inventory(archives=out)

    def test_read_errors_permissions_concurrency_and_wrong_source_stop(self):
        for kw in ({"read_errors": ("page-2",)}, {"upstream_ok": False},
                   {"tags_ok": False}, {"authorization_ok": False},
                   {"concurrency_ok": False}):
            v = fr.ReadView(**{**self.empty_view.__dict__, **kw})
            with self.subTest(kw=list(kw)):
                p = self.draft(self.s, self.expected, v)
                self.assertEqual(p["outcome"], "conflict")
                self.assertEqual(p["writes"], [])
        # A known create attempt but no visible draft -> stop, never create twice.
        v = fr.ReadView(releases=[], assets=[],
                        trusted_record={"create-attempted": True})
        self.assertEqual(self.draft(self.s, self.expected, v)["outcome"], "conflict")
        v = fr.ReadView(releases=[], assets=[self.asset_meta("x", b"x")],
                        trusted_record={})
        self.assertEqual(self.draft(self.s, self.expected, v)["outcome"], "conflict")
        # Cannot shrink the matrix or swap V/F through the expected bytes.
        with self.assertRaises(fr.Refuse):
            self.draft(self.s, {k: v for k, v in self.expected.items()
                                if k != f"photocraft-{V}-windows-x64.msi"}, self.empty_view)
        swapped = dict(self.expected)
        swapped["SHA256SUMS.txt"] = b"forged"
        with self.assertRaises(fr.Refuse):
            self.draft(self.s, swapped, self.empty_view)
        with self.assertRaises(fr.Refuse):
            fr.validate_source(fr.Source(**{**self.s.__dict__, "source_sha": "f" * 40}),
                               self.snapshot)


class TestApplyDryRunAndFailures(Base):
    def setUp(self):
        super().setUp()
        self.s, self.expected, self.inv = self.full_assets()
        self.flag = fr.marker(self.s)
        self.empty = fr.ReadView(releases=[], assets=[], trusted_record={})

    def test_dry_run_has_zero_real_requests_and_zero_writes(self):
        t = fr.Transport()
        p = fr.apply_draft_plan(t, self.s, self.snapshot, self.expected, self.empty, dry_run=True, receipt=self.receipt())
        self.assertTrue(p["dry_run"])
        self.assertEqual(t.writes, [])
        self.assertEqual(t.reads, [])
        self.assertEqual(p["publish"], 0)
        self.assertEqual(len(p["writes"]), 30)  # intentions only
        # A fixture-based CLI rehearsal also does no writes and no network.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "snapshot.json").write_text(json.dumps(self.snapshot))
            (root / "source.json").write_text(json.dumps(self.s.__dict__))
            (root / "view.json").write_text(json.dumps(self.empty.__dict__))
            out = io.StringIO()
            import contextlib
            with contextlib.redirect_stdout(out):
                self.assertEqual(fr.main([str(root)]), 0)
            self.assertIn('"real-writes": 0', out.getvalue())
            self.assertIn('"network": false', out.getvalue())

    def test_write_failure_stops_and_does_not_retry_or_overwrite(self):
        t = fr.Transport(fail_on={"upload-3": "502 starter"})
        p = fr.apply_draft_plan(t, self.s, self.snapshot, self.expected, self.empty, dry_run=False, receipt=self.receipt())
        self.assertEqual(p["outcome"], "conflict")
        self.assertEqual(len(t.writes), 3)
        self.assertEqual(p["last-confirmed"], "upload-3")
        self.assertEqual(t.writes[-1][0], "upload-3")
        # No delete/clobber/publish/recreate intent at any point.
        self.assertFalse(any(w[0].startswith(("delete-asset", "clobber", "publish"))
                             for w in t.writes))
        self.assertEqual([w[0] for w in t.writes].count("create-draft-1"), 1)
        self.assertFalse(any("overwrite" in str(w[1]) for w in t.writes))
        # A repeat from the last confirmed state must re-run the full scan.
        full = fr.ReadView(releases=[], assets=[], trusted_record={"create-attempted": True})
        q = fr.apply_draft_plan(fr.Transport(), self.s, self.snapshot, self.expected, full, receipt=self.receipt(),
                                dry_run=False)
        self.assertEqual(q["outcome"], "conflict")
        self.assertEqual(q["executed"], [])

    def test_recheck_failure_or_changed_state_stops_before_the_next_write(self):
        t = fr.Transport(fail_on={"state": "403"})
        p = fr.apply_draft_plan(t, self.s, self.snapshot, self.expected, self.empty, dry_run=False, receipt=self.receipt())
        self.assertEqual(p["outcome"], "conflict")
        self.assertEqual(t.writes, [])
        # An injected external change between two uploads.
        t2 = fr.Transport()
        changed = fr.ReadView(releases=[], assets=[], read_errors=("tag moved",))
        t2.state = {("state", "upload"): changed}
        p2 = fr.apply_draft_plan(t2, self.s, self.snapshot, self.expected, self.empty, receipt=self.receipt(),
                                 dry_run=False)
        self.assertEqual(p2["outcome"], "conflict")
        self.assertEqual(len(t2.writes), 1)  # create only, no upload after recheck

    def test_partial_resume_uploads_only_missing_and_no_publish(self):
        did = "70000000001"
        rel = {"id": did, "tag_name": TAG, "draft": True, "prerelease": False,
               "target_commitish": F, "author": fr.DRAFT_AUTHOR, "body": "notes\n" + fr.marker(self.s)}
        missing = [f"photocraft-{V}-windows-x64.msi", "SHA256SUMS.txt"]
        present = [self.asset_meta(n, b) for n, b in self.expected.items() if n not in missing]
        view = fr.ReadView(releases=[rel], assets=present, release_by_id=rel,
                           trusted_record={"draft-id": did, "R": R, "B": B,
                                           "inventory-id": self.inv.get("inventory-id", self.s.inventory_id),
                                               "inventory-outer-sha256": self.s.inventory_outer_sha256,
                                           "plan-sha256": self.s.plan_sha256,
                                           "sums-sha256": self.s.sums_sha256})
        t = fr.Transport()
        p = fr.apply_draft_plan(t, self.s, self.snapshot, self.expected, view,
                                dry_run=False, receipt=self.receipt())
        # The pure in-memory Transport cannot prove a write read-back, so the
        # final full read-back stops instead of claiming a complete draft.
        self.assertEqual(p["outcome"], "conflict")
        self.assertEqual(len(t.writes), 2)
        self.assertEqual([w[1]["name"] for w in t.writes], missing)
        self.assertEqual(p["publish"], 0)


class TestRemainingNegatives(Base):
    def setUp(self):
        super().setUp()
        self.s, self.expected, self.inv = self.full_assets()
        self.flag = fr.marker(self.s)
        self.rel = {"id": "70000000001", "tag_name": TAG, "draft": True,
                    "prerelease": False, "target_commitish": F, "author": fr.DRAFT_AUTHOR,
                    "body": "notes\n" + self.flag}
        self.rec = {"draft-id": self.rel["id"], "R": R, "B": B,
                    "inventory-id": self.inv.get("inventory-id", self.s.inventory_id),
                                               "inventory-outer-sha256": self.s.inventory_outer_sha256, "plan-sha256": self.s.plan_sha256,
                    "sums-sha256": self.s.sums_sha256}

    def test_api_failures_never_look_like_absence(self):
        for err in ("page-2", "403", "404", "rate-limit", "timeout", "decode"):
            v = fr.ReadView(releases=[], assets=[], read_errors=(err,))
            with self.subTest(err=err):
                p = fr.draft_plan(self.s, self.snapshot, self.expected, v, receipt=self.receipt())
                self.assertEqual(p["outcome"], "conflict")
                self.assertEqual(p["writes"], [])

    def test_wrong_commit_cross_run_or_B2_production_refused_everywhere(self):
        snap = json.loads(json.dumps(self.snapshot))
        snap["run"]["head_sha"] = "f" * 40
        with self.assertRaises(fr.Refuse):
            fr.draft_plan(self.s, snap, self.expected, fr.ReadView(), receipt=self.receipt())
        snap = json.loads(json.dumps(self.snapshot))
        snap["run"]["id"] = "48695652290"
        with self.assertRaises(fr.Refuse):
            fr.draft_plan(self.s, snap, self.expected, fr.ReadView(), receipt=self.receipt())
        with self.assertRaises(fr.Refuse):
            fr.validate_source(fr.Source(**{**self.s.__dict__, "run_attempt": "2"}),
                               self.snapshot)
        snap = json.loads(json.dumps(self.snapshot))
        snap["jobs"].append({"id": "901", "run_attempt": "2", "run_id": R,
                             "head_sha": F, "name": "platforms / Linux x86_64",
                             "conclusion": "success"})
        with self.assertRaises(fr.Refuse):
            fr.draft_plan(self.s, snap, self.expected, fr.ReadView(), receipt=self.receipt())

    def test_forged_checksums_and_wrong_types_never_pass(self):
        # Wrong outer digest in real artifact metadata chain.
        snap = json.loads(json.dumps(self.snapshot))
        a = next(x for x in snap["artifacts"] if x["name"] == "release-web")
        a["digest"] = "sha256:" + "0" * 64
        self.assertNotEqual(a["digest"], "sha256:" + self.digests["release-web"])
        with self.assertRaises(fr.Refuse):
            fr.build_inventory(self.s, snap, self.archives, self.parity,
                               workdir=Path(tempfile.mkdtemp()))
        # A tampered existing asset digest is a conflict, never an overwrite.
        n = f"photocraft-{V}-windows-x64.msi"
        bad = self.asset_meta(n, self.expected[n], digest="sha256:" + "0" * 64)
        v = fr.ReadView(releases=[self.rel], assets=[bad], release_by_id=self.rel,
                        trusted_record=self.rec)
        p = fr.draft_plan(self.s, self.snapshot, self.expected, v, receipt=self.receipt())
        self.assertEqual(p["outcome"], "conflict")
        self.assertEqual(p["writes"], [])
        # Duplicate JSON keys in a provenance record.
        with self.assertRaises(fr.Refuse):
            fr._json(b'{"run-id":"1","run-id":"2"}'.decode())

    def test_concurrent_tag_move_manual_publish_and_expired_plan_wait_read_only(self):
        for kw in ({"tags_ok": False}, {"concurrency_ok": False},
                   {"upstream_ok": False}, {"authorization_ok": False}):
            v = fr.ReadView(releases=[self.rel], assets=[], release_by_id=self.rel,
                            trusted_record=self.rec, **kw)
            with self.subTest(kw=list(kw)):
                p = fr.draft_plan(self.s, self.snapshot, self.expected, v, receipt=self.receipt())
                self.assertEqual(p["outcome"], "conflict")
                self.assertEqual(p["writes"], [])
        # A known ID from another run in the external handoff record.
        v = fr.ReadView(releases=[self.rel], assets=[], release_by_id=self.rel,
                        trusted_record={**self.rec, "R": "48695652290"})
        self.assertEqual(fr.draft_plan(self.s, self.snapshot, self.expected, v, receipt=self.receipt())["outcome"],
                         "conflict")


class TestParityEvidenceContract(Base):
    """Real-shape offline evidence: six digests, strict cases, PNG mismatch."""

    def _report(self, **changes):
        p = json.loads(json.dumps(self.parity))
        p.update(changes)
        raw = json.dumps(p).encode()
        blob = zip_bytes({"parity.json": raw})
        pa = next(a for a in self.archives if a.name == self.par_name)
        archives = [fr.Archive(**{**a.__dict__, "data": blob,
                                  "digest": hashlib.sha256(blob).hexdigest(),
                                  "size_in_bytes": len(blob)})
                    if a is pa else a for a in self.archives]
        snap = json.loads(json.dumps(self.snapshot))
        for m in snap["artifacts"]:
            if m["id"] == pa.artifact_id:
                m["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
                m["size_in_bytes"] = len(blob)
        s = fr.Source(**{**self.trusted.__dict__,
                         "parity_sha256": hashlib.sha256(raw).hexdigest()})
        with tempfile.TemporaryDirectory(prefix="photocraft-parity-") as td:
            return fr.build_inventory(s, snap, archives,
                                      parity_report={**p, "_raw_bytes": raw},
                                      workdir=Path(td))

    def test_six_real_digests_are_exactly_bound(self):
        inv = self._report()
        self.assertEqual(set(fr.pe.DIGEST_FIELDS) & set(self.parity),
                         set(fr.pe.DIGEST_FIELDS))
        for k in fr.pe.DIGEST_FIELDS:
            self.assertEqual(self.parity[k], inv["plan"]["parity"][k])
        for k in fr.pe.DIGEST_FIELDS:
            with self.subTest(field=k):
                with self.assertRaises(fr.Refuse):
                    self._report(**{k: "0" * 64})
                with self.assertRaises(fr.Refuse):
                    self._report(**{k: "A" * 64})
                with self.assertRaises(fr.Refuse):
                    self._report(**{k: None})
        # A missing field in the report, not merely an altered value.
        p = json.loads(json.dumps(self.parity))
        del p["web-wasm-sha256"]
        raw = json.dumps(p).encode()
        blob = zip_bytes({"parity.json": raw})
        pa = next(a for a in self.archives if a.name == self.par_name)
        archives = [fr.Archive(**{**a.__dict__, "data": blob,
                                  "digest": hashlib.sha256(blob).hexdigest(),
                                  "size_in_bytes": len(blob)})
                    if a is pa else a for a in self.archives]
        snap = json.loads(json.dumps(self.snapshot))
        for m in snap["artifacts"]:
            if m["id"] == pa.artifact_id:
                m["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
                m["size_in_bytes"] = len(blob)
        s = fr.Source(**{**self.trusted.__dict__,
                         "parity_sha256": hashlib.sha256(raw).hexdigest()})
        with tempfile.TemporaryDirectory(prefix="photocraft-parity-") as td:
            with self.assertRaises(fr.Refuse):
                fr.build_inventory(s, snap, archives,
                                   parity_report={**p, "_raw_bytes": raw},
                                   workdir=Path(td))

    def test_png_mismatch_negative_and_case_strictness(self):
        # The exact coordinator counterexample: ONE case's two PNG digests
        # differ, every other ok/true, difference count and all hashes of the
        # report bytes, carrier and external parity SHA stay consistent.
        p = json.loads(json.dumps(self.parity))
        p["cases"][0]["web-png-sha256"] = "d" * 64
        self.assertNotEqual(p["cases"][0]["lite-png-sha256"],
                            p["cases"][0]["web-png-sha256"])
        self.assertTrue(all(c["png_equal"] is True and c["rgba_equal"] is True
                            and c["different-pixels"] == 0
                            and c["max-channel-delta"] == 0 for c in p["cases"]))
        raw = json.dumps(p).encode()
        blob = zip_bytes({"parity.json": raw})
        pa = next(a for a in self.archives if a.name == self.par_name)
        outer = hashlib.sha256(blob).hexdigest()
        archives = [fr.Archive(**{**a.__dict__, "data": blob, "digest": outer,
                                  "size_in_bytes": len(blob)})
                    if a is pa else a for a in self.archives]
        snap = json.loads(json.dumps(self.snapshot))
        for m in snap["artifacts"]:
            if m["id"] == pa.artifact_id:
                m["digest"] = "sha256:" + outer
                m["size_in_bytes"] = len(blob)
        s = fr.Source(**{**self.trusted.__dict__,
                         "parity_sha256": hashlib.sha256(raw).hexdigest()})
        with tempfile.TemporaryDirectory(prefix="photocraft-parity-") as td:
            with self.assertRaisesRegex(fr.Refuse, "different PNG bytes"):
                fr.build_inventory(s, snap, archives,
                                   parity_report={**p, "_raw_bytes": raw},
                                   workdir=Path(td))
        # A report carrying the mismatched PNG digest as one of the six
        # independently recomputed fields is also refused.
        p['web-wasm-sha256'] = 'd' * 64
        with self.assertRaises(fr.Refuse):
            self._report(**{k: p[k] for k in fr.pe.DIGEST_FIELDS})
        # Strict booleans, strict integers, exact seven named cases.
        for change in ({"png_equal": 1}, {"rgba_equal": "true"},
                       {"different-pixels": True}, {"max-channel-delta": False}):
            with self.subTest(change=change):
                c = json.loads(json.dumps(self.parity))
                c["cases"][0].update(change)
                with self.assertRaises(fr.Refuse):
                    self._report(**{k: v for k, v in c.items() if k == "cases"})


class TestRealInfoZipWebStructure(Base):
    """WEB-PR §4.5: only the Web PRODUCT layer admits Info-ZIP directories."""

    def _zip(self, **kw):
        blob, wasm_sha, zip_sha = web_zip_bytes(**kw)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "web.zip"
            p.write_bytes(blob)
            return fr.pe.web_wasm_from_zip(p, V, workdir=Path(td)), wasm_sha, zip_sha

    def test_zero_length_dirs_dotfiles_and_root_boot_are_accepted_but_not_selected(self):
        (sha, outer), wasm_sha, zip_sha = self._zip()
        self.assertEqual(sha, wasm_sha)
        self.assertEqual(outer, zip_sha)
        self.assertNotEqual(sha, outer)
        # The root boot is shipping data, never the app selected for parity.
        blob = web_zip_bytes()[0]
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            self.assertIn(f"photocraft-web-{V}/boot.js", zf.namelist())
            self.assertNotEqual(hashlib.sha256(zf.read(
                f"photocraft-web-{V}/boot.js")).hexdigest(), wasm_sha)
            self.assertLess(len(zf.read(f"photocraft-web-{V}/boot.js")), 1024)
        # Without the directory/dotfile/boot members the same app still works.
        (plain, _), _, _ = self._zip(dirs=False, dotfiles=False, boot=False)
        self.assertEqual(plain, wasm_sha)

    def test_zero_placeholders_links_aliases_traversal_and_extra_streams_refused(self):
        good, wasm_sha, _ = web_zip_bytes()
        root = f"photocraft-web-{V}"

        def patched(*, name=None, mode=None, size=None, data=None,
                    duplicate=False, flag=None, rename=None):
            """Central-directory-level edits; no candidate code is executed."""
            src, out = io.BytesIO(good), io.BytesIO()
            with zipfile.ZipFile(src) as zf, zipfile.ZipFile(out, "w") as w:
                for i in zf.infolist():
                    blob = zf.read(i) if not i.is_dir() else b""
                    target = i.filename == name
                    zi = zipfile.ZipInfo(
                        rename(i.filename) if target and rename else i.filename,
                        i.date_time)
                    zi.compress_type = i.compress_type
                    zi.external_attr = mode if target and mode is not None \
                        else i.external_attr
                    zi.flag_bits = flag if target and flag is not None else i.flag_bits
                    if target and size is not None:
                        zi.file_size = size
                    if duplicate and i.filename.endswith(".part-aa"):
                        w.writestr(zipfile.ZipInfo(i.filename, i.date_time), blob)
                    w.writestr(zi, data if target and data is not None else blob)
            return out.getvalue()

        aa = root + "/app/photocraft-web-0.24.7.part-aa"
        bad = {
            "zero-length app part": patched(name=aa, size=0, data=b""),
            "symlink byte-mode": patched(name=root + "/.htaccess",
                                         mode=(0o120777 << 16)),
            # zipfile drops flag_bits on write, so set the central-directory
            # encryption bit directly in the finished archive's bytes.
            "encrypted flag": encrypted_central_flag(
                patched(name=root + "/_headers"), root + "/_headers"),
            "duplicate part": patched(duplicate=True),
            "traversal member": patched(
                name=root + "/app/parts.txt",
                rename=lambda n: n.replace("app/parts.txt", "../parts.txt")),
            "path alias": patched(name=aa, rename=lambda n: n.replace("/app/", "/./app/")),
            "two joined gzip streams": web_zip_bytes(extra_stream=True)[0],
            "missing part": web_zip_bytes(gap=True)[0],
            "reordered parts": web_zip_bytes(order=[
                "photocraft-web-0.24.7.part-ab",
                "photocraft-web-0.24.7.part-aa"])[0],
        }
        for label, blob in bad.items():
            with self.subTest(negative=label):
                with tempfile.TemporaryDirectory() as td:
                    p = Path(td) / "web.zip"
                    p.write_bytes(blob)
                    with self.assertRaises(fr.Refuse):
                        fr.pe.web_wasm_from_zip(p, V, workdir=Path(td))
        self.assertEqual(good, web_zip_bytes()[0])

    def test_inventory_accepts_the_real_info_zip_before_any_write_intent(self):
        inv = self.inventory()
        self.assertEqual(inv["plan"]["parity"]["web-wasm-sha256"], self.web_wasm_sha)
        self.assertEqual(inv["plan"]["parity"]["web-zip-sha256"],
                         hashlib.sha256(self.assets[f"photocraft-web-{V}.zip"]).hexdigest())
        self.assertEqual(inv["plan"]["parity"]["cases"], 7)


class TestFormalReportStrictness(Base):
    """The producer's full 20-assertion contract, not an inventory subset."""

    def _inventory(self, **changes):
        p = json.loads(json.dumps(self.parity))
        p.update(changes)
        raw = json.dumps(p).encode()
        blob = zip_bytes({"parity.json": raw})
        pa = next(a for a in self.archives if a.name == self.par_name)
        outer = hashlib.sha256(blob).hexdigest()
        archives = [fr.Archive(**{**a.__dict__, "data": blob, "digest": outer,
                                  "size_in_bytes": len(blob)})
                    if a is pa else a for a in self.archives]
        snap = json.loads(json.dumps(self.snapshot))
        for m in snap["artifacts"]:
            if m["id"] == pa.artifact_id:
                m["digest"] = "sha256:" + outer
                m["size_in_bytes"] = len(blob)
        s = fr.Source(**{**self.trusted.__dict__,
                         "parity_sha256": hashlib.sha256(raw).hexdigest()})
        with tempfile.TemporaryDirectory(prefix="photocraft-parity-") as td:
            return fr.build_inventory(s, snap, archives,
                                      parity_report={**p, "_raw_bytes": raw},
                                      workdir=Path(td))

    def test_formal_report_with_all_twenty_real_assertions_passes(self):
        self.assertEqual(len(fr.PARITY_REQUIRED_ASSERTIONS), 20)
        inv = self._inventory()
        self.assertTrue(all(self.parity["assertions"][k] is True
                            for k in fr.PARITY_REQUIRED_ASSERTIONS))

    def test_missing_false_skipped_unavailable_and_rehearsal_markers_refused(self):
        for label, change in (
                ("ten-assertion subset", {"assertions": {
                    k: True for k in fr.PARITY_ASSERTIONS}}),
                ("missing assertion", {"assertions": {
                    k: True for k in fr.PARITY_REQUIRED_ASSERTIONS[:-1]}}),
                ("false assertion", {"assertions": {
                    **self.parity["assertions"], "runtime-web": False}}),
                ("unavailable status", {"status": "unavailable"}),
                ("skipped status", {"status": "skipped"}),
                ("rehearsal scope", {"scope": "pr-rehearsal"}),
                ("releaseEligible marker", {"releaseEligible": False}),
                ("skipped case status", {"cases": [
                    {**self.parity["cases"][0], "status": "skipped"}] +
                    self.parity["cases"][1:]})
        ):
            with self.subTest(negative=label):
                with self.assertRaises(fr.Refuse):
                    self._inventory(**change)

    def test_missing_independent_raw_copy_cannot_produce_a_plan(self):
        with tempfile.TemporaryDirectory(prefix="photocraft-parity-") as td:
            with self.assertRaisesRegex(fr.Refuse, "independently supplied raw copy"):
                fr.build_inventory(self.trusted, self.snapshot, self.archives,
                                   None, workdir=Path(td))


class TestIssue26OperatorIdentity(unittest.TestCase):
    """Frozen snapshot logic: two labelled, independent operator identities."""

    def _snapshot(self):
        # Reuse the existing fixture's plain read-only snapshot by class.
        host = TestSourceBinding(methodName="test_wrong_repository_event_or_tag_is_refused")
        host.setUp()
        return host.source, json.loads(json.dumps(host.snapshot))

    def test_triggering_actor_facts_are_exactly_the_reviewed_operator(self):
        s, snap = self._snapshot()
        ok = fr.validate_source(s, snap)
        self.assertEqual(ok["task-mode"], "completed-run-readonly")
        # The adapter's two labelled retry-source facts are never the bot's.
        for key, value in (("triggering_actor_id", fr.ACTOR_ID),
                           ("triggering_actor_type", fr.ACTOR_TYPE)):
            with self.subTest(key=key):
                good = {**snap, "run": {**snap["run"], key: value}}
                fr.validate_source(s, good)
                for bad in (fr.DRAFT_AUTHOR_ID, fr.DRAFT_AUTHOR_TYPE, "", None,
                            True, 44139210):
                    with self.subTest(bad=bad), self.assertRaises(fr.Refuse):
                        fr.validate_source(
                            s, {**snap, "run": {**snap["run"], key: bad}})

    def test_same_run_write_requires_labelled_retry_source(self):
        # A historical sample without the labelled facts stays read-only.
        s, snap = self._snapshot()
        for key in ("triggering_actor_id", "triggering_actor_type"):
            legacy = json.loads(json.dumps(snap))
            legacy["run"].pop(key, None)
            with self.subTest(key=key):
                self.assertEqual(fr.validate_source(s, legacy)["task-mode"],
                                 "completed-run-readonly")
        # The same-run write contract is a different task context; its adapter
        # supplies both labels, and missing them is an explicit refusal.
        self.assertIsNot(fr.SAME_RUN_DRAFT, fr.COMPLETED_RUN_TASK)
        # Same-run write admission is refused for a snapshot without both
        # labels (the unlabelled historical shape has no write edge). The
        # earlier frozen checks may fire first; every path ends in Refuse.
        good = json.loads(json.dumps(snap))
        good["run"].update(triggering_actor_id=fr.ACTOR_ID,
                           triggering_actor_type=fr.ACTOR_TYPE)
        for key in ("triggering_actor_id", "triggering_actor_type"):
            bad = json.loads(json.dumps(good))
            bad["run"].pop(key)
            with self.subTest(key=key), self.assertRaises(fr.Refuse):
                fr.validate_source(s, bad, fr.SAME_RUN_DRAFT)


class TestIssue26R2NewContractIdentity(unittest.TestCase):
    """Every NEW_TASK_JOB_SET checkpoint needs both labelled retry facts."""

    def _new_contract(self, J="2"):
        import sys
        from importlib.machinery import SourceFileLoader
        # Reuse the already-loaded adapter/simulator: load_module() would
        # replace ga in sys.modules and cross-contaminate the other suite.
        ga = sys.modules.get("github_api")
        sim = sys.modules.get("offline_simulator")
        if ga is None or sim is None:
            ga = SourceFileLoader("github_api", str(
                Path(__file__).with_name("github_api.py"))).load_module()
            sim = SourceFileLoader("offline_simulator", str(
                Path(__file__).with_name("offline_simulator.py"))).load_module()
        f = sim.Fixture()
        s = f.completed_new_task(J=J)
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 write_attempts=int(J), provenance=f.provenance,
                                 task=fr.PUBLISHER_FINAL,
                                 trusted_record=f.trusted_record)
        self.assertIs(fr.PUBLISHER_FINAL.job_set, fr.NEW_TASK_JOB_SET)
        self.assertIs(fr.SAME_RUN_DRAFT.job_set, fr.NEW_TASK_JOB_SET)
        self.assertIs(fr.INVENTORY_COLLECTION.job_set, fr.NEW_TASK_JOB_SET)
        self.assertIs(fr.COMPLETED_RUN_TASK.job_set, fr.HISTORICAL_JOB_SET)
        return s, snap

    def _variants(self, snap):
        good = json.loads(json.dumps(snap))
        for key in ("triggering_actor_id", "triggering_actor_type"):
            good["run"][key] = (fr.ACTOR_ID if key.endswith("id")
                                else fr.ACTOR_TYPE)
        out = [("complete", good)]
        for key in ("triggering_actor_id", "triggering_actor_type"):
            missing = json.loads(json.dumps(good))
            missing["run"].pop(key)
            out.append(("missing " + key, missing))
        both = json.loads(json.dumps(good))
        for key in ("triggering_actor_id", "triggering_actor_type"):
            both["run"].pop(key)
        out.append(("missing both", both))
        for key, bad in (("triggering_actor_id", fr.DRAFT_AUTHOR_ID),
                         ("triggering_actor_type", fr.DRAFT_AUTHOR_TYPE)):
            wrong = json.loads(json.dumps(good))
            wrong["run"][key] = bad
            out.append(("wrong " + key, wrong))
        return out

    def test_publisher_final_requires_exact_both_facts_and_history_stays_legacy(self):
        for J in ("1", "2"):
            s, snap = self._new_contract(J=J)
            for name, variant in self._variants(snap):
                with self.subTest(J=J, variant=name):
                    if name == "complete":
                        out = fr.validate_source(s, variant, fr.PUBLISHER_FINAL)
                        self.assertEqual(out["task-mode"], "completed-run-readonly")
                        self.assertEqual(out["task-phase"], "publisher-final")
                    else:
                        with self.assertRaises(fr.Refuse):
                            fr.validate_source(s, variant, fr.PUBLISHER_FINAL)
            # The same new-contract check must also hold at the same-run draft
            # checkpoint, which uses the identical NEW_TASK_JOB_SET.
            for name, variant in self._variants(snap):
                if name != "complete":
                    with self.subTest(J=J, same_run=name), self.assertRaises(fr.Refuse):
                        fr.validate_source(s, variant, fr.SAME_RUN_DRAFT)
            # ONLY the historical read-only sample keeps the old shape.
            legacy = json.loads(json.dumps(snap))
            for key in ("triggering_actor_id", "triggering_actor_type"):
                legacy["run"].pop(key, None)
            with self.assertRaises(fr.Refuse):
                fr.validate_source(s, legacy, fr.PUBLISHER_FINAL)


class TestIssue26R2HistoricalIsolation(unittest.TestCase):
    """The unlabelled historical shape stays with COMPLETED_RUN_TASK only."""

    def test_historical_read_only_snapshot_accepts_both_actor_fact_shapes(self):
        host = TestSourceBinding(
            methodName="test_wrong_repository_event_or_tag_is_refused")
        host.setUp()
        s, snap = host.source, json.loads(json.dumps(host.snapshot))
        # The frozen historical sample has no triggering_actor_id/type.
        self.assertEqual(fr.validate_source(s, snap)["task-mode"],
                         "completed-run-readonly")
        labelled = json.loads(json.dumps(snap))
        labelled["run"].update(triggering_actor_id=fr.ACTOR_ID,
                               triggering_actor_type=fr.ACTOR_TYPE)
        self.assertEqual(fr.validate_source(s, labelled)["task-mode"],
                         "completed-run-readonly")
        # A conflict value is never trusted, even in the read-only sample.
        for key, bad in (("triggering_actor_id", fr.DRAFT_AUTHOR_ID),
                         ("triggering_actor_type", fr.DRAFT_AUTHOR_TYPE)):
            with self.subTest(key=key), self.assertRaises(fr.Refuse):
                fr.validate_source(s, {**snap, "run": {**snap["run"], key: bad}})


class TestRehearsalProducts(Base):
    """Reuse the local ZIP fixtures as one push batch, with a GET-only transport."""

    def setUp(self):
        super().setUp()
        import rehearsal_readback as rr
        import rehearsal_inventory as ri
        import re

        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.rows = [a for a in self.snapshot["artifacts"] if a["name"] != self.inv_name]
        self.jobs = [dict(id=i, name=name, status="completed", conclusion="success",
                          run_id=R, run_attempt=B, head_sha=F)
                     for i, name in enumerate(sorted(fr.REHEARSAL_JOB_SET.expected), 1)]
        next(j for j in self.jobs if j["name"] == ri.FINALIZER).update(
            status="in_progress", conclusion=None)
        for a in self.archives:
            if a.name != self.inv_name:
                (self.root / (a.artifact_id + ".zip")).write_bytes(a.data)
        for a in self.rows:
            a["workflow_run"]["head_branch"] = rr.HEAD_BRANCH
        credits = dict(schema=1, repo=fr.REPOSITORY, head=F, branch=rr.HEAD_BRANCH,
                       head_date=self.source.published_at, commits=1, unattributed_commits=0,
                       contributors=[{"login": "sample"}], models=[])
        self.carrier(ri.CONTRIBUTOR(R), {"contributors.json": json.dumps(credits).encode()})
        self.provenance.update({"event-name": "push", "source-ref": rr.REHEARSAL_REF,
                                "caller_github_event_name": "push",
                                "caller_github_ref": rr.REHEARSAL_REF})
        lite = self.lite_outputs["zip-name"]
        digest = self.carrier(self.lite_name, {
            lite: self.assets[lite], lite + ".sha256": self.assets[lite + ".sha256"],
            "verification.json": self.assets["verification.json"],
            "ci-provenance.json": json.dumps(self.provenance).encode()})
        self.parity["lite-artifact-sha256"] = digest
        self.carrier(self.par_name, {"parity.json": json.dumps(self.parity).encode() + b"\n"})

        # Only resolve the binding step's own simple needs expressions. A
        # preceding step's env (including its token) never reaches this one.
        wf = Path(__file__).parents[1] / "workflows/fork-platforms-rehearsal.yml"
        job = wf.read_text(encoding="utf-8").split("\n  inventory:\n", 1)[1]
        step, = (s for s in job.split("\n      - ") if "rehearsal_originals.py" in s)
        outputs = {"gate.outputs.version": V, "gate.outputs.source_sha": F,
                   "lite.outputs.artifact-id": LITE_ID, "lite.outputs.artifact-digest": digest,
                   "lite.outputs.artifact-name": self.lite_name}
        self.env = dict(GITHUB_RUN_ID=R, GITHUB_REPOSITORY=fr.REPOSITORY,
                        GITHUB_REPOSITORY_ID=fr.REPOSITORY_ID, TREE_SHA=Y)
        header = step.split("\n        run:", 1)[0]
        self.assertNotIn("GH_TOKEN", header)
        header = header.partition("\n        env:\n")[2]
        for key, expr in re.findall(r"(?m)^          (\w+): \${{ needs\.([\w.-]+) }}$", header):
            self.env[key] = outputs[expr]

    def carrier(self, name, members, *, pack=zip_bytes):
        data = pack(members)
        digest = hashlib.sha256(data).hexdigest()
        row = next(a for a in self.rows if a["name"] == name)
        row.update(digest="sha256:" + digest, size_in_bytes=len(data))
        (self.root / (row["id"] + ".zip")).write_bytes(data)
        return digest

    def collect(self, **overrides):
        import rehearsal_originals as ro
        env = {**self.env, **overrides}
        return ro.build(self.rows, self.jobs, {k: v for k, v in env.items() if v is not None},
                        self.root)

    def read_back(self, identity, originals, *, inventory_zip=zip_bytes,
                  run_fields=None, observed_workflow=None, main=None):
        import form_rehearsal as form
        import github_api as ga
        import rehearsal_inventory as ri
        import rehearsal_readback as rr
        import rehearsal_source as rs
        import urllib.parse

        def document(name, value):
            path = self.root / name
            path.write_text(json.dumps(value), encoding="utf-8")
            return path

        if main is None:
            main = sim.workflow_contents(main=True)
        repo = {"id": fr.REPOSITORY_ID, "full_name": fr.REPOSITORY}
        run = dict(id=R, workflow_id=rr.WORKFLOW_ID, name=rr.WORKFLOW_NAME,
                   event="push", path=rr.WORKFLOW_PATH, head_branch=rr.HEAD_BRANCH,
                   head_sha=F, run_attempt=B, status="in_progress", conclusion=None,
                   actor=dict(id=fr.ACTOR_ID, login=fr.ACTOR, type=fr.ACTOR_TYPE),
                   referenced_workflows=workflow_refs(rr.REHEARSAL_REF),
                   repository=repo, head_repository=repo)
        tag = dict(ref=REF, object=dict(type="commit", sha=T))
        anchor = dict(sha=M, tree={"sha": "5" * 40})
        source = rs.build(identity, self.snapshot["upstream"], tag, anchor, main, run=run)
        result = ri.compose(identity=document("identity", identity),
                            originals=document("originals", originals),
                            source=document("source", source), out=self.root / "inventory")
        self.rows.append(next(a for a in self.snapshot["artifacts"] if a["name"] == self.inv_name))
        self.rows[-1]["workflow_run"]["head_branch"] = rr.HEAD_BRANCH
        self.carrier(self.inv_name, {"plan.json": result["plan_bytes"],
                                     fr.SHA256SUMS_NAME: result["sums"]}, pack=inventory_zip)
        for job in self.jobs:
            job.update(status="completed", conclusion="success")
        base = ga.REPO + "/actions/runs/" + R
        responses = {
            base: dict(run, status="completed", conclusion="success"),
            base + "/artifacts": dict(artifacts=self.rows, total_count=len(self.rows)),
            base + "/attempts/1/jobs": dict(jobs=self.jobs, total_count=len(self.jobs)),
            ga.UPSTREAM + "/releases/" + U: dict(self.snapshot["upstream"], name=V, body="test"),
            ga.UPSTREAM + "/git/ref/tags/" + TAG: tag,
            ga.REPO + "/git/commits/" + M: anchor,
            ga.REPO + "/contents/" + fr.WORKFLOW_PATH: main,
        }

        if run_fields is not None:
            responses[base].update(run_fields)
        if observed_workflow is not None:
            responses[ga.REPO + "/contents/" + fr.WORKFLOW_PATH] = observed_workflow

        def get(req):
            self.assertEqual(req.method, "GET")
            path = urllib.parse.urlsplit(req.url).path
            if path in responses:
                body = json.dumps(responses[path]).encode()
            else:
                body = (self.root / (path.split("/")[-2] + ".zip")).read_bytes()
            return ga.Response(200, {}, body, req.url)

        work = self.root / "read"
        work.mkdir()
        return form.read_rehearsal(ga.Client(get), build_id=R, build_attempt=B,
                                   caller=fr.REPOSITORY, ref=rr.REHEARSAL_REF,
                                   task_label=fr.REHEARSAL_JOB_SET.label, workdir=work)

    @staticmethod
    def integrated_workflow():
        import base64
        raw = (Path(__file__).parents[2] / fr.WORKFLOW_PATH).read_bytes().replace(b"\r\n", b"\n")
        return dict(path=fr.WORKFLOW_PATH, type="file", size=len(raw), encoding="base64",
                    sha=hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(),
                    content=base64.b64encode(raw).decode("ascii"))

    def test_rehearsal_with_integrated_main_reaches_receipt(self):
        batch = self.read_back(*self.collect(), main=self.integrated_workflow())
        self.assertTrue(batch.handles_verified)
        self.assertFalse(batch.history_complete)
        self.assertEqual(len(batch.assets), 29)

    def test_legacy_four_job_caller_is_not_a_main_anchor(self):
        with self.assertRaisesRegex(fr.Refuse, "unreviewed fork release workflow"):
            self.read_back(*self.collect(), main=sim.workflow_contents(main=False))

    def test_old_inventory_cannot_switch_to_another_reviewed_main_blob(self):
        import github_api as ga
        with self.assertRaisesRegex(ga.ApiRefuse, "workflow"):
            self.read_back(*self.collect(), observed_workflow=self.integrated_workflow())

    def test_step_outputs_bind_a_large_platform_product_through_the_receipt(self):
        import github_api as ga
        group = "release-arch-aarch64"
        member, = self.groups[group]
        self.carrier(group, {member: b"x" * (fr.LITE_JSON_BUDGET + 1)})
        for key, bad in (("VERSION", "1.0.0"), ("SOURCE_SHA", Y), ("LITE_ID", INV_ID),
                         ("LITE_NAME", self.inv_name), ("LITE_DIGEST", "0" * 64)):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ga.ApiRefuse, "has no " + key):
                    self.collect(**{key: None})
                with self.assertRaises(ga.ApiRefuse):
                    self.collect(**{key: bad})
        batch = self.read_back(*self.collect())
        self.assertTrue(batch.handles_verified)
        self.assertFalse(batch.history_complete)
        self.assertEqual(len(batch.assets), 29)

    def read_inventory_modes(self, link=None, *, dos_attrs=None):
        # Only vary central directory metadata. Keep the generated bytes and
        # both flat filenames unchanged, even for DOS directory markers.
        def pack(members):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                for name, data in members.items():
                    info = zipfile.ZipInfo(name)
                    if dos_attrs is not None:
                        info.create_system = 0
                        info.external_attr = dos_attrs.get(name, 0x20)
                    else:
                        info.create_system = 3
                        info.external_attr = (0o120777 if name == link else 0o600) << 16
                    zf.writestr(info, data)
            return buf.getvalue()

        return self.read_back(*self.collect(), inventory_zip=pack)

    def test_inventory_accepts_stored_files_without_unix_type_bits(self):
        self.assertTrue(self.read_inventory_modes().handles_verified)

    def test_completed_read_requires_fresh_call_evidence(self):
        with self.assertRaisesRegex(fr.Refuse, "workflow evidence"):
            self.read_back(*self.collect(), run_fields={"referenced_workflows": None})

    def test_completed_read_refuses_a_shared_platform_substitution(self):
        import rehearsal_readback as rr
        rows = workflow_refs(rr.REHEARSAL_REF)
        rows[1] = {"path": fr.SHARED_WORKFLOWS + "release.yml@" + fr.SHARED_PIN,
                   "sha": fr.SHARED_PIN}
        with self.assertRaisesRegex(fr.Refuse, "referenced workflows"):
            self.read_back(*self.collect(), run_fields={"referenced_workflows": rows})

    def test_completed_read_recomputes_the_declared_workflow_blob(self):
        main = sim.workflow_contents(main=True)
        with self.assertRaisesRegex(fr.Refuse, "blob bytes"):
            self.read_back(*self.collect(), observed_workflow=dict(main, content=(
                "A" + main["content"][1:])))

    def test_inventory_accepts_dos_archive_files(self):
        self.assertTrue(self.read_inventory_modes(dos_attrs={}).handles_verified)

    def test_inventory_refuses_dos_directory_on_plan(self):
        import github_api as ga
        with self.assertRaisesRegex(ga.ApiRefuse, "special or encrypted ZIP member: plan.json"):
            self.read_inventory_modes(dos_attrs={"plan.json": 0x30})

    def test_inventory_refuses_dos_directory_on_sums(self):
        import github_api as ga
        with self.assertRaisesRegex(ga.ApiRefuse, "special or encrypted ZIP member: SHA256SUMS"):
            self.read_inventory_modes(dos_attrs={fr.SHA256SUMS_NAME: 0x30})

    def test_inventory_refuses_link_metadata_on_plan(self):
        import github_api as ga
        with self.assertRaisesRegex(ga.ApiRefuse, "special or encrypted ZIP member: plan.json"):
            self.read_inventory_modes("plan.json")

    def test_inventory_refuses_link_metadata_on_sums(self):
        import github_api as ga
        with self.assertRaisesRegex(ga.ApiRefuse, "special or encrypted ZIP member: SHA256SUMS"):
            self.read_inventory_modes(fr.SHA256SUMS_NAME)

    def test_truncated_inventory_is_a_controlled_read_refusal(self):
        import github_api as ga
        with self.assertRaisesRegex(ga.ApiRefuse, "invalid Actions archive"):
            self.read_back(*self.collect(), inventory_zip=lambda m: zip_bytes(m)[:-16])

    def test_platform_exception_is_bounded_and_does_not_apply_to_parity(self):
        import github_api as ga
        import rehearsal_inventory as ri
        expected = self.groups["release-web"]
        info = zipfile.ZipInfo(expected[0])
        info.file_size = ga.MAX_UPLOAD_READ
        ri.check_platform_members([info], expected)
        info.file_size += 1
        with self.assertRaisesRegex(fr.Refuse, "exceeds its budget"):
            ri.check_platform_members([info], expected)
        self.carrier(self.par_name, {"parity.json": b" " * (fr.LITE_JSON_BUDGET + 1)})
        with self.assertRaisesRegex(fr.Refuse, "exceeds its budget: parity.json"):
            self.collect()

    def test_resealed_web_digest_fails_collection_and_readback(self):
        self.reject_resealed_claim("web-wasm-sha256")

    def test_resealed_lite_digest_fails_collection_and_readback(self):
        self.reject_resealed_claim("lite-wasm-sha256")

    def reject_resealed_claim(self, field):
        import base64
        identity, originals = self.collect()
        report = {**self.parity, field: "0" * 64}
        raw = json.dumps(report).encode() + b"\n"
        self.carrier(self.par_name, {"parity.json": raw})
        with self.assertRaisesRegex(fr.Refuse, field):
            self.collect()
        # Model a previously accepted bad report. Generate its matching
        # inventory so the read cannot refuse just on a stale plan hash.
        forged = {**originals, "parity-report": report,
                  "parity-raw-bytes": base64.b64encode(raw).decode(),
                  "digests": {**originals["digests"], field: report[field]}}
        with self.assertRaisesRegex(fr.Refuse, field):
            self.read_back(identity, forged)
