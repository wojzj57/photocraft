#!/usr/bin/env python3
"""Offline simulated GitHub transport for the Fork API rehearsal.

A standalone injected test double, deliberately separate from the adapter's
`Client`/`CallLog`: it records the REAL `Request` objects built by the
adapter, serves fixture pages/redirects/errors whose SHAPES were read-only
checked against `gh api` on run 48695652290, and refuses any modifying
request unless the offline rehearsal explicitly enabled its OWN
authorization flag. It never opens a socket and never imports
`urllib_sender`. The adapter's tests assert against its independent
`READ_ENDPOINTS`/`WRITE_ENDPOINTS` tables, not against this simulator's state.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import sys
import urllib.parse
import zipfile
import zlib
from dataclasses import dataclass, field
from importlib.machinery import SourceFileLoader
from pathlib import Path

if "fork_release" in sys.modules:
    fr = sys.modules["fork_release"]
else:
    fr = SourceFileLoader("fork_release", str(Path(__file__).with_name("fork_release.py"))).load_module()
ga = SourceFileLoader("github_api", str(Path(__file__).with_name("github_api.py"))).load_module()

READ_TOKEN = "offline-read-token-DO-NOT-LOG"
WRITE_TOKEN = "offline-write-token-DO-NOT-LOG"


class OfflineRefuse(Exception):
    """The simulator caught a request outside the offline scenario."""


def zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 18, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o100644 << 16
            zf.writestr(zi, data)
    return buf.getvalue()


def lite_facts(version, head, tree):
    """The frozen source/packager facts shared by report and inner manifest.

    Real verification.json and the inner manifest carry the SAME source and
    packager objects; the kit/recipe digests are the reviewed compat.toml
    values, never a self-reported external trust anchor.
    """
    locksha, sourcesha = "3" * 64, "4" * 64
    source = {"kind": "git", "commit": head, "tree": tree,
              "recipeId": fr.LITE_RECIPE_ID,
              "adaptedLockSha256": locksha, "adaptedSourceSha256": sourcesha}
    packager = {"version": fr.LITE_TOOL_VERSION,
                "kitSha256": fr.LITE_KIT_SHA256,
                "recipeSha256": fr.LITE_RECIPE_SHA256,
                "adaptedLockSha256": locksha, "adaptedSourceSha256": sourcesha,
                "recipeId": fr.LITE_RECIPE_ID}
    return source, packager


def inner_lite(version, head, tree, *, source=None, packager=None) -> bytes:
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
    source, packager = lite_facts(version, head, tree)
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


def cli_acceptance(version, inner):
    """Synthetic cliAcceptance bound to the 17-member sample's own bytes.

    The exact 32 check names, 15 (label, category, exit) negative cases and
    summary come from the FROZEN contract in fork_release; the five digests
    are computed from this locally built sample, never from a real product ZIP
    or attachment. The adapter's `_check_cli_acceptance` is the production
    check; this only builds a shape-correct offline fixture.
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

def web_zip_bytes(version, *, dirs=True, dotfiles=True, boot=True,
                  extra_stream=False, order=None, gap=False) -> tuple[bytes, str, str]:
    """Small, REAL Info-ZIP shape from packaging/web/package.sh (no execution).

    `zip -r` records zero-byte STORED directory entries; the fixed packager
    also ships `.htaccess`, `_headers`, `HOSTING.md`, a root boot module,
    app glue and snippets. Only `app/parts.txt`'s ordered gzip slices are ever
    selected as the app. No member here is code this module runs.
    """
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


def inner_web_zip(version) -> tuple[bytes, str, str]:
    """The real Web product ZIP shape used by every offline fixture."""
    return web_zip_bytes(version)


def parity_report(V, F, Y, R, B, web_id, lite_id, digests):
    report = {"passed": True, "version": V, "head": F, "tree": Y,
              "run-id": R, "run-attempt": B, "web-artifact-id": web_id,
              "lite-artifact-id": lite_id, "consumer-commit": fr.CONSUMER_COMMIT,
              "assertions": {k: True for k in fr.PARITY_REQUIRED_ASSERTIONS},
              "cases": [{"name": n, "png_equal": True, "rgba_equal": True,
                         "psd-sha256": "a" * 64, "lite-png-sha256": "b" * 64,
                         "web-png-sha256": "b" * 64, "rgba-sha256": "c" * 64,
                         "different-pixels": 0, "max-channel-delta": 0}
                        for n in fr.PARITY_CASE_NAMES]}
    report.update({k: v for k, v in zip(fr.pe.DIGEST_FIELDS, digests)})
    return report


def workflow_contents(*, main):
    """Offline Contents fixture for the two reviewed fork-release layouts."""
    raw = (Path(__file__).parents[1] / "workflows/fork-release.yml").read_bytes()
    raw = raw.replace(b"\r\n", b"\n")
    # This legacy fixture exercises the previous four-job definition,
    # never the new read-only tag jobs or their task identity.
    raw = raw.split(b"\n  parity:\n", 1)[0]
    if hashlib.sha256(raw).hexdigest() != fr.LOCAL_PLATFORM_LAYOUT:
        raise ValueError("legacy workflow fixture differs from the reviewed layout")
    if main:
        # The reviewed main snapshot still delegated the platform build.
        # Reconstruct only that job fragment from the repository's older YAML.
        first = raw.index(b"    permissions:", raw.index(b"\n  platforms:\n"))
        last = raw.index(b"      craft-fonts-ref:", first)
        raw = raw[:first] + b"""    # GitHub checks the callee's declared permissions even for steps disabled by dry-run.
    permissions:
      contents: write
      packages: write
    uses: storytold/craft-common-actions/.github/workflows/release.yml@88148a57ef09ef407d73c0f385e04cc7f4c2720a
    with:
      dry-run: true
      app-name: photocraft
      app-title: PhotoCraft
""" + raw[last:]
    return dict(path=fr.WORKFLOW_PATH, type="file", size=len(raw), encoding="base64",
                sha=hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(),
                content=base64.b64encode(raw).decode("ascii"))


@dataclass
class Fixture:
    fail: dict = field(default_factory=dict)
    log: object = None
    offline_write_enabled: bool = False
    redirect_host: str = "productionresultssa18.blob.core.windows.net"
    mismatch_parity_png: bool = False

    def __post_init__(self):
        self.log = self.log or ga.CallLog()
        self._aid = 40000000000
        self.V = "0.24.7"
        self.T = "a" * 40
        self.M = "b" * 40
        self.F = "c" * 40
        self.Y = "d" * 40
        self.workflow = workflow_contents(main=False)
        self.WSHA = self.workflow["sha"]
        self.WRITER = "f" * 40
        self.U = "477390301"
        self.R = "51000000001"
        self.B = "1"
        self.TAG = "v" + self.V
        self.INV_ID = "16470000001"
        self.LITE_ID = "16470000002"
        self.DRAFT_ID = "90000000001"
        self.lite_name = fr.lite_artifact_name(self.V, self.F, self.R, self.B)
        self.inv_name = fr.inventory_artifact_name(self.R)
        self.par_name = fr.parity_artifact_name(self.R)
        self.groups = fr.expected_groups(self.V)
        self.release_rows = []
        self.asset_rows = []
        self.trusted_record = {}
        self._build()

    # ---- fixture data -------------------------------------------------------
    def _add(self, name, members):
        blob = zip_bytes(members)
        aid = str(self._aid)
        self._aid += 1
        rec = {"id": aid, "name": name, "size_in_bytes": len(blob),
               "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
               "expired": False, "expires_at": "2999-01-01T00:00:00Z",
               "workflow_run": {"id": self.R, "head_sha": self.F,
                                "head_branch": self.TAG,
                                "repository_id": fr.REPOSITORY_ID,
                                "head_repository_id": fr.REPOSITORY_ID}}
        self.artifacts_meta.append(rec)
        self.archive_bytes[aid] = blob
        return rec

    def _rest(self, rec):
        return {k: v for k, v in rec.items() if k != "data"}

    def _jobs(self):
        """Real 48695652290 names; a failed attempt-1 draft is the J=2 shape."""
        rows = [{"id": str(100 + i), "run_id": self.R, "run_attempt": self.B,
                 "head_sha": self.F, "name": n, "conclusion": "success",
                 "status": "completed", "check_run_id": str(70000000000 + i)}
                for i, n in enumerate(sorted(fr.EXPECTED_PRODUCTION_JOBS))]
        rows += [{"id": str(900 + i), "run_id": self.R, "run_attempt": self.B,
                  "head_sha": self.F, "name": n, "conclusion": "skipped",
                  "status": "completed", "check_run_id": str(80000000000 + i)}
                 for i, n in enumerate(sorted(fr.EXPECTED_SKIPPED_JOBS))]
        return rows

    def _build(self):
        self.artifacts_meta, self.archive_bytes = [], {}
        self.assets = {}
        self.web_zip, self.web_wasm_sha, web_zip_sha = inner_web_zip(self.V)
        web_zip_name = f"photocraft-web-{self.V}.zip"
        for name, members in sorted(self.groups.items()):
            self._add(name, {m: (self.web_zip if m == web_zip_name
                                 else (name + "/" + m).encode()) for m in members})
            for m in members:
                self.assets[m] = (self.web_zip if m == web_zip_name
                                  else (name + "/" + m).encode())
        self.web_zip_sha = web_zip_sha
        z = inner_lite(self.V, self.F, self.Y)
        zipsha = hashlib.sha256(z).hexdigest()
        self.zip_sha = zipsha
        sidecar = f"{zipsha}  photocraft-lite-{self.V}.zip\n".encode()
        self.assets[f"photocraft-lite-{self.V}.zip"] = z
        self.assets[f"photocraft-lite-{self.V}.zip.sha256"] = sidecar
        self.inner = fr._zip_members(z, root=f"photocraft-lite-{self.V}",
                                     subdirs=("licenses",))
        # Real verification.json shape: the packager is the TOOL (version
        # 0.1.0, four digests + recipeId, NO packager.sha256); source and
        # packager objects are EXACTLY the same as the inner manifest's.
        source, packager = lite_facts(self.V, self.F, self.Y)
        self.verification = {"schema": 1, "version": self.V, "head": self.F,
                             "tree": self.Y,
                             "source": source,
                             "packager": packager,
                             "zip": {"sha256": zipsha, "bytes": len(z)},
                             "abi": {"interfaceVersion": 1, "engineVersion": 1,
                                     "hasLiteMarker": True},
                             "finalWasm": {"sha256": hashlib.sha256(
                                 self.inner["ag-psd-photocraft_bg.wasm"]).hexdigest(),
                                 "bytes": len(self.inner["ag-psd-photocraft_bg.wasm"])},
                             "verification": {
                                 "summary": {"total": len(fr.LITE_WASM_CHECK_NAMES),
                                             "passed": len(fr.LITE_WASM_CHECK_NAMES),
                                             "failed": 0},
                                 "checks": [{"pass": True, "name": n} for n in
                                            sorted(fr.LITE_WASM_CHECK_NAMES)],
                                 "errors": []},
                             "cliAcceptance": cli_acceptance(self.V, self.inner)}
        self.provenance = {
            "caller_github_repository": fr.REPOSITORY,
            "caller_github_repository_id": fr.REPOSITORY_ID,
            "caller_github_event_name": fr.EVENT, "caller_github_ref": "refs/tags/" + self.TAG,
            "caller_github_sha": self.F, "caller_github_run_id": self.R,
            "caller_github_run_attempt": self.B,
            "source-ref": "refs/tags/" + self.TAG, "source-sha": self.F, "merge-sha": "",
            "event-name": fr.EVENT, "run-id": self.R, "run-attempt": self.B,
            "artifact-name": self.lite_name, "zip-name": f"photocraft-lite-{self.V}.zip",
            "zip-sha256": zipsha, "version": self.V, "source-tree": self.Y,
        }
        lite = self._add(self.lite_name, {
            f"photocraft-lite-{self.V}.zip": z,
            f"photocraft-lite-{self.V}.zip.sha256": sidecar,
            "verification.json": json.dumps(self.verification).encode(),
            "ci-provenance.json": json.dumps(self.provenance).encode(),
        })
        self.archive_bytes[self.LITE_ID] = self.archive_bytes.pop(lite["id"])
        lite["id"] = self.LITE_ID
        web_id = next(a["id"] for a in self.artifacts_meta if a["name"] == "release-web")
        web_outer = next(a["digest"].removeprefix("sha256:")
                         for a in self.artifacts_meta if a["name"] == "release-web")
        lite_outer = lite["digest"].removeprefix("sha256:")
        self.lite_wasm_sha = hashlib.sha256(
            self.inner["ag-psd-photocraft_bg.wasm"]).hexdigest()
        digests = (web_outer, lite_outer, self.web_zip_sha, zipsha,
                   self.web_wasm_sha, self.lite_wasm_sha)
        self.parity = parity_report(self.V, self.F, self.Y, self.R, self.B,
                                    web_id, self.LITE_ID, digests)
        if self.mismatch_parity_png:
            self.parity["cases"][0]["web-png-sha256"] = "d" * 64
        self.parity_sha256 = hashlib.sha256(json.dumps(self.parity).encode()).hexdigest()
        self._add(self.par_name, {"parity.json": json.dumps(self.parity).encode()})
        sums = fr.sums_bytes(self.assets)
        self.sums = sums
        self.inv_members = {"SHA256SUMS.txt": sums, "plan.json": b'{"assets":[]}'}
        inv = self._add(self.inv_name, self.inv_members)
        self.inventory_outer_sha256 = inv["digest"].removeprefix("sha256:")
        self.inventory_id = self.INV_ID
        self.archive_bytes[self.INV_ID] = self.archive_bytes.pop(inv["id"])
        inv["id"] = self.INV_ID
        self._add("contributor-snapshot-" + self.R + "-1", {"credits.txt": b"credits"})
        self.lite_outputs = {
            "verified": "true", "artifact-id": self.LITE_ID, "artifact-name": self.lite_name,
            "artifact-digest": lite["digest"].removeprefix("sha256:"),
            "zip-name": f"photocraft-lite-{self.V}.zip", "zip-sha256": zipsha,
            "version": self.V, "source-sha": self.F, "merge-sha": "",
            "run-id": self.R, "run-attempt": self.B,
            "artifact-url": f"https://github.com/{fr.REPOSITORY}/actions/runs/{self.R}/artifacts/{self.LITE_ID}",
        }
        self.upstream = {"id": self.U, "draft": False, "tag_name": self.TAG,
                         "published_at": "2026-12-18T02:00:00Z", "prerelease": False,
                         "name": self.TAG + " upstream", "body": "upstream body"}
        # Real run API keys: 35 (B1). No repository_id, tree_sha, workflow_sha,
        # trailers, dispatch inputs or ref_type. triggering_actor is an OBJECT.
        self.run = {"id": self.R, "workflow_id": fr.WORKFLOW_ID, "path": fr.WORKFLOW_PATH,
                    "event": fr.EVENT, "head_branch": self.TAG, "head_sha": self.F,
                    "run_attempt": self.B, "status": "completed",
                    "repository": {"id": int(fr.REPOSITORY_ID),
                                   "full_name": fr.REPOSITORY},
                    "head_repository": {"id": int(fr.REPOSITORY_ID),
                                        "full_name": fr.REPOSITORY},
                    "triggering_actor": {"login": fr.ACTOR, "id": int(fr.ACTOR_ID),
                                        "type": fr.ACTOR_TYPE},
                    "actor": {"login": fr.ACTOR, "id": int(fr.ACTOR_ID),
                              "type": fr.ACTOR_TYPE},
                    "html_url": f"https://github.com/{fr.REPOSITORY}/actions/runs/{self.R}",
                    "conclusion": "success", "created_at": "2026-12-18T02:00:00Z",
                    "updated_at": "2026-12-18T03:00:00Z"}
        self.run["referenced_workflows"] = [
            {"path": fr.SHARED_WORKFLOWS + "refresh-contributors.yml@" + fr.SHARED_PIN,
             "sha": fr.SHARED_PIN},
            *[{"path": f"{fr.REPOSITORY}/.github/workflows/{name}@{self.F}",
               "sha": self.F, "ref": "refs/tags/" + self.TAG}
              for name in ("fork-platforms.yml", "lite.yml")]]
        self.jobs = self._jobs()

    def new_task_record(self, *, phase, J="2"):
        """Reviewed same-run handoff record; NEVER synthesised from an API field."""
        return {"J": str(J), "approval-source": (
                    "inventory-collection" if phase == "inventory-collection"
                    else "same-run-draft"),
                "phase": phase, "dispatch-actor": fr.ACTOR,
                "dispatch-actor-id": fr.ACTOR_ID,
                "workflow-path": fr.WORKFLOW_PATH,
                "workflow-id": fr.WORKFLOW_ID,
                "repository": fr.REPOSITORY,
                "repository-id": fr.REPOSITORY_ID,
                "B": fr.PRODUCTION_ATTEMPT, "run-attempt": str(J),
                "draft-author": fr.DRAFT_AUTHOR,
                "draft-author-id": fr.DRAFT_AUTHOR_ID}

    def new_task(self, *, phase, J="2"):
        """Exact NEW_TASK_JOB_SET at one of the three checkpoints.

        Only offline-synthesised data: no historical multi-GB download, no
        workflow change, no real dispatch and no real GitHub write. REST lists
        only jobs that have started on this attempt.
        """
        self.phase, self.J = phase, str(J)
        js = fr.NEW_TASK_JOB_SET
        current = ("inventory" if phase == "inventory-collection" else "draft")
        # First collection: ALL 20 production jobs of the reviewed v1 set
        # (19 completed successes + the in_progress inventory), plus the
        # exact skipped rows. The optional shared Mac placeholder may appear
        # as an exact completed/skipped row; no real Mac runner is simulated.
        # Inventory collection: the 20 production roles with inventory as
        # the sole in_progress checkpoint. Draft entry / publisher final keep
        # the full expected set with their own phase semantics.
        wanted = (js.expected - {js.write_job}
                  if phase == "inventory-collection" else js.expected)
        rows = []
        for i, n in enumerate(sorted(wanted)):
            pending = n == current
            rows.append({"id": str(1000 + i), "run_id": self.R,
                         "run_attempt": self.J, "head_sha": self.F, "name": n,
                         "conclusion": None if pending else "success",
                         "status": "in_progress" if pending else "completed",
                         "check_run_url": ga.API_ROOT + ga.REPO +
                         "/check-runs/" + str(70000000000 + i)})
        rows += [{"id": str(2000 + i), "run_id": self.R, "run_attempt": self.J,
                  "head_sha": self.F, "name": n, "conclusion": "skipped",
                  "status": "completed",
                  "check_run_url": ga.API_ROOT + ga.REPO +
                  "/check-runs/" + str(80000000000 + i)}
                 for i, n in enumerate(sorted(js.skipped))]
        self.jobs = rows
        self.run = {**self.run, "run_attempt": self.J, "status": "in_progress",
                    "conclusion": None}
        if phase == "inventory-collection":
            inv = next(a for a in self.artifacts_meta if a["id"] == self.INV_ID)
            self.artifacts_meta.remove(inv)
            self.archive_bytes.pop(self.INV_ID, None)
        self.B = self.J
        self.trusted_record = self.new_task_record(phase=phase, J=self.J)
        return self.trusted_record

    def completed_new_task(self, *, J="1"):
        """Exact NEW_TASK_JOB_SET FINAL state, offline-synthesised only.

        With J=2, attempt 1's draft failed and attempt 2 retried ONLY the
        draft; every other production job stays at B=1 with the exact 25-name
        shape and four verdicts. This is the publisher's post-run check.
        """
        self.phase, self.J = "publisher-final", str(J)
        js = fr.NEW_TASK_JOB_SET
        rows = []
        for i, n in enumerate(sorted(js.expected)):
            failed = n == "draft" and int(self.J) > 1
            rows.append({"id": str(1000 + i), "run_id": self.R,
                         "run_attempt": "1", "head_sha": self.F, "name": n,
                         "conclusion": "failure" if failed else "success",
                         "status": "completed",
                         "check_run_url": ga.API_ROOT + ga.REPO +
                         "/check-runs/" + str(70000000000 + i)})
        rows += [{"id": str(2000 + i), "run_id": self.R, "run_attempt": "1",
                  "head_sha": self.F, "name": n, "conclusion": "skipped",
                  "status": "completed",
                  "check_run_url": ga.API_ROOT + ga.REPO +
                  "/check-runs/" + str(80000000000 + i)}
                 for i, n in enumerate(sorted(js.skipped))]
        if int(self.J) > 1:
            rows.append({"id": "3001", "run_id": self.R,
                         "run_attempt": self.J, "head_sha": self.F, "name": "draft",
                         "conclusion": "success", "status": "completed",
                         "check_run_url": ga.API_ROOT + ga.REPO +
                         "/check-runs/90000000001"})
        self.jobs = rows
        self.run = {**self.run, "run_attempt": self.J,
                    "status": "completed", "conclusion": "success"}
        self.B = self.J
        self.trusted_record = {}
        return self.source()

    def source(self, **kw):
        js = (fr.NEW_TASK_JOB_SET if getattr(self, "phase", "") else
              fr.HISTORICAL_JOB_SET)
        base = dict(ref="refs/tags/" + self.TAG, tag=self.TAG, version=self.V,
                    upstream_release_id=self.U, upstream_commit=self.T,
                    fork_main_commit=self.M, source_sha=self.F, tree_sha=self.Y,
                    run_id=self.R, workflow_sha=self.WSHA,
                    published_at=self.upstream["published_at"],
                    enabled_since="2026-12-18T00:00:00Z",
                    excluded_history=("v0.24.6", "477390300", "v0.24.0-rc.1", "v0.24.0-rc.2"),
                    verdicts=js.verdicts, lite_artifact_id=self.LITE_ID,
                    inventory_id=self.INV_ID,
                    inventory_outer_sha256=self.inventory_outer_sha256,
                    plan_sha256=None, sums_sha256=hashlib.sha256(self.sums).hexdigest(),
                    parity_sha256=self.parity_sha256)
        base.update(kw)
        return fr.Source(**base)

    def set_inventory_receipt(self, plan_bytes: bytes):
        """Replace the carrier's real bytes with the first-production plan."""
        inv = next(a for a in self.artifacts_meta if a["id"] == self.INV_ID)
        self.inv_members = {"plan.json": plan_bytes, "SHA256SUMS.txt": self.sums}
        blob = zip_bytes(self.inv_members)
        inv["size_in_bytes"] = len(blob)
        inv["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
        self.inventory_outer_sha256 = inv["digest"].removeprefix("sha256:")
        self.archive_bytes[self.INV_ID] = blob

    def receipt(self, s, expected):
        rc = SourceFileLoader("receipt", str(Path(__file__).with_name("receipt.py"))).load_module()
        return rc.receipt_from_inventory(s, {"assets": expected,
                                             "plan_bytes": self.inv_members["plan.json"]})

    def authorization(self, s):
        return ga.WriteAuthorization(
            repository=s.repository, repository_id=s.repository_id, actor=s.actor,
            tag=s.tag, version=s.version, enabled_since=s.enabled_since,
            excluded_history=tuple(s.excluded_history), writer_commit=self.WRITER,
            writer_logic_sha256=ga._file_sha("fork_release.py"),
            writer_adapter_sha256=ga._file_sha("github_api.py"),
            writer_evidence_sha256=ga._file_sha("parity_evidence.py"),
            trusted_record=self.trusted_record)

    def archives(self, snapshot):
        out = []
        want = set(self.groups) | {self.lite_name, self.inv_name, self.par_name}
        for a in snapshot["artifacts"]:
            if a["name"] not in want:
                continue
            blob = self.archive_bytes[a["id"]]
            out.append(fr.Archive(artifact_id=a["id"], name=a["name"],
                                  size_in_bytes=a["size_in_bytes"],
                                  digest=a["digest"].removeprefix("sha256:"),
                                  expires_at=a["expires_at"], expired=a["expired"],
                                  workflow_run=a["workflow_run"], data=blob))
        return out

    def parity_copy(self):
        return {**self.parity, "_raw_bytes": json.dumps(self.parity).encode()}

    def asset_count(self):
        return len(self.asset_rows)

    # ---- simulated transport ------------------------------------------------
    def sender(self, req: ga.Request) -> ga.Response:
        p = urllib.parse.urlsplit(req.url)
        headers = dict(req.headers)
        if req.method != "GET" and not self.offline_write_enabled:
            raise OfflineRefuse(f"simulated transport refused {req.method} without offline authorization")
        if headers.get("Authorization") not in (None, "Bearer " + READ_TOKEN, "Bearer " + WRITE_TOKEN):
            raise OfflineRefuse("simulated transport saw an unexpected credential")
        # Failure labels name a REQUEST PURPOSE STAGE (`run-http-502`,
        # `releases-timeout`, `artifacts-read-disconnect`), so a failure can be
        # aimed at a particular real endpoint without a test switch in the
        # production adapter. A bare label matches the first purpose beginning
        # with it. Calls are unaffected unless their purpose matches.
        INJECTABLE = {"read-disconnect": None, "http-403": 403, "http-404": 404,
                      "http-429": 429, "http-502": 502, "timeout": 504}
        injection = None
        for stage in self.fail:
            name = next((n for n in INJECTABLE if stage == n or
                         stage.endswith("-" + n)), None)
            if name is None:
                continue
            prefix = stage[:-(len(name) + 1)] if stage != name else ""
            if prefix and (req.purpose == prefix or
                           req.purpose.startswith(prefix + "-")):
                injection = name
                break
            if not prefix and (req.purpose == name or
                               req.purpose.startswith(name + "-")):
                injection = name
                break
        if injection is not None:
            if injection == "read-disconnect":
                raise OSError("simulated network disconnect with " + READ_TOKEN)
            return ga.Response(INJECTABLE[injection], {}, b'{"message":"simulated"}', req.url)
        if req.purpose.endswith("-redirect"):
            if "Authorization" in headers:
                raise OfflineRefuse("credential forwarded to redirect host")
            if req.purpose.startswith("artifact-zip"):
                aid = p.path.split("/redirect")[0].split("/")[-2]
                return ga.Response(200, {}, self.archive_bytes[aid], req.url)
            return ga.Response(404, {}, b"{}", req.url)
        if p.path.endswith("/zip") and req.purpose == "artifact-zip":
            aid = p.path.split("/")[-2]
            if "artifact-redirect" in self.fail:
                # Real API: 302 -> Azure Blob signed URL with a signature query.
                return ga.Response(302, {"Location":
                    f"https://{self.redirect_host}{p.path}/redirect"
                    "?se=2026-12-18T00%3A00%3A00Z&sig=offline-signature-DO-NOT-LOG&sp=r"},
                    b"", req.url)
            return ga.Response(200, {}, self.archive_bytes[aid], req.url)
        return self._api(req, p, urllib.parse.parse_qs(p.query))

    def _attempt_jobs(self):
        """GET /attempts/{n}/jobs for the completed NEW flow shapes."""
        by = {}
        for j in self.jobs:
            by.setdefault(str(j["run_attempt"]), []).append(j)
        return by

    def _api(self, req, p, q):
        path = p.path
        def reply(value, status=200, headers=None):
            return ga.Response(status, headers or {},
                               json.dumps(value).encode() if not isinstance(value, bytes) else value,
                               req.url)
        if "page-2-failure" in self.fail and (req.purpose.endswith("-page-2") or
                                              "page-2-failure" == req.purpose):
            return ga.Response(403, {}, b'{"message":"simulated page-2"}', req.url)
        if path == "/repos/" + fr.REPOSITORY:
            return reply({"id": fr.REPOSITORY_ID, "full_name": fr.REPOSITORY})
        if path.startswith("/repos/" + fr.UPSTREAM_REPOSITORY + "/releases/"):
            return reply(self.upstream)
        if path.startswith("/repos/" + fr.UPSTREAM_REPOSITORY + "/git/ref/tags/"):
            tag = path.rsplit("/", 1)[1]
            if tag != self.TAG:
                return reply({"message": "not found"}, 404)
            return reply({"ref": "refs/tags/" + tag,
                          "object": {"type": "commit", "sha": self.T}})
        if path == ga.REPO + "/git/ref/tags/" + self.TAG:
            return reply({"ref": "refs/tags/" + self.TAG,
                          "object": {"type": "tag", "sha": self.WSHA}})
        if path == ga.REPO + "/git/tags/" + self.WSHA:
            return reply({"sha": self.WSHA, "object": {
                "type": "commit", "sha": self.F}})
        if path == ga.REPO + "/git/commits/" + self.F:
            msg = "\n".join([f"Upstream-Release-ID: {self.U}", f"Upstream-Tag: {self.TAG}",
                             f"Upstream-Commit: {self.T}", f"Fork-Main-Commit: {self.M}"])
            return reply({"sha": self.F, "tree": {"sha": self.Y}, "message": msg,
                          "parents": [{"sha": self.T}]})
        if path == ga.REPO + "/git/commits/" + self.WRITER:
            return reply({"sha": self.WRITER, "tree": {"sha": self.Y}, "message": "writer",
                          "parents": [{"sha": self.T}]})
        if path == ga.REPO + "/git/commits/" + self.T:
            return reply({"sha": self.T, "tree": {"sha": self.Y}, "message": "upstream T",
                          "parents": []})
        if path == ga.REPO + "/contents/" + fr.WORKFLOW_PATH:
            return reply(self.workflow)
        if path == ga.REPO + "/actions/runs/" + self.R:
            return reply(self.run)
        if path.endswith("/attempts/1/jobs"):
            # The current NEW-task attempt J serves its REAL checkpoint rows;
            # the synthetic attempt-1 retry shape is only for older phases.
            if getattr(self, "phase", "") in ("inventory-collection", "draft-entry") \
                    and str(getattr(self, "J", "2")) == "1":
                return self._page(req, q, self._attempt_jobs().get("1", []),
                                  "jobs", "jobs")
            if getattr(self, "phase", "") == "publisher-final":
                return self._page(req, q, self._attempt_jobs().get("1", []),
                                  "jobs", "jobs")
            rows = self.jobs if not getattr(self, "phase", "") else [
                {"id": str(100 + i), "run_id": self.R, "run_attempt": "1",
                 "head_sha": self.F, "name": n, "conclusion": "success",
                 "status": "completed", "check_run_url": ga.API_ROOT + ga.REPO +
                 "/check-runs/" + str(70000000000 + i)}
                for i, n in enumerate(sorted(fr.NEW_TASK_JOB_SET.upstream))] + [
                    {"id": str(900 + i), "run_id": self.R, "run_attempt": "1",
                     "head_sha": self.F, "name": n, "conclusion": "skipped",
                     "status": "completed", "check_run_url": ga.API_ROOT + ga.REPO +
                     "/check-runs/" + str(80000000000 + i)}
                    for i, n in enumerate(sorted(fr.NEW_TASK_JOB_SET.skipped))] + [
                        {"id": "999", "run_id": self.R, "run_attempt": "1",
                         "head_sha": self.F, "name": "draft",
                         "conclusion": "failure", "status": "completed",
                         "check_run_url": ga.API_ROOT + ga.REPO +
                         "/check-runs/90000000001"}]
            return self._page(req, q, rows, "jobs", "jobs")
        if path.endswith("/attempts/" + str(getattr(self, "J", "2")) + "/jobs"):
            if getattr(self, "phase", "") in ("inventory-collection", "draft-entry",
                                              "publisher-final"):
                return self._page(req, q, self._attempt_jobs().get(self.J, []),
                                  "jobs", "jobs")
            # Same-run checkpoint: only started jobs on this attempt, plus a
            # reviewed draft-only retry shape for the historical J=2 sample.
            rows = self.jobs if getattr(self, "phase", "") else [
                # A retried job gets its own real numeric ID; never reuse an
                # attempt-1 ID from the historical synthetic sample.
                {"id": "903", "run_id": self.R, "run_attempt": "2",
                 "head_sha": self.F, "name": "draft", "conclusion": "success",
                 "status": "completed",
                 "check_run_url": ga.API_ROOT + ga.REPO +
                 "/check-runs/90000000001"}]
            return self._page(req, q, rows, "jobs", "jobs")
        if path == ga.REPO + "/actions/runs/" + self.R + "/artifacts":
            return self._page(req, q, [self._rest(a) for a in self.artifacts_meta],
                              "artifacts", "artifacts")
        if path.endswith("/workflows/" + fr.WORKFLOW_ID + "/runs"):
            return self._page(req, q, [], "workflow_runs", "concurrency")
        if "/actions/artifacts/" in path and not path.endswith("/zip"):
            aid = path.rsplit("/", 1)[1]
            a = next((x for x in self.artifacts_meta if x["id"] == aid), None)
            if a is None:
                return reply({"message": "not found"}, 404)
            return reply({**self._rest(a), "archive_download_url": ga.API_ROOT + ga.REPO +
                          f"/actions/artifacts/{aid}/zip"})
        if path == ga.REPO + "/releases":
            if req.method == "POST":
                return self._create(req)
            return self._page(req, q, self.release_rows, None, "releases")
        if path.startswith(ga.REPO + "/releases/") and path.endswith("/assets"):
            if req.method == "POST" or p.hostname == "uploads.github.com":
                return self._upload(req, q)
            did = path.split("/")[-2]
            return self._page(req, q, [a for a in self.asset_rows if a.get("release-id") == did],
                              None, "assets")
        if path.startswith(ga.REPO + "/releases/assets/"):
            aid = path.rsplit("/", 1)[1]
            a = next((x for x in self.asset_rows if x["id"] == aid), None)
            return reply(a) if a else reply({"message": "not found"}, 404)
        if path.startswith(ga.REPO + "/releases/"):
            did = path.rsplit("/", 1)[1]
            r = next((x for x in self.release_rows if x["id"] == did), None)
            return reply(r) if r else reply({"message": "not found"}, 404)
        return reply({"message": "unlisted offline endpoint"}, 404)

    def add_inventory_carrier(self, carrier: dict):
        """OFFLINE SIMULATION ONLY: exclusive, non-overwriting 16th carrier.

        Records the real immutable ID, outer SHA and bytes of a carrier built
        from the first-pass plan/sums. A duplicate name or ID is refused; no
        existing archive is replaced or deleted. No write authority is given.
        """
        inv_id = str(carrier.get("inventory-id", ""))
        outer = carrier.get("inventory-outer-sha256")
        blob = carrier.get("carrier-bytes")
        name = fr.inventory_artifact_name(self.R)
        if not fr.DECIMAL_RE.fullmatch(inv_id) \
                or not isinstance(outer, str) or not fr.SHA256_RE.fullmatch(outer) \
                or not isinstance(blob, bytes) \
                or hashlib.sha256(blob).hexdigest() != outer:
            raise OfflineRefuse("simulated 16th carrier has no real digest")
        if any(a["id"] == inv_id or a["name"] == name for a in self.artifacts_meta):
            raise OfflineRefuse("simulated 16th carrier would overwrite an archive")
        rec = {"id": inv_id, "name": name, "size_in_bytes": len(blob),
               "digest": "sha256:" + outer, "expired": False,
               "expires_at": "2999-01-01T00:00:00Z",
               "workflow_run": {"id": self.R, "head_sha": self.F,
                                "head_branch": self.TAG,
                                "repository_id": fr.REPOSITORY_ID,
                                "head_repository_id": fr.REPOSITORY_ID}}
        self.artifacts_meta.append(rec)
        self.archive_bytes[inv_id] = blob
        return rec

    def _page(self, req, q, rows, key, purpose):
        """Real REST paged shape: bare array or {list, total_count} + Link.

        Named-list endpoints (jobs/artifacts/workflow_runs) carry a stable
        total_count on EVERY page; release and release-asset endpoints stay
        bare arrays. The original query's filters are kept in the next Link.
        """
        page = int(q.get("page", ["1"])[0])
        size, start = 5, (page - 1) * 5
        chunk = rows[start:start + size]
        if key is None:
            value = chunk
        else:
            value = {key: chunk, "total_count": len(rows)}
        headers = {}
        if start + size < len(rows):
            # Preserve the original fixed filters (only per_page/page change).
            filters = {k: v[0] for k, v in q.items()
                       if k not in ("per_page", "page")}
            nxt_q = urllib.parse.urlencode(sorted({**filters,
                                                   "per_page": ga.PER_PAGE,
                                                   "page": str(page + 1)}.items()))
            nxt = ga.API_ROOT + urllib.parse.urlsplit(req.url).path + "?" + nxt_q
            headers["Link"] = f'<{nxt}>; rel="next"'
        return ga.Response(200, headers, json.dumps(value).encode(), req.url)

    def _create(self, req):
        if "create-disconnect" in self.fail:
            raise OSError("simulated create disconnect")
        if "create-502" in self.fail:
            return ga.Response(502, {}, b'{"message":"simulated create"}', req.url)
        body = fr._json(req.body.decode())
        did = self.DRAFT_ID
        row = {"id": did, "tag_name": body["tag_name"], "draft": True,
               "prerelease": body["prerelease"],
               "author": {"login": fr.DRAFT_AUTHOR, "id": int(fr.DRAFT_AUTHOR_ID),
                          "type": fr.DRAFT_AUTHOR_TYPE},
               "body": body["body"], "target_commitish": body["target_commitish"]}
        self.release_rows.append(row)
        return ga.Response(201, {}, json.dumps(row).encode(), req.url)

    def _upload(self, req, q):
        name = q.get("name", [""])[0]
        if "upload-disconnect" in self.fail and len(self.asset_rows) == 0:
            raise OSError("simulated upload disconnect")
        if "upload-422" in self.fail and len(self.asset_rows) == 0:
            return ga.Response(422, {}, b'{"message":"simulated same-name"}', req.url)
        fr._check_asset_name(name)
        aid = str(self._aid); self._aid += 1
        blob = req.body
        row = {"id": aid, "name": name, "state": "uploaded", "size": len(blob),
               "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
               "content_type": "application/octet-stream",
               "release-id": urllib.parse.urlsplit(req.url).path.split("/")[-2]}
        self.asset_rows.append(row)
        # WIRING-26 §4: the real 201 may omit `digest`; the adapter must prove
        # the byte identity with the ownership list and the single-asset GET.
        reply = {k: v for k, v in row.items() if k != "digest"}
        return ga.Response(201, {}, json.dumps(reply).encode(), req.url)
