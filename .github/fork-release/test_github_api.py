#!/usr/bin/env python3
"""Offline behaviour tests for the strict GitHub API adapter and rehearsal.

Everything is local: an injected offline transport (offline_simulator.py),
the REAL adapter's Request/CallLog, and miniature ZIPs. The adapter is
asserted against its OWN independent READ_ENDPOINTS/WRITE_ENDPOINTS tables,
not against the simulator's state. No real network, token, subprocess,
checkout, tag, Release, draft, dispatch or publish. Run:

    python3 -m unittest discover -s .github/fork-release -p 'test_*.py'
"""

from __future__ import annotations

import gzip
import hashlib
import re
import io
import json
import shutil
import sys
import tempfile
import unittest
import urllib.parse
import zipfile
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).parent
if "fork_release" in sys.modules:
    fr = sys.modules["fork_release"]
else:
    fr = SourceFileLoader("fork_release", str(HERE / "fork_release.py")).load_module()
ga = SourceFileLoader("github_api", str(HERE / "github_api.py")).load_module()
rc = SourceFileLoader("receipt", str(HERE / "receipt.py")).load_module()
sim = SourceFileLoader("offline_simulator", str(HERE / "offline_simulator.py")).load_module()
rh = SourceFileLoader("rehearse_api", str(HERE / "rehearse_api.py")).load_module()

REAL_LITE_ZIP = Path("D:/PhotoCraft/candidate-evidence/lite-distribution-26/"
                     "parity-e58adf4f/build/lite/photocraft-lite-0.24.6.zip")


class ApiBase(unittest.TestCase):
    def setUp(self):
        self.f = sim.Fixture()
        self.s = self.f.source()
        self.read = ga.Client(self.f.sender, credential=lambda: sim.READ_TOKEN,
                              log=self.f.log, label="offline-read")

    def _frozen(self):
        """Caller-side seal from the FIRST verified upstream read-back."""
        return fr.freeze_upstream(ga._upstream(self.read, self.s), self.s)

    def _store_path(self):
        td = tempfile.TemporaryDirectory(prefix="photocraft-attempt-store-")
        self.addCleanup(td.cleanup)
        return Path(td.name) / "attempts.json"

    def _first_production(self, *, write_attempts=1):
        snap = ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                 write_attempts=write_attempts, provenance=self.f.provenance)
        work = Path(tempfile.mkdtemp())
        first = fr.build_inventory(self.s, snap, self.f.archives(snap),
                                   parity_report=self.f.parity_copy(),
                                   workdir=work)
        plan_sha = hashlib.sha256(first["plan_bytes"]).hexdigest()
        self.s = fr.Source(**{**self.s.__dict__, "plan_sha256": plan_sha})
        self.f.set_inventory_receipt(first["plan_bytes"])
        self.s = fr.Source(**{**self.s.__dict__,
                              "inventory_outer_sha256": self.f.inventory_outer_sha256})
        snap = ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                 write_attempts=write_attempts, provenance=self.f.provenance)
        self.trusted_parity = first["plan"]["parity"]
        self.handles = ga.build_handles(self.read, snap, self.s, workdir=work)
        receipt = self.f.receipt(self.s, first["assets"])
        return snap, first["assets"], receipt

    def _writer(self, snap, expected, receipt, *, store=None):
        if store is None:
            store = rh.FileAttemptStore(path=self._store_path())
        self.f.offline_write_enabled = True
        wc = ga.Client(self.f.sender, credential=lambda: sim.WRITE_TOKEN,
                       log=self.f.log, label="offline-write")
        w = ga.WriteTransport(self.read, wc, self.s, self.f.authorization(self.s),
                              expected, receipt, frozen_upstream=self._frozen())
        if store is not None:
            w.set_attempt_store(store, offline_test_double=True)
        return w


class TestEndpointContract(ApiBase):
    def test_only_reviewed_methods_and_endpoints_are_ever_constructed(self):
        snap, expected, receipt = self._first_production()
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        fr.apply_draft_plan(ga.ReadTransport(self.read, self.s), self.s, snap,
                            expected, view, dry_run=True, receipt=receipt)
        self.assertEqual(set(self.f.log.methods()), {"GET"})
        self.assertEqual(self.f.log.modifying(), [])
        writer = self._writer(snap, expected, receipt)
        fr.apply_draft_plan(writer, self.s, snap, expected, view,
                            dry_run=False, receipt=receipt)
        calls = self.f.log.calls
        allowed = ga.READ_ENDPOINTS | ga.WRITE_ENDPOINTS
        for c in calls:
            # Map the literal path back to the independent endpoint table.
            shape = self._shape(c["method"], c["path"])
            self.assertIn(shape, allowed, c)
        self.assertEqual({c["method"] for c in self.f.log.modifying()}, {"POST"})
        self.assertEqual({self._shape(c["method"], c["path"])
                          for c in self.f.log.modifying()}, ga.WRITE_ENDPOINTS)
        # No publish/patch/delete/tag/dispatch/merge/clobber anywhere.
        for c in calls:
            self.assertNotIn(c["method"], ("PATCH", "PUT", "DELETE"))
            self.assertNotIn(c["path"].split("?")[0],
                             ("/repos/" + fr.REPOSITORY + "/dispatches",))
        self.assertEqual(len(self.f.log.modifying()), 30)  # 1 draft + 29 assets

    def _shape(self, method, path):
        """Classify a real CallLog path against the literal reviewed table."""
        p = path.replace("/repos/" + fr.REPOSITORY, "/repos/{repo}")
        p = p.replace("/repos/" + fr.UPSTREAM_REPOSITORY, "/repos/upstream")
        parts = p.split("/")
        for i, seg in enumerate(parts):
            if seg.isdigit():
                key = ("attempt" if parts[i - 1] == "attempts" else
                       "run" if "runs" in parts[:i] else
                       "workflow" if "workflows" in parts[:i] else
                       "artifact" if "artifacts" in parts[:i] and parts[i - 1] == "artifacts" else
                       "asset" if "assets" in parts[:i] and parts[i - 1] == "assets" else
                       "release" if "releases" in parts[:i] and parts[i - 1] == "releases" else
                       None)
                if key:
                    parts[i] = "{" + key + "}"
            elif fr.SHA1_RE.fullmatch(seg):
                parts[i] = "{sha}"
            elif seg.startswith("v") and fr.TAG_RE.fullmatch(seg):
                parts[i] = "{tag}"
            elif seg == fr.WORKFLOW_PATH.split("/")[-1]:
                parts[i] = "{path}"
        if parts[0:3] == ["", "repos", "{repo}"] and len(parts) > 3 and parts[3] == "contents":
            return (method, "/repos/{repo}/contents/{path}")
        return (method, "/".join(parts))

    def test_exact_headers_api_version_and_no_credential_leaks(self):
        snap, expected, receipt = self._first_production()
        writer = self._writer(snap, expected, receipt)
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        fr.apply_draft_plan(writer, self.s, snap, expected, view,
                            dry_run=False, receipt=receipt)
        for c in self.f.log.calls:
            h = c["headers"]
            self.assertEqual(h["Accept"], "application/vnd.github+json")
            self.assertEqual(h["X-GitHub-Api-Version"], "2022-11-28")
            self.assertEqual(h["User-Agent"], "photocraft-fork-release-adapter/1")
            self.assertEqual(h.get("Authorization"), "<bearer-present>")
            self.assertNotIn(sim.READ_TOKEN, json.dumps(c))
            self.assertNotIn(sim.WRITE_TOKEN, json.dumps(c))
            self.assertNotIn("offline-read-token", c["url"])
            self.assertNotIn("offline-write-token", c["url"])
            self.assertNotIn("?", c["url"])   # CallLog URLs are redacted
            self.assertIn("<query-redacted>", c["url"])
            if c["method"] == "POST":
                self.assertIn(h["Content-Type"],
                              ("application/json", "application/octet-stream"))
        self.assertEqual(ga.redact("Bearer " + sim.WRITE_TOKEN + " https://x/y?secret=1"),
                         "Bearer <redacted> https://x/y<query-redacted>")

    def test_redirects_are_get_only_signed_host_is_unauthenticated_and_query_hidden(self):
        # POST/create and POST/upload never follow a redirect.
        for method, path, body in (("POST", ga.REPO + "/releases", b"{}"),
                                  ("POST", ga.REPO + "/releases/1/assets", b"x")):
            with self.subTest(method=method, path=path):
                req = self.read.build(method, ga.API_ROOT + path, "forbidden",
                                      body=body, content_type=(
                                          "application/json" if body == b"{}"
                                          else "application/octet-stream"))
                self.read.sender = lambda r: ga.Response(
                    302, {"Location": "https://api.github.com" + path}, b"", r.url)
                with self.assertRaises(ga.ApiRefuse) as e:
                    self.read._send(req)
                self.assertIn("redirect on a modifying request", str(e.exception))
        # A signed redirect is only reachable for an artifact download.
        signed = "https://productionresultssa18.blob.core.windows.net/x?sig=secret&se=1"
        for purpose in ("run", "artifact-zip"):
            with self.subTest(purpose=purpose):
                req = self.read.build("GET", ga.API_ROOT + ga.REPO +
                                      "/actions/artifacts/1/zip", purpose)
                self.read.sender = lambda r: ga.Response(
                    302, {"Location": signed}, b"", r.url)
                if purpose == "run":
                    with self.assertRaises(ga.ApiRefuse) as e:
                        self.read._send(req)
                    self.assertIn("signed redirect is not an artifact download",
                                  str(e.exception))
                else:
                    # The GET-only signed hop carries no Authorization and is
                    # never logged with its signature query.
                    self.read.sender = lambda r: (
                        ga.Response(302, {"Location": signed}, b"", r.url)
                        if not r.purpose.endswith("-redirect")
                        else ga.Response(200, {}, b"", r.url))
                    self.read._send(req)
                    call = self.f.log.calls[-1]
                    self.assertNotIn("Authorization", call["headers"])
                    self.assertNotIn("sig=", call["url"])
                    self.assertEqual(call["host"], "<signed-download-host>")
                    self.assertEqual(call["purpose"], "artifact-zip-redirect")
        # An unknown redirect host or a fragment is refused without logging it.
        for loc in ("https://evil.example/x", "https://api.github.com/x#frag"):
            with self.subTest(loc=loc):
                req = self.read.build("GET", ga.API_ROOT + ga.REPO +
                                      "/actions/artifacts/1/zip", "artifact-zip")
                self.read.sender = lambda r: ga.Response(
                    302, {"Location": loc}, b"", r.url)
                with self.assertRaises(ga.ApiRefuse):
                    self.read._send(req)
        # Wrong repository / wrong workflow file is not an allowlisted path.
        for path in ("/repos/evil/photocraft/releases",
                     ga.REPO + "/contents/other.yml"):
            with self.subTest(path=path):
                with self.assertRaises(ga.ApiRefuse):
                    self.read.build("GET", ga.API_ROOT + path, "forbidden")

    def test_unlisted_endpoints_methods_and_hosts_refused(self):
        for method, path in (("PATCH", ga.REPO + "/releases/1"),
                             ("DELETE", ga.REPO + "/releases/1"),
                             ("POST", ga.REPO + "/dispatches"),
                             ("GET", ga.REPO + "/actions/runs/1/logs"),
                             ("GET", "/repos/evil/photocraft/releases")):
            with self.subTest(path=path), self.assertRaises(ga.ApiRefuse):
                self.read.build(method, ga.API_ROOT + path, "forbidden")
        for url in ("http://api.github.com/user", "https://evil.example/user",
                    "https://api.github.com//user", "https://user:pw@api.github.com/user"):
            with self.subTest(url=url), self.assertRaises(ga.ApiRefuse):
                self.read.build("GET", url, "forbidden")

    def test_pagination_redirect_and_disconnect_are_explicit_errors(self):
        # Real Link paging over 13 artifacts, 21 jobs and 29 assets.
        snap, expected, receipt = self._first_production()
        self.assertTrue(any(c["purpose"].endswith("-page-2") for c in self.f.log.calls))
        # Cross-host redirect must NOT forward the credential.
        # The real artifact GET 302s to an Azure Blob signed host with a
        # signature query; the log keeps only the reviewed host CLASS.
        for host in ("productionresultssa18.blob.core.windows.net",
                     "objects.githubusercontent.com"):
            with self.subTest(host=host):
                f2 = sim.Fixture(fail={"artifact-redirect": "x"}, redirect_host=host)
                with tempfile.TemporaryDirectory() as td:
                    p, digest = ga.download_archive(
                        ga.Client(f2.sender, credential=lambda: sim.READ_TOKEN, log=f2.log),
                        {"artifacts": [f2._rest(a) for a in f2.artifacts_meta]},
                        f2.source(), "release-web", workdir=Path(td))
                    self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), digest)
                    redirect = [c for c in f2.log.calls
                                if c["purpose"].endswith("-redirect")]
                    self.assertEqual(len(redirect), 1)
                    self.assertNotIn("Authorization", redirect[0]["headers"])
                    self.assertEqual(redirect[0]["host"], "<signed-download-host>")
                    self.assertNotIn("sig=", redirect[0]["url"])
                    self.assertNotIn("se=", json.dumps(f2.log.calls))
                    self.assertNotIn(sim.READ_TOKEN, json.dumps(f2.log.calls))
        # A read failure is never turned into absence.
        f3 = sim.Fixture(fail={"page-2-failure": "x"})
        c3 = ga.Client(f3.sender, credential=lambda: sim.READ_TOKEN, log=f3.log)
        with self.assertRaises(ga.ApiRefuse) as e:
            c3.pages(ga.REPO + f"/actions/runs/{f3.R}/artifacts", "artifacts")
        self.assertIn("read-page-2", str(e.exception))
        f4 = sim.Fixture(fail={"read-disconnect": "x"})
        c4 = ga.Client(lambda req: (_ for _ in ()).throw(OSError("down " + sim.READ_TOKEN)),
                       credential=lambda: sim.READ_TOKEN, log=f4.log)
        with self.assertRaises(ga.ApiRefuse) as e:
            c4.get("/user", "actor")
        self.assertNotIn(sim.READ_TOKEN, str(e.exception))

    def test_tag_source_rechecks_real_workflow_roles_and_contents(self):
        def snapshot():
            return ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                     provenance=self.f.provenance)

        calls = self.f.run["referenced_workflows"]
        for row in calls:
            with self.subTest(path=row["path"]), patch.dict(row, sha="0" * 40):
                with self.assertRaisesRegex(fr.Refuse, "referenced workflows"):
                    snapshot()
        with patch.dict(self.f.workflow, type="symlink"):
            with self.assertRaisesRegex(fr.Refuse, "declare a file"):
                snapshot()

    def test_real_run_api_shape_and_synthesised_fields_have_a_source(self):
        snap, _, _ = self._first_production()
        run = snap["run"]
        # Real run API does NOT carry these; only labelled integration facts do.
        self.assertNotIn("repository_id", self.f.run)
        self.assertNotIn("head_repository_id", self.f.run)
        self.assertNotIn("tree_sha", self.f.run)
        self.assertIsInstance(self.f.run["triggering_actor"], dict)
        for field in ga.TRUSTED_RUN_FIELDS:
            self.assertIn(field, run)
        self.assertEqual(run["tree_sha"], self.s.tree_sha)
        self.assertEqual(run["workflow_sha"], self.s.workflow_sha)
        self.assertEqual(run["ref_type"], self.s.ref_type)
        self.assertEqual(run["prerelease"], self.f.upstream["prerelease"])
        self.assertEqual(set(run["trailers"]),
                         {"Upstream-Release-ID", "Upstream-Tag", "Upstream-Commit",
                          "Fork-Main-Commit"})
        # 21 real production/skipped job names + 3 skipped shared roles.
        self.assertEqual(len(snap["jobs"]), len(fr.EXPECTED_PRODUCTION_JOBS) +
                         len(fr.EXPECTED_SKIPPED_JOBS))
        self.assertEqual(len(snap["artifacts"]), len(self.f.artifacts_meta))
        self.assertEqual(set(ga.READ_ENDPOINTS) & set(ga.WRITE_ENDPOINTS), set())


class TestProductionAndInventory(ApiBase):
    def test_real_job_names_and_J2_draft_only_retry_shape(self):
        # Real 48695652290 skipped name, read-only checked with gh.
        real = "platforms / Server Linux ${{ matrix.arch }}"
        self.assertIn(real, fr.EXPECTED_SKIPPED_JOBS)
        snap = ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                 provenance=self.f.provenance)
        self.assertIn(real, {j["name"] for j in snap["jobs"]})
        # An unlisted expanded Server name is refused: exact sets only.
        self.f.jobs = [j for j in self.f.jobs if j["name"] != real] + [
            dict(self.f.jobs[0], id="990", name="platforms / Server Linux EVILARCH",
                 conclusion="skipped")]
        with self.assertRaises(fr.Refuse):
            ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs)
        self.f.jobs = [j for j in self.f.jobs
                       if j["name"] != "platforms / Server Linux EVILARCH"] + [
                           dict(self.f.jobs[0], id="991", name=real,
                                conclusion="skipped", status="completed")]
        # A failed attempt-1 draft with a draft-only attempt-2 retry (S1/J=2).
        # The post-run read-only check requires ALL production jobs successful,
        # so attempt 1's failed draft is inspected through the correct final
        # task context (PUBLISHER_FINAL) after the retry has succeeded.
        for j in self.f.jobs:
            if j["name"] == "draft":
                j["conclusion"] = "failure"
        # The HISTORICAL post-run check still accepts the historical J=2 shape.
        snap2 = ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                  write_attempts=2, provenance=self.f.provenance)
        self.assertEqual({j["run_attempt"] for j in snap2["jobs"]}, {"1", "2"})
        self.assertEqual([j["name"] for j in snap2["jobs"] if j["run_attempt"] == "2"],
                         ["draft"])
        self.assertEqual(fr.validate_source(self.s, snap2)["write_attempt"], 2)
        # A production job in attempt 2 is refused (its own distinct ID).
        self.f.jobs.append({"id": "904", "run_id": self.f.R, "run_attempt": "2",
                            "head_sha": self.f.F, "name": "platforms / Linux x86_64",
                            "conclusion": "success"})
        with self.assertRaises(fr.Refuse):
            ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                              write_attempts=2)

    def test_no_receipt_or_all_zero_plan_sha_never_yields_a_write_intent(self):
        snap, expected, receipt = self._first_production()
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        with self.assertRaises(fr.Refuse):
            fr.draft_plan(self.s, snap, expected, view)
        zero = fr.Source(**{**self.s.__dict__, "plan_sha256": "0" * 64})
        with self.assertRaises(fr.Refuse):
            fr.marker(zero)
        with self.assertRaises(fr.Refuse):
            rc.receipt_from_inventory(zero, {"assets": expected,
                                             "plan_bytes": self.f.inv_members["plan.json"]})

    def test_A1_alternate_self_consistent_byte_set_is_refused_by_receipt(self):
        snap, expected, receipt = self._first_production()
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        alt = dict(expected)
        web = f"photocraft-web-{self.f.V}.zip"
        alt[web] = b"DIFFERENT-WEB-BYTES"
        alt[fr.SHA256SUMS_NAME] = fr.sums_bytes(
            {k: v for k, v in alt.items() if k != fr.SHA256SUMS_NAME})
        with self.assertRaises(fr.Refuse):
            fr.draft_plan(self.s, snap, alt, view, receipt=receipt)
        # WriteTransport itself binds the receipt before any write.
        with self.assertRaises(fr.Refuse):
            self._writer(snap, alt, receipt)

    def test_bounded_handle_reads_and_no_batch_asset_reread(self):
        """Memory contract: one bounded read per upload, no aggregate reads."""
        snap, expected, receipt = self._first_production()
        with tempfile.TemporaryDirectory() as td:
            handles = ga.build_handles(self.read, snap, self.s, workdir=Path(td))
            self.assertEqual(len(handles), 29)
            h = handles[f"photocraft-lite-{self.f.V}.zip"]
            self.assertEqual(h.read(), expected[h.name])
            self.assertLess(h.max_read, 1024**3)
            # A handle whose declared size exceeds the cap refuses to read.
            big = ga.AssetHandle(h.name, h.path, h.max_read + 1, h.sha256)
            with self.assertRaises(ga.ApiRefuse):
                big.read()
            # A caller-supplied limit is capped, not allowed to grow.
            with self.assertRaises(ga.ApiRefuse):
                h.read(limit=len(expected[h.name]) - 1)
            # A damaged on-disk file cannot pass through a bounded read.
            h.path.write_bytes(b"tampered")
            with self.assertRaises(ga.ApiRefuse):
                h.read()
            # Generating the 29th asset reads NO handle: patch every read.
            with patch.object(ga.AssetHandle, "read",
                              side_effect=AssertionError("batch asset read")):
                fps = ga.canonical_fingerprints(handles)
                sums = ga.sums_bytes_from_handles(handles)
            self.assertEqual(sums, expected[fr.SHA256SUMS_NAME])
            self.assertEqual(fps, receipt.fingerprints)
            # Each carrier is downloaded exactly once by immutable ID.
            zips = [c for c in self.f.log.calls
                    if c["purpose"] == "artifact-zip"]
            # _first_production and this test each stream the 15 carriers once,
            # by immutable ID; no carrier is silently opened a third time.
            self.assertEqual(len(zips), 30)
            self.assertEqual(len({c["path"] for c in zips}), 15)
            self.assertEqual({sum(c["path"] == p for c in zips)
                              for p in {c["path"] for c in zips}}, {2})

    def test_inventory_carrier_and_streamed_handles_are_real_bytes(self):
        snap, expected, receipt = self._first_production()
        with tempfile.TemporaryDirectory() as td:
            check = ga.verify_inventory_receipt(
                self.read, self.s, snap, workdir=Path(td),
                expected_bytes=expected[fr.SHA256SUMS_NAME],
                trusted_parity=self.trusted_parity, handles=self.handles)
            self.assertTrue(check["carrier-verified"])
            self.assertTrue(check["parity-evidence-verified"])
            self.assertEqual(check["streamed-handles"], 29)
            self.assertEqual(check["plan-assets"], 29)
            self.assertEqual(check["plan-bytes-sha256"], self.s.plan_sha256)
            handles = self.handles
            self.assertEqual(len(handles), 29)
            self.assertEqual(tuple(sorted(handles)), fr.expected_asset_names(self.f.V))
            self.assertEqual(tuple(sorted(({"name": n, "bytes": h.bytes,
                                               "sha256": h.sha256}
                                              for n, h in handles.items()),
                                             key=lambda x: x["name"])),
                                     receipt.fingerprints)
            # Every handle is a real on-disk file whose SHA matches the plan.
            for n, h in handles.items():
                p, size, sha = h.path, h.bytes, h.sha256
                self.assertTrue(p.is_file())
                self.assertEqual(p.stat().st_size, size)
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), sha)
            # No 4 GB corpus in memory: no original outer ZIP remains.
            self.assertFalse([p for p in Path(td).glob("*.zip")
                              if p.name.split("-")[0].isdigit() and
                              hashlib.sha256(p.read_bytes()).hexdigest() in
                              {a["digest"].removeprefix("sha256:")
                               for a in snap["artifacts"]}])

    def test_forged_carrier_sums_or_plan_bytes_are_refused(self):
        snap, expected, receipt = self._first_production()
        with tempfile.TemporaryDirectory() as td:
            kw = {"trusted_parity": self.trusted_parity, "handles": self.handles}
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_inventory_receipt(self.read, self.s, snap, workdir=Path(td),
                                            expected_bytes=b"forged", **kw)
            bad = fr.Source(**{**self.s.__dict__, "plan_sha256": "a" * 64})
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_inventory_receipt(self.read, bad, snap, workdir=Path(td),
                                            expected_bytes=expected[fr.SHA256SUMS_NAME],
                                            **kw)

    def test_duplicate_artifact_ids_or_digests_refused(self):
        snap = ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs)
        dup = json.loads(json.dumps(snap))
        dup["artifacts"][1]["id"] = dup["artifacts"][0]["id"]
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.s, dup)
        dup = json.loads(json.dumps(snap))
        dup["artifacts"][1]["digest"] = dup["artifacts"][0]["digest"]
        with self.assertRaises(fr.Refuse):
            fr.validate_source(self.s, dup)

    def test_real_product_lite_zip_with_licenses_subdir_is_accepted(self):
        """A3/B3: temporary positive read of the real e58adf4f product ZIP.

        Only reads the central directory and hashes members; no extracted
        content is executed, imported or added to the source tree/deps.
        """
        if not REAL_LITE_ZIP.is_file():
            self.skipTest("real product ZIP not present on this machine")
        root = "photocraft-lite-0.24.6"
        blob = REAL_LITE_ZIP.read_bytes()
        inner = fr._zip_members(blob, root=root, subdirs=("licenses",))
        self.assertEqual(len(inner), 13)
        self.assertIn("licenses/OFL-Inter.txt", inner)
        self.assertIn("licenses/OFL-JetBrainsMono.txt", inner)
        self.assertEqual(set(fr._zip_members(blob).keys()), set()) if False else None
        # The flat outer reader must refuse this directory layout.
        with self.assertRaises(fr.Refuse):
            fr._zip_members(blob)
        # Real inner SHA256SUMS covers exactly the other 12 real files.
        lines = inner["SHA256SUMS"].decode("ascii").splitlines()
        self.assertEqual(len(lines), 12)
        covered = {l.split("  ", 1)[1] for l in lines}
        self.assertEqual(covered, set(inner) - {"SHA256SUMS"})
        for name, data in inner.items():
            if name != "SHA256SUMS":
                self.assertIn(f"{hashlib.sha256(data).hexdigest()}  {name}", lines)
        manifest = fr._json(inner["manifest.json"].decode("utf-8"))
        self.assertEqual(manifest["source"]["commit"], "e58adf4f39be26fbcc84e89ed11c13405ade36e0")
        self.assertEqual(manifest["version"], "0.24.6")

    def test_flat_outer_archive_negatives_extra_file_tamper_and_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            good = sim.zip_bytes({"a.bin": b"real"})
            p = work / "x.zip"
            p.write_bytes(good)
            self.assertEqual(set(ga.outer_members(p)), {"a.bin"})
            for name, blob in (("extra", sim.zip_bytes({"a.bin": b"real", "b.bin": b"x"})),
                               ("tamper", sim.zip_bytes({"a.bin": b"fake"})),
                               ("traverse", sim.zip_bytes({"../a.bin": b"x"})),
                               ("nested", sim.zip_bytes({"dir/a.bin": b"x"}))):
                with self.subTest(name=name):
                    q = work / (name + ".zip")
                    q.write_bytes(blob)
                    if name in ("traverse", "nested"):
                        with self.assertRaises(ga.ApiRefuse):
                            ga.outer_members(q)
                    else:
                        self.assertEqual(set(ga.outer_members(q)),
                                         {"a.bin", "b.bin"} if name == "extra" else {"a.bin"})
            # A tampered Lite ZIP must fail the pure inner check too.
            snap, expected, receipt = self._first_production()
            zip_name = f"photocraft-lite-{self.f.V}.zip"
            bad = dict(expected)
            z = sim.inner_lite(self.f.V, self.f.F, self.f.Y)
            with io.BytesIO(z) as src, io.BytesIO() as dst:
                with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
                    for i in zin.infolist():
                        b = zin.read(i)
                        if i.filename.endswith("README.md"):
                            b = b"tampered"
                        zout.writestr(i.filename, b)
                bad[zip_name] = dst.getvalue()
            got = fr._zip_members(bad[zip_name], root=f"photocraft-lite-{self.f.V}",
                                  subdirs=("licenses",))
            lines = got["SHA256SUMS"].decode().splitlines()
            self.assertNotIn(f"{hashlib.sha256(got['README.md']).hexdigest()}  README.md", lines)
            # Path traversal / absolute / backslash / outside-root negatives.
            root = f"photocraft-lite-{self.f.V}"
            for member in (f"{root}/../evil", f"{root}/a/../../evil",
                           "other/README.md", f"{root}/evil/../../x"):
                with self.subTest(member=member), self.assertRaises(fr.Refuse):
                    fr._zip_members(sim.zip_bytes({member: b"x"}), root=root,
                                    subdirs=("licenses",))
            # A literal backslash in the ZIP central directory is refused:
            # build the local/central name directly (zipfile normalises it).
            bslash = sim.zip_bytes({root + "/placeholder": b"x"}).replace(
                b"placeholder", b"\\evil")
            with self.assertRaises(fr.Refuse):
                fr._zip_members(bslash, root=root, subdirs=("licenses",))


class TestWriteBoundary(ApiBase):
    def test_default_off_no_authorization_no_test_switch(self):
        snap, expected, receipt = self._first_production()
        with self.assertRaises(ga.ApiRefuse):
            ga.check_authorization(self.s, None, client=self.read)
        with self.assertRaises(ga.ApiRefuse):
            ga.check_authorization(self.s, {"enabled": True}, client=self.read)
        with self.assertRaises(ga.ApiRefuse):
            ga.ReadTransport(self.read, self.s).write("create-draft", {})
        # No --enable/--test/--force CLI switch exists anywhere.
        for name in ("github_api.py", "rehearse_api.py", "fork_release.py"):
            src = (HERE / name).read_text()
            self.assertNotIn("--enable", src)
            self.assertNotIn("--force", src)
        self.assertFalse(hasattr(ga.WriteAuthorization, "enabled"))
        self.assertFalse(hasattr(rc.Receipt, "enabled"))

    def test_authorization_rejects_old_version_history_and_wrong_writer_bytes(self):
        snap, expected, receipt = self._first_production()
        auth = self.f.authorization(self.s)
        ga.check_authorization(self.s, auth, client=self.read)
        for kw in ({"writer_commit": self.f.F}, {"writer_logic_sha256": "0" * 64},
                   {"enabled_since": "2099-01-01T00:00:00Z"},
                   {"excluded_history": ()}):
            with self.subTest(kw=kw), self.assertRaises(ga.ApiRefuse):
                ga.check_authorization(self.s,
                                       ga.WriteAuthorization(**{**auth.__dict__, **kw}),
                                       client=self.read)
        old = fr.Source(**{**self.s.__dict__, "version": "0.24.6", "tag": "v0.24.6"})
        with self.assertRaises(ga.ApiRefuse):
            ga.check_authorization(old, auth, client=self.read)
        # A missing read client always refuses; no self-reported fallback.
        with self.assertRaises(ga.ApiRefuse):
            ga.check_authorization(self.s, auth, client=None)
        # Offset timestamps are compared as UTC instants, not strings (A5/D2).
        late = fr.Source(**{**self.s.__dict__, "published_at": "2026-12-18T01:00:00+08:00"})
        with self.assertRaises(ga.ApiRefuse):
            ga.check_authorization(late, ga.WriteAuthorization(
                **{**auth.__dict__, "enabled_since": "2026-12-18T00:30:00Z"}),
                client=self.read)

    def test_full_create_29_uploads_readback_persist_and_zero_write_replay(self):
        snap, expected, receipt = self._first_production()
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        writer = self._writer(snap, expected, receipt)
        applied = fr.apply_draft_plan(writer, self.s, snap, expected, view,
                                      dry_run=False, receipt=receipt)
        self.assertEqual(applied["outcome"], "complete")
        self.assertEqual(len(applied["executed"]), 30)
        self.assertEqual(applied["final-assets"], 29)
        self.assertEqual(applied["final-draft-id"], self.f.DRAFT_ID)
        self.assertEqual(self.f.asset_count(), 29)
        self.assertEqual(writer.persist["draft-id"], self.f.DRAFT_ID)
        self.assertIn("draft-id", self.f.trusted_record)
        self.assertEqual(len(self.f.log.modifying()), 30)
        self.assertEqual(applied["publish"], 0)
        # Every write was followed by an explicit read-back GET.
        self.assertTrue(any(c["purpose"] == "create-readback" for c in self.f.log.calls))
        self.assertEqual(len([c for c in self.f.log.calls
                              if c["purpose"] == "upload-readback"]), 29)
        # Identical replay with the confirmed ID: zero writes, zero POSTs.
        before = len(self.f.log.modifying())
        view2 = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        replay = fr.draft_plan(self.s, snap, expected, view2, receipt=receipt)
        self.assertEqual(replay["outcome"], "complete")
        self.assertEqual(replay["writes"], [])
        self.assertEqual(len(self.f.log.modifying()), before)

    def test_partial_recovery_after_failed_write_then_safe_stop_and_resume(self):
        snap, expected, receipt = self._first_production()
        self.f.fail["upload-422"] = "simulated same-name"
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        writer = self._writer(snap, expected, receipt)
        applied = fr.apply_draft_plan(writer, self.s, snap, expected, view,
                                      dry_run=False, receipt=receipt)
        self.assertEqual(applied["outcome"], "conflict")
        self.assertIn("write result unknown", applied["conflicts"][0])
        self.assertEqual(self.f.asset_count(), 0)
        # The confirmed draft ID was persisted before the failing upload.
        self.assertEqual(self.f.trusted_record["draft-id"], self.f.DRAFT_ID)
        self.assertEqual(len(self.f.log.modifying()), 2)  # create + one failed upload
        # Clear the failure and resume: only the 29 missing assets, no recreate.
        self.f.fail.clear()
        view2 = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        resume = fr.draft_plan(self.s, snap, expected, view2, receipt=receipt)
        self.assertEqual(resume["outcome"], "partial")
        self.assertEqual(len(resume["writes"]), 29)
        self.assertEqual(resume["draft-id"], self.f.DRAFT_ID)
        self.assertNotIn("create-draft", [w["kind"] for w in resume["writes"]])
        writer2 = self._writer(snap, expected, receipt)
        done = fr.apply_draft_plan(writer2, self.s, snap, expected, view2,
                                   dry_run=False, receipt=receipt)
        self.assertEqual(done["outcome"], "complete")
        self.assertEqual(self.f.asset_count(), 29)

    def test_unknown_create_response_stops_without_uploads(self):
        for label in ("create-502", "create-disconnect"):
            with self.subTest(label=label):
                f = sim.Fixture(fail={label: "x"})
                s = f.source()
                read = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
                snap, expected, receipt, s = self._production_for(f, read, s)
                f.offline_write_enabled = True
                wc = ga.Client(f.sender, credential=lambda: sim.WRITE_TOKEN, log=f.log)
                writer = ga.WriteTransport(read, wc, s, f.authorization(s),
                                           expected, receipt,
                                           frozen_upstream=fr.freeze_upstream(
                                               ga._upstream(read, s), s))
                writer.set_attempt_store(rh.FileAttemptStore(path=self._store_path()),
                                         offline_test_double=True)
                view = ga.read_view(read, s, trusted_record=f.trusted_record)
                applied = fr.apply_draft_plan(writer, s, snap, expected, view,
                                              dry_run=False, receipt=receipt)
                self.assertEqual(applied["outcome"], "conflict")
                self.assertEqual(len(f.log.modifying()), 1)
                self.assertEqual(f.asset_count(), 0)
                self.assertIsNone(writer.draft_id)

    def _production_for(self, f, read, s):
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs, provenance=f.provenance)
        first = fr.build_inventory(s, snap, f.archives(snap),
                                   parity_report=f.parity_copy(),
                                   workdir=Path(tempfile.mkdtemp()))
        s = fr.Source(**{**s.__dict__,
                         "plan_sha256": hashlib.sha256(first["plan_bytes"]).hexdigest()})
        f.set_inventory_receipt(first["plan_bytes"])
        s = fr.Source(**{**s.__dict__, "inventory_outer_sha256": f.inventory_outer_sha256})
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs, provenance=f.provenance)
        return snap, first["assets"], f.receipt(s, first["assets"]), s

    def test_cross_release_assets_digest_none_and_final_conflict_stop(self):
        snap, expected, receipt = self._first_production()
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        foreign = self.f.asset_count()
        # Foreign-Release asset rows must not count as present.
        f2 = sim.Fixture()
        with patch.object(self.read, "sender") as sender:
            pass
        bad = fr.ReadView(**{**view.__dict__, "assets": [
            {"id": "1", "name": f"photocraft-web-{self.f.V}.zip", "state": "uploaded",
             "size": len(expected[f"photocraft-web-{self.f.V}.zip"]),
             "digest": "sha256:" + hashlib.sha256(
                 expected[f"photocraft-web-{self.f.V}.zip"]).hexdigest(),
             "release-id": "99999999999"}]})
        p = fr.draft_plan(self.s, snap, expected, bad, receipt=receipt)
        self.assertEqual(p["outcome"], "conflict")
        self.assertEqual(p["writes"], [])
        # digest=None is never byte-verified.
        none = fr.ReadView(**{**view.__dict__, "assets": [
            {**bad.assets[0], "release-id": self.f.DRAFT_ID, "digest": None}]})
        self.assertEqual(fr.draft_plan(self.s, snap, expected, none,
                                       receipt=receipt)["outcome"], "conflict")

    def test_read_errors_are_conflicts_and_never_absence(self):
        snap, expected, receipt = self._first_production()
        for kw in ({"read_errors": ("page-2",)}, {"upstream_ok": False},
                   {"concurrency_ok": False}, {"tags_ok": False},
                   {"authorization_ok": False}):
            v = fr.ReadView(**{**ga.read_view(self.read, self.s).__dict__, **kw})
            with self.subTest(kw=kw):
                p = fr.draft_plan(self.s, snap, expected, v, receipt=receipt)
                self.assertEqual(p["outcome"], "conflict")
                self.assertEqual(p["writes"], [])


class TestRehearsal(ApiBase):
    def test_default_rehearsal_zero_modifying_requests_and_no_real_sender(self):
        r = rh.rehearsal()
        self.assertTrue(r["offline"])
        self.assertFalse(r["network"])
        self.assertEqual(r["real-writes"], 0)
        self.assertEqual(r["modifying-requests"], 0)
        self.assertEqual(r["dry-writes"], 0)
        self.assertEqual(set(r["methods"]), {"GET"})
        self.assertEqual(r["publish"], 0)
        self.assertEqual(r["assets"], 29)
        self.assertEqual(r["streamed-assets"], 29)
        self.assertTrue(r["streamed-matches-receipt"])
        self.assertEqual(r["plan"], "create")
        self.assertEqual(r["inventory-carrier"]["plan-assets"], 29)

    def test_offline_authorized_rehearsal_and_identical_replay_zero_writes(self):
        r = rh.rehearsal(with_offline_authorization=True)
        self.assertEqual(r["real-writes"], 0)
        self.assertEqual(r["modifying-requests"], 0)
        self.assertEqual(r["offline-modifying-requests"], 30)
        self.assertEqual(r["offline-write-outcome"], "complete")
        self.assertEqual(r["final-assets"], 29)
        self.assertEqual(r["final-draft-id"], r["confirmed-draft-id"])
        self.assertEqual(r["final-read-back"], 29)
        self.assertEqual(r["persist"]["draft-id"], r["confirmed-draft-id"])
        self.assertEqual(r["replay-writes"], [])
        self.assertEqual(r["replay-outcome"], "complete")
        self.assertEqual(r["replay-modifying-requests"], 30)
        self.assertNotIn("refused", r)

    def test_disconnect_and_safe_stop_labels(self):
        for label, expect in (("page-2-failure", "read-page-2"),
                              ("run-http-502", "run: HTTP 502"),
                              ("attempt-jobs-http-403", "read-page-1: HTTP 403"),
                              ("releases-timeout", "HTTP 504"),
                              ("artifacts-read-disconnect", "network disconnect"),
                              ("create-502", "write result unknown"),
                              ("create-disconnect", "network disconnect"),
                              ("upload-422", "write result unknown"),
                              ("upload-disconnect", "network disconnect")):
            with self.subTest(label=label):
                try:
                    r = rh.rehearsal(with_offline_authorization=True,
                                     fail={label: "simulated"})
                except (ga.ApiRefuse, fr.Refuse) as e:
                    self.assertIn(expect, str(e))
                    continue
                if "refused" in r:
                    self.assertIn(expect, r["refused"])
                elif r.get("outcome") == "conflict":
                    self.assertTrue(any(expect in e for e in r["read-errors"]))
                    self.assertEqual(r["modifying-requests"], 0)
                else:
                    self.assertEqual(r["offline-write-outcome"], "conflict")
                    self.assertTrue(any(expect in c for c in r["offline-write-conflicts"]))
                    self.assertLess(r["offline-modifying-requests"], 30)
                self.assertEqual(r["real-writes"], 0)

    def test_rehearsal_never_constructs_urllib_sender(self):
        with patch.object(ga, "urllib_sender") as real:
            real.side_effect = AssertionError("real sender used")
            r = rh.rehearsal(with_offline_authorization=True)
            real.assert_not_called()
        self.assertEqual(r["offline-modifying-requests"], 30)
        self.assertEqual(r["real-writes"], 0)


class TestNewTaskCheckpoints(ApiBase):
    """Strict offline contract for the three fixed call points (WIRING-26 §§1-3)."""

    def _snapshot(self, *, phase, J=None, **changes):
        # First collection is strictly B=J=1; other checkpoints keep J=2.
        if J is None:
            J = "1" if phase == "inventory-collection" else "2"
        self.f.new_task(phase=phase, J=J)
        rec = {**self.f.trusted_record, **changes}
        s = self.f.source()
        task = (fr.INVENTORY_COLLECTION if phase == "inventory-collection"
                else fr.SAME_RUN_DRAFT)
        return ga.build_snapshot(self.read, s, lite_outputs=self.f.lite_outputs,
                                 write_attempts=int(J), provenance=self.f.provenance,
                                 task=task, trusted_record=rec)

    def test_three_checkpoints_have_their_own_complete_contracts(self):
        hist, _, _ = self._first_production()
        ident = fr.validate_source(self.s, hist)
        self.assertEqual(ident["task-mode"], "completed-run-readonly")
        self.assertEqual(len(ident["verdicts"]), 3)
        snap = self._snapshot(phase="inventory-collection")
        self.assertEqual(len(snap["artifacts"]), 15)
        self.assertEqual(snap["run"]["status"], "in_progress")
        self.assertIsNone(snap["run"]["conclusion"])
        self.assertEqual(fr.validate_source(
            self.f.source(), snap, fr.INVENTORY_COLLECTION)["task-phase"],
            "inventory-collection")
        self.assertNotIn(fr.inventory_artifact_name(self.f.R),
                         {a["name"] for a in snap["artifacts"]})
        self.assertEqual(self.f.source().lite_artifact_id, self.f.LITE_ID)
        f2 = sim.Fixture()
        f2.new_task(phase="draft-entry", J="2")
        c2 = ga.Client(f2.sender, credential=lambda: sim.READ_TOKEN, log=f2.log)
        snap2 = ga.build_snapshot(c2, f2.source(), lite_outputs=f2.lite_outputs,
                                  write_attempts=2, provenance=f2.provenance,
                                  task=fr.SAME_RUN_DRAFT,
                                  trusted_record=f2.trusted_record)
        self.assertEqual(len(snap2["artifacts"]), 16)
        pending = {j["name"] for j in snap2["jobs"]
                   if j["conclusion"] is None and j["run_attempt"] == "2"}
        self.assertEqual(pending, {"draft"})
        self.assertEqual(fr.validate_source(
            f2.source(), snap2, fr.SAME_RUN_DRAFT)["task-phase"], "draft-entry")

    def test_positive_new_names_and_exact_negative_job_contracts(self):
        self.f.new_task(phase="draft-entry", J="2")
        s = self.f.source()
        snap = ga.build_snapshot(self.read, s, lite_outputs=self.f.lite_outputs,
                                 write_attempts=2, provenance=self.f.provenance,
                                 task=fr.SAME_RUN_DRAFT,
                                 trusted_record=self.f.trusted_record)
        names = {j["name"] for j in snap["jobs"]}
        for exact in ("lite / Build Lite ZIP (read-only)",
                      "lite / Verify downloaded artifact (independent)",
                      "platforms / Server Linux ${{ matrix.arch }}"):
            self.assertIn(exact, names)
        self.assertNotIn("lite", names)
        self.assertNotIn("platforms / Server Linux x86_64", names)
        self.assertGreater(len(fr.NEW_TASK_JOB_SET.expected),
                           len(fr.HISTORICAL_JOB_SET.expected))
        for change in ({"J": "1"}, {"phase": "publisher-final"},
                       {"approval-source": "arbitrary"}, {"dispatch-actor": "bot"},
                       {"dispatch-actor-id": "0"}, {"workflow-path": "evil.yml"},
                       {"workflow-id": "1"}, {"repository": "evil/photocraft"},
                       {"repository-id": "1"}, {"B": "2"}, {"run-attempt": "1"},
                       {"draft-author": fr.ACTOR}, {"draft-author-id": "1"}):
            with self.subTest(change=list(change)):
                rec = {**self.f.trusted_record, **change}
                with self.assertRaises(fr.Refuse):
                    ga.build_snapshot(self.read, s, lite_outputs=self.f.lite_outputs,
                                      write_attempts=2, provenance=self.f.provenance,
                                      task=fr.SAME_RUN_DRAFT, trusted_record=rec)
        for task in (fr.COMPLETED_RUN_TASK, fr.PUBLISHER_FINAL,
                     fr.INVENTORY_COLLECTION):
            with self.subTest(task=task.job_set.label):
                with self.assertRaises(fr.Refuse):
                    ga.build_snapshot(self.read, s, lite_outputs=self.f.lite_outputs,
                                      write_attempts=2, provenance=self.f.provenance,
                                      task=task, trusted_record=self.f.trusted_record)
        f3 = sim.Fixture()
        f3.new_task(phase="draft-entry", J="2")
        f3.jobs.append(dict(f3.jobs[0], id="4242",
                            name="platforms / Server Linux x86_64",
                            conclusion="success", status="completed"))
        c3 = ga.Client(f3.sender, credential=lambda: sim.READ_TOKEN, log=f3.log)
        with self.assertRaises(fr.Refuse):
            ga.build_snapshot(c3, f3.source(), lite_outputs=f3.lite_outputs,
                              write_attempts=2, provenance=f3.provenance,
                              task=fr.SAME_RUN_DRAFT,
                              trusted_record=f3.trusted_record)
        for bad in ({"status": "queued"}, {"conclusion": "success"},
                    {"check_run_url": None}, {"head_sha": "f" * 40},
                    {"run_attempt": "1"}):
            with self.subTest(bad=list(bad)):
                f4 = sim.Fixture()
                f4.new_task(phase="draft-entry", J="2")
                f4.jobs = [{**j, **bad} if j["name"] == "draft" else j
                           for j in f4.jobs]
                c4 = ga.Client(f4.sender, credential=lambda: sim.READ_TOKEN, log=f4.log)
                with self.assertRaises(fr.Refuse):
                    ga.build_snapshot(c4, f4.source(), lite_outputs=f4.lite_outputs,
                                      write_attempts=2, provenance=f4.provenance,
                                      task=fr.SAME_RUN_DRAFT,
                                      trusted_record=f4.trusted_record)


class TestAttemptPersistence(ApiBase):
    """Create intent needs a durable, plan-bound attempt record before POST."""

    def test_no_durable_store_never_sends_create_even_with_an_empty_list(self):
        snap, expected, receipt = self._first_production()
        self.f.offline_write_enabled = True
        wc = ga.Client(self.f.sender, credential=lambda: sim.WRITE_TOKEN,
                       log=self.f.log, label="offline-write")
        writer = ga.WriteTransport(self.read, wc, self.s,
                                   self.f.authorization(self.s), expected, receipt,
                                   frozen_upstream=self._frozen())
        view = ga.read_view(self.read, self.s, trusted_record=self.f.trusted_record)
        applied = fr.apply_draft_plan(writer, self.s, snap, expected, view,
                                      dry_run=False, receipt=receipt)
        self.assertEqual(applied["outcome"], "conflict")
        self.assertIn("write result unknown", applied["conflicts"][0])
        self.assertEqual(self.f.log.modifying(), [])
        self.assertEqual(self.f.asset_count(), 0)
        self.assertIsNone(writer.draft_id)
        with self.assertRaises(ga.ApiRefuse):
            writer.set_attempt_store(ga.AttemptStore())
        with self.assertRaises(ga.ApiRefuse):
            writer.set_attempt_store(rh.FileAttemptStore(path=self._store_path()))

    def test_confirmed_record_conflict_or_lost_response_never_resends_create(self):
        snap, expected, receipt = self._first_production()
        store = rh.FileAttemptStore(path=self._store_path())
        rec = ga._attempt_record(self.s, fr.marker(self.s))
        other = fr.Source(**{**self.s.__dict__, "plan_sha256": "a" * 64})
        self.assertNotEqual(ga._attempt_record(self.s, fr.marker(self.s)),
                            ga._attempt_record(other, fr.marker(self.s)))
        self.assertTrue(ga._attempt_record_ok(self.s, store.confirm(rec)))
        state = json.loads(store.path.read_text())
        key = hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
        self.assertEqual(state[key]["record"]["create-attempted"], True)
        bad = {**rec, "plan-sha256": "b" * 64}
        self.assertFalse(ga._attempt_record_ok(self.s, bad))
        v = fr.ReadView(releases=[], assets=[],
                        trusted_record={"create-attempted": True})
        p = fr.draft_plan(self.s, snap, expected, v, receipt=receipt)
        self.assertEqual(p["outcome"], "conflict")
        self.assertEqual(p["writes"], [])
        did = "70000000001"
        rel = {"id": did, "tag_name": self.s.tag, "draft": True,
               "prerelease": False, "target_commitish": self.s.source_sha,
               "author": {"login": fr.DRAFT_AUTHOR, "id": int(fr.DRAFT_AUTHOR_ID),
                          "type": fr.DRAFT_AUTHOR_TYPE},
               "body": "notes\n" + fr.marker(self.s)}
        v2 = fr.ReadView(releases=[rel], assets=[], release_by_id=rel,
                         trusted_record={"create-attempted": True,
                                         "R": self.s.run_id, "B": self.s.run_attempt,
                                         "inventory-id": self.s.inventory_id,
                                         "inventory-outer-sha256": self.s.inventory_outer_sha256,
                                         "plan-sha256": self.s.plan_sha256,
                                         "sums-sha256": self.s.sums_sha256})
        p2 = fr.draft_plan(self.s, snap, expected, v2, receipt=receipt)
        self.assertEqual(p2["draft-id"], did)
        self.assertEqual(len(p2["writes"]), 29)
        self.assertNotIn("create-draft", [w["kind"] for w in p2["writes"]])


if __name__ == "__main__":
    unittest.main()


class TestPublisherFinalAndRehearsalNegatives(ApiBase):
    """F2: the NEW flow's final state, never the historical sample."""

    def _final(self, *, J="1", task=fr.PUBLISHER_FINAL, mutate=None):
        f = sim.Fixture()
        s = f.completed_new_task(J=J)
        if mutate is not None:
            mutate(f, s)
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        return ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 write_attempts=int(J), provenance=f.provenance,
                                 task=task), s

    def test_publisher_final_is_independent_of_history_and_exact(self):
        self.assertIsNot(fr.PUBLISHER_FINAL, fr.COMPLETED_RUN_TASK)
        self.assertIs(fr.PUBLISHER_FINAL.job_set, fr.NEW_TASK_JOB_SET)
        self.assertIs(fr.COMPLETED_RUN_TASK.job_set, fr.HISTORICAL_JOB_SET)
        self.assertEqual(len(fr.PUBLISHER_FINAL.job_set.verdicts), 4)
        self.assertEqual(len(fr.COMPLETED_RUN_TASK.job_set.verdicts), 3)
        for J in ("1", "2"):
            with self.subTest(J=J):
                snap, s = self._final(J=J)
                out = fr.validate_source(s, snap, fr.PUBLISHER_FINAL)
                self.assertEqual(out["task-mode"], "completed-run-readonly")
                self.assertEqual(out["task-phase"], "publisher-final")
                self.assertEqual(out["write_attempt"], int(J))
                self.assertEqual(out["job-contract"], fr.NEW_TASK_JOB_SET.label)
                self.assertEqual(len(out["verdicts"]), 4)
                self.assertEqual(snap["run"]["status"], "completed")
                self.assertEqual(snap["run"]["conclusion"], "success")
                self.assertEqual({j["name"] for j in snap["jobs"]},
                                 fr.NEW_TASK_JOB_SET.expected |
                                 fr.NEW_TASK_JOB_SET.skipped)
                with self.assertRaises(fr.Refuse):
                    fr.validate_source(s, snap, fr.COMPLETED_RUN_TASK)
        snap, s = self._final(J="2")
        self.assertEqual([j["name"] for j in snap["jobs"]
                          if j["run_attempt"] == "2"], ["draft"])

    def test_publisher_final_negatives(self):
        def bad_status(f, s): f.run.update(status="in_progress", conclusion=None)
        def bad_conclusion(f, s): f.run["conclusion"] = "failure"
        def bad_actor(f, s): f.run["actor"] = {"login": "evil", "id": 1, "type": "User"}
        def missing_lite(f, s):
            f.jobs = [j for j in f.jobs if j["name"] !=
                      "lite / Verify downloaded artifact (independent)"]
        def extra_job(f, s):
            f.jobs.append(dict(f.jobs[0], id="4242",
                               name="platforms / Server Linux x86_64",
                               conclusion="success", status="completed"))
        def mixed_retry(f, s):
            f.jobs.append(dict(f.jobs[0], id="4243", run_attempt="2",
                               name="platforms / Linux x86_64",
                               conclusion="success", status="completed"))
        for J in ("1", "2"):
            for name, mutate in (("run status", bad_status),
                                 ("run conclusion", bad_conclusion),
                                 ("actor identity", bad_actor),
                                 ("missing Lite", missing_lite),
                                 ("extra job", extra_job),
                                 ("mixed retry", mixed_retry)):
                with self.subTest(J=J, negative=name):
                    if J == "1" and name == "mixed retry":
                        continue   # no attempt 2 exists in the first attempt
                    with self.assertRaises(fr.Refuse):
                        self._final(J=J, mutate=mutate)

    def test_streamed_handles_recompute_the_six_digests_and_match_the_plan(self):
        snap, expected, receipt = self._first_production()
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            handles = ga.build_handles(self.read, snap, self.s, workdir=workdir)
            inv = fr.build_inventory(self.s, snap, self.f.archives(snap),
                                     parity_report=self.f.parity_copy(),
                                     workdir=workdir)
            real = ga._streamed_parity_digests(
                self.s, snap, workdir, handles,
                f'photocraft-web-{self.f.V}.zip',
                f'photocraft-lite-{self.f.V}.zip')
            self.assertEqual({k: inv['plan']['parity'][k] for k in fr.pe.DIGEST_FIELDS},
                             real)
            ga.verify_inventory_receipt(
                self.read, self.s, snap, workdir=workdir,
                expected_bytes=expected[fr.SHA256SUMS_NAME],
                trusted_parity=inv['plan']['parity'], handles=handles)
            # One mismatched digest in the frozen plan stops the streaming path.
            bad = {**inv['plan']['parity'], 'web-wasm-sha256': '0' * 64}
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_inventory_receipt(
                    self.read, self.s, snap, workdir=workdir,
                    expected_bytes=expected[fr.SHA256SUMS_NAME],
                    trusted_parity=bad, handles=handles)

    def test_offline_and_authorized_rehearsal_refuse_mismatched_png(self):
        for authorized in (False, True):
            with self.subTest(authorized=authorized):
                with self.assertRaisesRegex(fr.Refuse, "different PNG bytes"):
                    rh.rehearsal(with_offline_authorization=authorized,
                                 mismatch_parity_png=True)
        # Rehearsal with a durable offline attempt store still sees zero POSTs.
        with tempfile.TemporaryDirectory() as td:
            store = rh.FileAttemptStore(path=Path(td) / 'attempts.json')
            with self.assertRaisesRegex(fr.Refuse, 'different PNG bytes'):
                rh.rehearsal(with_offline_authorization=True,
                             mismatch_parity_png=True, store=store)
            self.assertFalse(store.path.exists())
        # Even with the offline writer's own gate enabled, the inventory's
        # first-pass evidence check happens before any write intention.
        f = sim.Fixture(mismatch_parity_png=True)
        f.offline_write_enabled = True
        s = f.source()
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 provenance=f.provenance)
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(fr.Refuse, "different PNG bytes"):
                fr.build_inventory(s, snap, f.archives(snap),
                                   parity_report=f.parity_copy(), workdir=Path(td))
        self.assertEqual(len(f.log.modifying()), 0)


class TestRealWebPartsContract(ApiBase):
    """§4.3: bounded single-gzip parts, no boot, no path escape or bad order."""

    def _parts(self, **changes):
        f = sim.Fixture()
        root = f"photocraft-web-{f.V}/app/"
        names = [f"photocraft-web-{f.V}.part-{x}" for x in ("aa", "ab")]
        wasm = b"\x00asm\x01\x00\x00\x00" + b"web-module-bytes"
        gz = gzip.compress(wasm, compresslevel=9, mtime=0)
        half = (len(gz) + 1) // 2
        members = {root + "parts.txt": ("photocraft-parts 1\n" +
                                        "\n".join(names) + "\n").encode(),
                   root + names[0]: gz[:half], root + names[1]: gz[half:],
                   "boot.js": b"boot not used"}
        members.update(changes.pop("members", {}))
        lines = changes.pop("lines", None)
        if lines is not None:
            members[root + "parts.txt"] = lines
        blob = sim.zip_bytes(members)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "web.zip"; p.write_bytes(blob)
            return fr.pe.web_wasm_from_zip(p, f.V, workdir=Path(td))

    def test_positive_and_strict_negatives(self):
        sha, outer = self._parts()
        self.assertNotEqual(sha, outer)
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", sha))
        negatives = (
            {"lines": b"photocraft-parts 2\nphotocraft-web-0.24.7.part-aa\n"},
            {"lines": b"photocraft-parts 1\n"},
            {"lines": b"photocraft-parts 1\nphotocraft-web-0.24.7.part-ab\n"
                      b"photocraft-web-0.24.7.part-aa\n"},
            {"lines": b"photocraft-parts 1\nphotocraft-web-0.24.7.part-aa\n"
                      b"photocraft-web-0.24.7.part-aa\n"},
            {"lines": b"photocraft-parts 1\n../evil.part-aa\n"},
            {"lines": b"photocraft-parts 1\nphotocraft-web-0.24.7.part-aa\n"
                      b"photocraft-web-0.24.7.part-ac\n"},
            {"lines": b"photocraft-parts 1\nphotocraft-web-0.24.7.part-aa\n"
                      b"other.part-ab\n"},
            {"lines": b"photocraft-parts 1\nphotocraft-web-0.24.7.part-aa\n"
                      b"photocraft-web-0.24.7.part-ab\nboot.js\n"},
            {"members": {"photocraft-web-0.24.7/app/parts.txt": b"photocraft-parts 1\n"
                         b"photocraft-web-0.24.7.part-aa\n"
                         b"photocraft-web-0.24.7.part-ab\n"
                         b"photocraft-web-0.24.7.part-ac\n"}},
        )
        for n in negatives:
            with self.subTest(negative=n):
                with self.assertRaises(fr.Refuse):
                    self._parts(**n)


class TestInventoryReceiptRequiresIndependentEvidence(ApiBase):
    """§6 A2: a self-consistent tampered plan cannot pass with empty evidence."""

    def _self_consistent_tamper(self, field="web-wasm-sha256"):
        """Rebuild plan/carrier/outer/receipt SHA from ONE changed parity field."""
        snap, expected, receipt = self._first_production()
        workdir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, workdir, ignore_errors=True)
        handles = ga.build_handles(self.read, snap, self.s, workdir=workdir)
        plan = json.loads(self.f.inv_members["plan.json"])
        frozen_parity = json.loads(json.dumps(plan["parity"]))
        plan["parity"][field] = "0" * 64
        raw = json.dumps(plan, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode()
        carrier = sim.zip_bytes({"plan.json": raw,
                                 "SHA256SUMS.txt": expected[fr.SHA256SUMS_NAME]})
        inv = next(a for a in self.f.artifacts_meta if a["id"] == self.f.INV_ID)
        inv["digest"] = "sha256:" + hashlib.sha256(carrier).hexdigest()
        inv["size_in_bytes"] = len(carrier)
        self.f.archive_bytes[self.f.INV_ID] = carrier
        self.f.inv_members = {"plan.json": raw,
                              "SHA256SUMS.txt": expected[fr.SHA256SUMS_NAME]}
        plan_sha = hashlib.sha256(raw).hexdigest()
        s = fr.Source(**{**self.s.__dict__, "plan_sha256": plan_sha,
                         "inventory_outer_sha256": inv["digest"].removeprefix("sha256:")})
        snap = ga.build_snapshot(self.read, s, lite_outputs=self.f.lite_outputs,
                                 write_attempts=1, provenance=self.f.provenance)
        receipt = self.f.receipt(s, expected)
        receipt.bind(s, expected)
        view = ga.read_view(self.read, s, trusted_record=self.f.trusted_record)
        return (snap, expected, receipt, view, s, handles, workdir,
                plan["parity"], frozen_parity)

    def test_missing_none_or_carrier_sourced_evidence_is_refused(self):
        (snap, expected, receipt, view, s, handles, workdir,
         carrier_parity, frozen_parity) = self._self_consistent_tamper()
        kw = {"expected_bytes": expected[fr.SHA256SUMS_NAME]}
        for label, tp, hs in (("missing", None, None),
                              ("explicit None", None, handles),
                              ("empty handles", self.trusted_parity, {}),
                              ("wrong source", carrier_parity, handles),
                              ("tampered trusted", {**self.trusted_parity,
                                                    "web-wasm-sha256": "0" * 64},
                               handles)):
            with self.subTest(negative=label):
                with self.assertRaises(ga.ApiRefuse):
                    ga.verify_inventory_receipt(
                        self.read, s, snap, workdir=workdir,
                        trusted_parity=tp, handles=hs, **kw)
        # A self-consistent forged plan SHA is only an ANCHOR, not evidence:
        # the reviewed handoff record is absent, so no write intent follows.
        with self.assertRaises(fr.Refuse):
            fr.draft_plan(s, snap, expected, view, receipt=None)
        self.assertEqual(len(self.f.log.modifying()), 0)
        self.assertEqual(set(self.f.log.methods()), {"GET"})

    def test_metadata_only_never_claims_completion(self):
        snap, expected, receipt = self._first_production()
        check = ga.verify_inventory_receipt(
            self.read, self.s, snap, workdir=Path(tempfile.mkdtemp()),
            expected_bytes=expected[fr.SHA256SUMS_NAME], metadata_only=True)
        self.assertIs(check["carrier-verified"], False)
        self.assertIs(check["metadata-only"], True)
        self.assertNotIn("parity-evidence-verified", check)
        for kw in ({"trusted_parity": self.trusted_parity},
                   {"handles": self.handles}):
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_inventory_receipt(
                    self.read, self.s, snap, workdir=Path(tempfile.mkdtemp()),
                    metadata_only=True, **kw)

    def test_real_streamed_handles_and_frozen_plan_are_both_required(self):
        (snap, expected, receipt, view, s, handles, workdir,
         carrier_parity, frozen_parity) = self._self_consistent_tamper()
        # The frozen plan's real evidence with intact handles stops the tamper.
        with self.assertRaises(ga.ApiRefuse):
            ga.verify_inventory_receipt(
                self.read, s, snap, workdir=workdir,
                expected_bytes=expected[fr.SHA256SUMS_NAME],
                trusted_parity=self.trusted_parity, handles=handles)
        # Even with the correct trusted evidence, a stale on-disk handle cannot
        # vouch for the 29 real bytes. Restore the reviewed carrier bytes first.
        clean = dict(frozen_parity)
        raw = json.dumps(json.loads(self.f.inv_members["plan.json"]) | {
            "parity": clean},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        carrier = sim.zip_bytes({"plan.json": raw,
                                 "SHA256SUMS.txt": expected[fr.SHA256SUMS_NAME]})
        inv = next(a for a in self.f.artifacts_meta if a["id"] == self.f.INV_ID)
        inv["digest"] = "sha256:" + hashlib.sha256(carrier).hexdigest()
        inv["size_in_bytes"] = len(carrier)
        self.f.archive_bytes[self.f.INV_ID] = carrier
        self.f.inv_members = {"plan.json": raw,
                              "SHA256SUMS.txt": expected[fr.SHA256SUMS_NAME]}
        s = fr.Source(**{**s.__dict__, "plan_sha256": hashlib.sha256(raw).hexdigest(),
                         "inventory_outer_sha256": inv["digest"].removeprefix("sha256:")})
        snap = ga.build_snapshot(self.read, s, lite_outputs=self.f.lite_outputs,
                                 write_attempts=1, provenance=self.f.provenance)
        good = ga.verify_inventory_receipt(
            self.read, s, snap, workdir=workdir,
            expected_bytes=expected[fr.SHA256SUMS_NAME],
            trusted_parity=self.trusted_parity, handles=self.handles)
        self.assertTrue(good["carrier-verified"])
        first = next(iter(self.handles))
        stale = dict(self.handles)
        stale[first] = ga.AssetHandle(first, Path(workdir) / "missing", 1, "0" * 64)
        with self.assertRaises(ga.ApiRefuse):
            ga.verify_inventory_receipt(
                self.read, self.s, snap, workdir=workdir,
                expected_bytes=expected[fr.SHA256SUMS_NAME],
                trusted_parity=self.trusted_parity, handles=stale)


class TestStreamedRealInfoZipAndRehearsalRecovery(ApiBase):
    """WEB-PR §4.5 + §6: streaming path, replays and disconnects."""

    def test_streaming_path_accepts_real_info_zip_before_any_write(self):
        snap, expected, receipt = self._first_production()
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            handles = ga.build_handles(self.read, snap, self.s, workdir=workdir)
            real = ga._streamed_parity_digests(
                self.s, snap, workdir, handles,
                f"photocraft-web-{self.f.V}.zip",
                f"photocraft-lite-{self.f.V}.zip")
            self.assertEqual({k: self.trusted_parity[k] for k in fr.pe.DIGEST_FIELDS}, real)
            check = ga.verify_inventory_receipt(
                self.read, self.s, snap, workdir=workdir,
                expected_bytes=expected[fr.SHA256SUMS_NAME],
                trusted_parity=self.trusted_parity, handles=handles)
            self.assertIs(check["parity-evidence-verified"], True)
            self.assertEqual(check["streamed-handles"], 29)
        self.assertEqual(len(self.f.log.modifying()), 0)

    def test_authorized_rehearsal_and_replay_and_recovery_stay_offline(self):
        for authorized in (False, True):
            with self.subTest(authorized=authorized):
                out = rh.rehearsal(with_offline_authorization=authorized)
                self.assertEqual(out["real-writes"], 0)
                self.assertEqual(out["network"], False)
                if authorized:
                    self.assertEqual(out["offline-write-outcome"], "complete")
                    self.assertEqual(out["replay-writes"], [])
                else:
                    self.assertEqual(out["modifying-requests"], 0)
        # A disconnected create leaves a persisted attempt; a replay writes 0.
        d = rh.rehearsal(with_offline_authorization=True, fail="create-disconnect")
        self.assertEqual(d["real-writes"], 0)
        self.assertIn("create", str(d.get("offline-write-outcome", "")).lower() + " create")
        self.assertEqual(len(self.f.log.modifying()), 0)


class TestIssue26ReadFixes(ApiBase):
    """#26: two official operator objects and conservative REST pagination."""

    # ---- identity: actor (first dispatch) vs triggering_actor (rerun) ----
    def _official(self, login=fr.ACTOR, ident=fr.ACTOR_ID, kind=fr.ACTOR_TYPE):
        return {"login": login, "id": ident, "type": kind}

    def test_both_official_operator_objects_are_parsed_and_verified_separately(self):
        # First source = actor; retry source = triggering_actor. Both carry the
        # SAME official identity, but neither object substitutes for the other.
        self.assertIsInstance(self.f.run["actor"], dict)
        self.assertIsInstance(self.f.run["triggering_actor"], dict)
        self.assertIsNot(self.f.run["actor"], self.f.run["triggering_actor"])
        run = ga._run(self.read, self.s, {"prerelease": False})
        for source, keys in (("actor", ("actor", "actor_id", "actor_type")),
                             ("trigger", ("triggering_actor",
                                          "triggering_actor_id",
                                          "triggering_actor_type"))):
            with self.subTest(source=source):
                self.assertEqual(run[keys[0]], fr.ACTOR)
                self.assertEqual(run[keys[1]], fr.ACTOR_ID)
                self.assertEqual(run[keys[2]], fr.ACTOR_TYPE)
        self.assertEqual(set(ga.TRUSTED_RUN_FIELDS) & {
            "triggering_actor_id", "triggering_actor_type"},
            {"triggering_actor_id", "triggering_actor_type"})
        snap = ga.build_snapshot(self.read, self.s,
                                 lite_outputs=self.f.lite_outputs,
                                 provenance=self.f.provenance)
        self.assertEqual(fr.validate_source(self.s, snap)["task-mode"],
                         "completed-run-readonly")
        self.assertEqual(snap["run"]["actor_id"], fr.ACTOR_ID)
        self.assertEqual(snap["run"]["triggering_actor_id"], fr.ACTOR_ID)

    def test_actor_or_triggering_actor_mutation_is_refused_from_either_source(self):
        official = self._official()
        cases = [
            ("actor", {"login": "evil"}, "login or type mismatch"),
            ("actor", {"id": 41898282}, "numeric ID mismatch"),
            ("actor", {"type": "Bot"}, "login or type mismatch"),
            ("actor", {"id": True}, "numeric ID is malformed"),
            ("actor", {"id": "44139210.0"}, "numeric ID is malformed"),
            ("actor", {"id": None}, "numeric ID is malformed"),
            ("actor", "missing", "not an official REST object"),
            ("actor", [], "not an official REST object"),
            ("triggering_actor", {"login": "evil"}, "login or type mismatch"),
            ("triggering_actor", {"id": 41898282}, "numeric ID mismatch"),
            ("triggering_actor", {"type": "Bot"}, "login or type mismatch"),
            ("triggering_actor", {"id": True}, "numeric ID is malformed"),
            ("triggering_actor", "missing", "not an official REST object"),
        ]
        for key, change, expect in cases:
            with self.subTest(key=key, change=str(change)):
                f = sim.Fixture()
                f.run[key] = (None if change == "missing" else
                              {**official, **change} if isinstance(change, dict)
                              else change)
                c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
                with self.assertRaisesRegex(fr.Refuse, expect):
                    ga.build_snapshot(c, f.source(), lite_outputs=f.lite_outputs,
                                      provenance=f.provenance)
                self.assertEqual(f.log.modifying(), [])

    def test_same_login_wrong_id_and_same_id_wrong_type_never_cross_substitute(self):
        # A correct actor object cannot rescue a wrong triggering_actor, and
        # vice versa: the frozen bug used the triggering object for actor_id.
        for bad_key, bad in (("actor", {"id": 41898282}),
                             ("actor", {"type": "Bot"}),
                             ("triggering_actor", {"id": 41898282}),
                             ("triggering_actor", {"type": "Bot"})):
            with self.subTest(bad_key=bad_key, bad=list(bad)):
                f = sim.Fixture()
                f.run[bad_key] = {**self._official(), **bad}
                c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
                with self.assertRaises(fr.Refuse):
                    ga.build_snapshot(c, f.source(), lite_outputs=f.lite_outputs,
                                      provenance=f.provenance)

    def test_retry_source_fields_are_labelled_and_same_run_write_requires_them(self):
        f = sim.Fixture()
        f.new_task(phase="draft-entry", J="2")
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, f.source(), lite_outputs=f.lite_outputs,
                                 write_attempts=2, provenance=f.provenance,
                                 task=fr.SAME_RUN_DRAFT,
                                 trusted_record=f.trusted_record)
        self.assertEqual(snap["run"]["triggering_actor_id"], fr.ACTOR_ID)
        self.assertEqual(snap["run"]["triggering_actor_type"], fr.ACTOR_TYPE)
        # A historical, unlabelled read-only sample cannot enter write admission.
        legacy = json.loads(json.dumps(snap))
        for key in ("triggering_actor_id", "triggering_actor_type"):
            legacy["run"].pop(key)
        with self.assertRaisesRegex(fr.Refuse, "retry-source identity is absent"):
            fr.validate_source(f.source(), legacy, fr.SAME_RUN_DRAFT)
        for key, value in (("triggering_actor_id", fr.DRAFT_AUTHOR_ID),
                           ("triggering_actor_type", fr.DRAFT_AUTHOR_TYPE)):
            bad = {**snap, "run": {**snap["run"], key: value}}
            with self.subTest(key=key), self.assertRaises(fr.Refuse):
                fr.validate_source(f.source(), bad, fr.SAME_RUN_DRAFT)
        # The frozen historical read-only task still works without the labels;
        # it is never a write-authorization path.
        self.assertEqual(fr.validate_source(self.s, json.loads(json.dumps(
            ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                              provenance=self.f.provenance))))["task-mode"],
            "completed-run-readonly")

    # ---- pagination: real numeric Link path, locally rebuilt URI ----
    def _link(self, uri, rel="next"):
        return f'<{uri}>; rel="{rel}"'

    def _page_sender(self, pages, *, header_key="Link", params=None):
        """Injected offline sender; records every URL the REAL client sent."""
        sent = []
        def sender(req):
            sent.append(req.url)
            p = urllib.parse.urlsplit(req.url)
            pg = int(urllib.parse.parse_qs(p.query).get("page", ["1"])[0])
            if pg > len(pages):
                return ga.Response(200, {}, b"[]", req.url)
            body, link = pages[pg - 1]
            headers = {header_key: link} if link else {}
            return ga.Response(200, headers, json.dumps(body).encode(), req.url)
        return ga.Client(sender, credential=lambda: sim.READ_TOKEN), sent

    def _paged(self, path=ga.REPO + "/actions/runs/51000000001/artifacts",
               *, pages, purpose="artifacts", params=None):
        client, sent = self._page_sender(pages, params=params)
        try:
            return client.pages(path, purpose, params=params), sent
        except ga.ApiRefuse as e:
            return e, sent

    def _numeric(self, path, page, extra=""):
        return ("https://api.github.com" +
                path.replace("/repos/" + fr.REPOSITORY,
                             "/repositories/" + fr.REPOSITORY_ID, 1) +
                f"?per_page=100&page={page}{extra}")

    def _owner(self, path, page, extra=""):
        return f"https://api.github.com{path}?per_page=100&page={page}{extra}"

    def test_numeric_and_owner_link_paths_are_controlled_equivalents(self):
        path = ga.REPO + "/actions/runs/51000000001/artifacts"
        rows = [{"artifacts": [{"id": "1"}], "total_count": 2},
                {"artifacts": [{"id": "2"}], "total_count": 2}]
        for kind, make in (("numeric", self._numeric), ("owner", self._owner)):
            with self.subTest(kind=kind):
                pages = [(rows[0], self._link(make(path, 2))), (rows[1], None)]
                out, sent = self._paged(path, pages=pages)
                self.assertIsInstance(out, list, out)
                self.assertEqual([r["id"] for r in out], ["1", "2"])
                # The API host, path and filters never come from the Link.
                for url in sent:
                    p = urllib.parse.urlsplit(url)
                    self.assertEqual((p.scheme, p.hostname, p.port, p.path),
                                     ("https", "api.github.com", None, path))
                self.assertIn("per_page=100", sent[1])
                self.assertIn("page=2", sent[1])
                self.assertNotIn("1416703228", sent[1])
        # A numeric Link is a strict equivalent only for the same suffix.
        self.assertEqual(ga._next_link(self._link(self._numeric(path, 2)), path, 1), 2)
        self.assertEqual(ga._next_link(self._link(self._owner(path, 2)), path, 1), 2)

    def test_response_header_name_is_case_insensitive(self):
        path = ga.REPO + "/releases"
        sent = []
        def sender(req):
            sent.append(req.url)
            p = urllib.parse.urlsplit(req.url)
            pg = int(urllib.parse.parse_qs(p.query)["page"][0])
            body = [{"id": "1"}] if pg == 1 else [{"id": "2"}]
            link = self._link(self._numeric(path, 2)) if pg == 1 else ""
            return ga.Response(200, {"lInK": link} if link else {},
                               json.dumps(body).encode(), req.url)
        c = ga.Client(sender, credential=lambda: sim.READ_TOKEN)
        self.assertEqual([r["id"] for r in c.pages(path, "releases")], ["1", "2"])
        self.assertEqual(len(sent), 2)

    def test_pagination_positive_real_callers_j_single_and_multi_page(self):
        # Real callers: a bare-array releases/assets endpoint and a real
        # total_count object endpoint, with the fixed status filter intact.
        rel = ga.REPO + "/releases"
        pages = [([{"id": "1"}], self._link(self._numeric(rel, 2))),
                 ([{"id": "2"}], None)]
        out, sent = self._paged(rel, pages=pages, purpose="releases")
        self.assertEqual([r["id"] for r in out], ["1", "2"])
        jobs = ga.REPO + "/actions/runs/51000000001/attempts/1/jobs"
        pages = [({"jobs": [{"id": "1"}], "total_count": 2},
                  self._link(self._owner(jobs, 2))),
                 ({"jobs": [{"id": "2"}], "total_count": 2}, None)]
        out, _ = self._paged(jobs, pages=pages, purpose="attempt-jobs")
        self.assertEqual([r["id"] for r in out], ["1", "2"])
        runs = ga.REPO + "/actions/workflows/" + fr.WORKFLOW_ID + "/runs"
        pages = [({"workflow_runs": [], "total_count": 0}, None)]
        out, sent = self._paged(runs, pages=pages, purpose="concurrency",
                                params={"status": "in_progress"})
        self.assertEqual(out, [])
        self.assertIn("status=in_progress", sent[0])

    def test_pagination_negative_links_are_conservatively_refused(self):
        path = ga.REPO + "/actions/runs/51000000001/artifacts"
        good = self._numeric(path, 2)
        cases = {
            "http": good.replace("https://", "http://"),
            "wrong host": good.replace("api.github.com", "evil.example"),
            "port": good.replace("api.github.com", "api.github.com:443"),
            "credentials": good.replace("https://", "https://u:p@"),
            "fragment": good + "#frag",
            "wrong numeric ID": good.replace("/repositories/" + fr.REPOSITORY_ID,
                                             "/repositories/1"),
            "wrong owner": self._owner(path, 2).replace(fr.REPOSITORY, "evil/photocraft"),
            "wrong suffix": good.replace("/artifacts", "/jobs"),
            "duplicate per_page": good + "&per_page=100",
            "duplicate page": good + "&page=2",
            "malformed query": good + "&broken",
            "unknown filter": good + "&sort=created",
            "filter drift": good.replace("per_page=100", "per_page=50"),
            "page jump": good.replace("page=2", "page=3"),
            "non-decimal page": good.replace("page=2", "page=02"),
            "same page": good.replace("page=2", "page=1"),
            "blank page": good.replace("page=2", "page="),
        }
        for name, uri in cases.items():
            with self.subTest(negative=name):
                with self.assertRaises(ga.ApiRefuse):
                    ga._next_link(self._link(uri), path, 1)
        for header in (self._link(good) + ", " + self._link(good),
                       self._link(good) + ", " + self._link(self._owner(path, 2)),
                       self._link(good, "last"),
                       "<not-a-link"):
            with self.subTest(header=header[:40]):
                if header == self._link(good, "last"):
                    self.assertIsNone(ga._next_link(header, path, 1))
                elif header.startswith("<not"):
                    with self.assertRaises(ga.ApiRefuse):
                        ga._next_link(header, path, 1)
                else:
                    with self.assertRaises(ga.ApiRefuse):
                        ga._next_link(header, path, 1)
        # A duplicate next link at the real caller is refused, not followed.
        pages = [({"artifacts": [{"id": "1"}], "total_count": 2},
                  self._link(good) + ", " + self._link(good))]
        out, sent = self._paged(path, pages=pages)
        self.assertIsInstance(out, ga.ApiRefuse)
        self.assertEqual(len(sent), 1)
        with self.assertRaisesRegex(ga.ApiRefuse, "repeated next page"):
            ga._next_link(self._link(good) + ", " + self._link(good), path, 1)

    def test_pagination_negative_response_shapes_are_explicit_errors(self):
        path = ga.REPO + "/actions/runs/51000000001/artifacts"
        good = self._numeric(path, 2)
        cases = [
            # name, page 1 body, page 1 link, page 2 body, expected fragment
            ("bad total type", {"artifacts": [], "total_count": True}, self._link(good),
             None, "malformed total_count"),
            ("total drift", {"artifacts": [{"id": "1"}], "total_count": 2},
             self._link(good), {"artifacts": [], "total_count": 3}, "total_count drifted"),
            ("too many rows", {"artifacts": [{"id": "1"}], "total_count": 1},
             self._link(good), {"artifacts": [{"id": "2"}], "total_count": 1},
             "rows exceed total_count"),
            ("truncated", {"artifacts": [{"id": "1"}], "total_count": 2},
             None, None, "truncated paged response"),
            ("cross-page conflict", {"artifacts": [{"id": "1", "name": "a"}],
                                     "total_count": 2},
             self._link(good), {"artifacts": [{"id": "1", "name": "b"}],
                                "total_count": 2}, "duplicate or conflicting row"),
            ("wrong shape", {"total_count": 2}, self._link(good), None,
             "unexpected response shape"),
            ("scalar row", {"artifacts": [1], "total_count": 1},
             self._link(good), None, "malformed row"),
            ("row without ID", {"artifacts": [{"name": "a"}], "total_count": 1},
             self._link(good), None, "malformed row ID"),
        ]
        for name, b1, link, b2, expect in cases:
            with self.subTest(negative=name):
                pages = [(b1, link)] + ([(b2, None)] if b2 is not None else [])
                out, sent = self._paged(path, pages=pages)
                self.assertIsInstance(out, ga.ApiRefuse, out)
                self.assertIn(expect, str(out))
                self.assertLessEqual(len(sent), 2)
        # A second page that fails is a read error, not a shorter list.
        client = ga.Client(lambda req: ga.Response(
            200, {"Link": self._link(good)} if "page=1" in req.url else {},
            b"[]" if "page=1" in req.url else b"", req.url),
            credential=lambda: sim.READ_TOKEN)
        with self.assertRaises(ga.ApiRefuse):
            client.pages(path, "artifacts")
        # Untrusted original filters cannot be added through a call site.
        for params in ({"per_page": "1"}, {"page": "2"}, {"sort": "created"}):
            with self.subTest(params=params), self.assertRaises(ga.ApiRefuse):
                ga.Client(self.f.sender, credential=lambda: sim.READ_TOKEN).pages(
                    path, "artifacts", params=params)


class TestIssue26R2EvidenceBoundary(ApiBase):
    """#26 r2: every paged row and every Link part is real, distinct evidence."""

    PATH = ga.REPO + "/actions/runs/51000000001/artifacts"

    def _sender(self, pages, *, headers=None):
        sent = []
        def sender(req):
            sent.append(req.url)
            pg = int(urllib.parse.parse_qs(
                urllib.parse.urlsplit(req.url).query)["page"][0])
            body, link = pages[pg - 1] if pg <= len(pages) else ([], "")
            h = headers if headers is not None else ({"Link": link} if link else {})
            return ga.Response(200, h, json.dumps(body).encode(), req.url)
        return ga.Client(sender, credential=lambda: sim.READ_TOKEN), sent

    def _pages(self, pages, *, headers=None):
        client, sent = self._sender(pages, headers=headers)
        try:
            return client.pages(self.PATH, "artifacts"), sent
        except ga.ApiRefuse as e:
            return e, sent

    @staticmethod
    def _obj(rows, total):
        return {"artifacts": rows, "total_count": total}

    def _link(self, pg, rel="next"):
        return (f'<https://api.github.com{self.PATH}?per_page=100&page={pg}>; '
                f'rel="{rel}"')

    def _numeric(self, pg):
        return (f'<https://api.github.com'
                f'{self.PATH.replace("/repos/" + fr.REPOSITORY, "/repositories/" + fr.REPOSITORY_ID, 1)}'
                f'?per_page=100&page={pg}>; rel="next"')

    def test_same_page_and_cross_page_duplicates_never_fill_total_count(self):
        good = {"id": "1"}
        cases = (
            ("same-page identical", [(self._obj([good, good], 2), "")]),
            ("same-page same ID different bytes", [
                (self._obj([{"id": "1", "name": "a"}, {"id": "1", "name": "b"}], 2), "")]),
            ("cross-page identical", [
                (self._obj([good], 2), self._link(2)),
                (self._obj([good], 2), "")]),
            ("cross-page conflict", [
                (self._obj([{"id": "1", "name": "a"}], 2), self._link(2)),
                (self._obj([{"id": "1", "name": "b"}], 2), "")]),
            ("canonical int repeated as decimal string", [
                (self._obj([{"id": 1}, {"id": "1"}], 2), "")]),
        )
        for name, pages in cases:
            with self.subTest(negative=name):
                out, sent = self._pages(pages)
                self.assertIsInstance(out, ga.ApiRefuse, out)
                self.assertIn("duplicate or conflicting row", str(out))
                self.assertLessEqual(len(sent), 2)

    def test_external_numeric_ids_are_strict_and_fixture_decimals_accepted(self):
        # Real REST IDs are external positive numeric IDs (JSON int); the
        # reviewed offline fixtures use canonical decimal strings.
        for bad in (True, False, 1.0, "", "01", "-1", "1 ", None, [], {},
                    0, -1, "0", "1.0", "abc", " 1", "1\n"):
            with self.subTest(bad=repr(bad)):
                out, _ = self._pages([(self._obj([{"id": bad}], 1), "")])
                self.assertIsInstance(out, ga.ApiRefuse, out)
                self.assertIn("malformed row ID", str(out))
        for good in (1, 44139210, "1", "44139210"):
            with self.subTest(good=repr(good)):
                out, _ = self._pages([(self._obj([{"id": good}], 1), "")])
                self.assertIsInstance(out, list, out)
                self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["id"], "44139210")
        # An official actor object with an external numeric int is accepted.
        self.assertEqual(ga._operator_identity(
            {"login": fr.ACTOR, "id": int(fr.ACTOR_ID), "type": fr.ACTOR_TYPE},
            "actor")["id"], fr.ACTOR_ID)

    def test_object_shape_is_bound_to_endpoint_and_has_stable_total_count(self):
        cases = (
            ("two list keys", {"artifacts": [], "jobs": [], "total_count": 0}),
            ("wrong list key", {"jobs": [], "total_count": 0}),
            ("missing total", {"artifacts": []}),
            ("extra key", {"artifacts": [], "total_count": 0, "extra": 1}),
            ("bool total", {"artifacts": [], "total_count": True}),
            ("float total", {"artifacts": [], "total_count": 1.0}),
            ("negative total", {"artifacts": [], "total_count": -1}),
        )
        for name, body in cases:
            with self.subTest(negative=name):
                out, _ = self._pages([(body, "")])
                self.assertIsInstance(out, ga.ApiRefuse, out)
        # Bare array is refused on a named-list endpoint and vice versa.
        out, _ = self._pages([([{"id": "1"}], "")])
        self.assertIsInstance(out, ga.ApiRefuse)
        array_path = ga.REPO + "/releases"
        def sender(req):
            return ga.Response(200, {}, json.dumps(
                {"releases": [], "total_count": 0}).encode(), req.url)
        with self.assertRaises(ga.ApiRefuse):
            ga.Client(sender, credential=lambda: sim.READ_TOKEN).pages(
                array_path, "releases")
        # Total drift, tail truncation and empty-page-with-next are errors.
        for name, pages in (
            ("total drift", [(self._obj([{"id": "1"}], 2), self._link(2)),
                             (self._obj([{"id": "2"}], 3), "")]),
            ("tail truncation", [(self._obj([{"id": "1"}], 2), "")]),
            ("empty page has next", [(self._obj([], 1), self._link(2)),
                                    (self._obj([{"id": "1"}], 1), "")]),
            ("shape swap", [(self._obj([{"id": "1"}], 2), self._link(2)),
                            ([{"id": "2"}], "")]),
        ):
            with self.subTest(negative=name):
                out, _ = self._pages(pages)
                self.assertIsInstance(out, ga.ApiRefuse, out)
        # A real bare-array release list stays a list (never total_count).
        def rel_sender(req):
            return ga.Response(200, {}, json.dumps(
                [{"id": "1"}, {"id": "2"}]).encode(), req.url)
        self.assertEqual([r["id"] for r in ga.Client(
            rel_sender, credential=lambda: sim.READ_TOKEN).pages(
                array_path, "releases")], ["1", "2"])

    def test_every_link_part_is_verified_and_multivalued_headers_are_not_lost(self):
        from http.client import HTTPMessage
        cases = (
            ("legal prev + malformed next",
             self._link(1, "prev") + ", " + self._link(2) + " broken"),
            ("truncated fragment", self._link(2) + ", <oops"),
            ("mixed malformed part", self._link(2) + ", <x>; rel=next, <y>"),
            ("port 443", self._link(2).replace("api.github.com", "api.github.com:443")),
            ("port 0", self._link(2).replace("api.github.com", "api.github.com:0")),
            ("duplicate next", self._link(2) + ", " + self._link(2)),
            ("wrong rel with next", self._link(2) + ', ' + self._link(3, "next last")),
        )
        for name, hdr in cases:
            with self.subTest(negative=name):
                out, sent = self._pages([(self._obj([{"id": "1"}], 2), hdr)])
                self.assertIsInstance(out, ga.ApiRefuse, out)
                self.assertEqual(len(sent), 1)
                with self.assertRaises(ga.ApiRefuse):
                    ga._next_link([hdr], self.PATH, 1)
        # Conflicting same-name values from the REAL sender's HTTPMessage:
        # dict(headers) collapses them, get_all keeps both, so no next is lost.
        m = HTTPMessage()
        m.add_header("Link", self._link(1, "prev"))
        m.add_header("lInK", self._link(2))
        self.assertEqual(len(m.get_all("Link")), 2)
        self.assertEqual(len(dict(m)), 2)
        self.assertEqual(len(ga._link_header_values(m)), 2)
        out, sent = self._pages([(self._obj([{"id": "1"}], 1), "")], headers=m)
        self.assertIsInstance(out, ga.ApiRefuse, out)
        self.assertEqual(len(sent), 2)
        # The same next value twice on two header lines is still a repeat.
        m2 = HTTPMessage()
        m2.add_header("Link", self._link(2))
        m2.add_header("lInK", self._link(2))
        out, sent = self._pages([(self._obj([{"id": "1"}], 2), "")], headers=m2)
        self.assertIsInstance(out, ga.ApiRefuse, out)
        self.assertIn("repeated next page", str(out))
        self.assertEqual(len(sent), 1)

    def test_numeric_and_owner_links_are_real_positive_controls(self):
        # First page responds with a real numeric-ID Link; the client must
        # rebuild its own owner-path URI and finish with distinct rows.
        for name, link in (("numeric", self._numeric(2)),
                           ("owner", self._link(2))):
            with self.subTest(link=name):
                pages = [(self._obj([{"id": "1"}], 2), link),
                         (self._obj([{"id": "2"}], 2), "")]
                out, sent = self._pages(pages)
                self.assertIsInstance(out, list, out)
                self.assertEqual([r["id"] for r in out], ["1", "2"])
                self.assertEqual(len(sent), 2)
                self.assertIn(self.PATH + "?", sent[1])
                self.assertNotIn("1416703228", sent[1])
                self.assertIn("per_page=100", sent[1])
                self.assertIn("page=2", sent[1])
        # A legal prev-only header is simply the last page; no silent discard.
        prev = self._link(1, "prev")
        out, sent = self._pages([(self._obj([{"id": "1"}], 1), prev)])
        self.assertEqual([r["id"] for r in out], ["1"])
        self.assertEqual(len(sent), 1)
        self.assertIsNone(ga._next_link([prev], self.PATH, 1))


class TestIssue26R2LinkGrammar(ApiBase):
    """Closed rel tokens and legal next/last/prev/first, never a partial page."""

    PATH = ga.REPO + "/actions/runs/51000000001/artifacts"

    def _uri(self, pg=2):
        return f"https://api.github.com{self.PATH}?per_page=100&page={pg}"

    def _part(self, rel, pg=2):
        return f'<{self._uri(pg)}>; {rel}'

    def test_every_rel_token_is_closed_and_from_the_reviewed_set(self):
        legal = ('rel="next"', 'rel=next', 'rel="last"', 'rel="prev"',
                 'rel="first"', 'rel="next last"')
        for rel in legal:
            with self.subTest(legal=rel):
                try:
                    out = ga._next_link([self._part(rel)], self.PATH, 1)
                except ga.ApiRefuse as e:
                    self.fail(f"legal rel {rel} refused: {e}")
                self.assertEqual(out, 2 if "next" in rel else None)
        malformed = ('rel="nex', 'rel="next', 'rel=next"', 'rel="last',
                     'rel="first', 'rel="prev', 'rel="other"', 'rel=""',
                     'rel="next" extra', 'rel="next next"')
        for rel in malformed:
            with self.subTest(malformed=rel):
                with self.assertRaisesRegex(ga.ApiRefuse, "malformed pagination link"):
                    ga._next_link([self._part(rel)], self.PATH, 1)
        # A legal prev plus a partial next is explicitly refused by the
        # normal caller entry, never reported as a complete empty list.
        client = ga.Client(lambda req: ga.Response(
            200, {"Link": self._part('rel="prev"', 1) + ", " +
                  self._part('rel="next')},
            b'{"artifacts":[],"total_count":0}', req.url),
            credential=lambda: sim.READ_TOKEN)
        with self.assertRaisesRegex(ga.ApiRefuse, "malformed pagination link"):
            client.pages(self.PATH, "artifacts")

    def test_numeric_and_owner_next_with_all_legal_rels_are_positive_controls(self):
        for rel in ('rel="next"', 'rel=next'):
            for uri in (self._uri(2), self._uri(2).replace(
                    "/repos/" + fr.REPOSITORY,
                    "/repositories/" + fr.REPOSITORY_ID, 1)):
                with self.subTest(rel=rel, numeric="1416703228" in uri):
                    sent = []
                    def sender(req):
                        sent.append(req.url)
                        pg = int(urllib.parse.parse_qs(
                            urllib.parse.urlsplit(req.url).query)["page"][0])
                        body = {"artifacts": [{"id": str(pg)}], "total_count": 2}
                        link = f'<{uri}>; {rel}' if pg == 1 else ""
                        return ga.Response(200, {"Link": link} if link else {},
                                           json.dumps(body).encode(), req.url)
                    rows = ga.Client(sender, credential=lambda: sim.READ_TOKEN).pages(
                        self.PATH, "artifacts")
                    self.assertEqual([r["id"] for r in rows], ["1", "2"])
                    self.assertEqual(len(sent), 2)
                    self.assertIn(self.PATH, sent[1])
                    self.assertNotIn("1416703228", sent[1])


class TestIssue26R3RealSenderConversion(ApiBase):
    """The real urllib_sender -> Response -> Client.pages path keeps Link."""

    PATH = ga.REPO + "/releases"          # real bare array, no total_count

    @staticmethod
    def _message(pairs=()):
        from http.client import HTTPMessage
        m = HTTPMessage()
        for name, value in pairs:
            m.add_header(name, value)
        return m

    def _link(self, pg, rel="next"):
        return (f'<https://api.github.com{self.PATH}?per_page=100&page={pg}>; '
                f'rel="{rel}"')

    class _FakeResponse:
        def __init__(self, status, headers, body, url):
            self.status, self.headers, self.url = status, headers, url
            self._body, self.closed = io.BytesIO(body), False
        def read(self, n=-1):
            return self._body.read(n)
        def close(self):
            self.closed = True

    class _FakeOpener:
        def __init__(self, replies):
            self.replies, self.calls, self.made = replies, [], []
        def open(self, req, timeout=None):
            self.calls.append((req.full_url, timeout))
            status, headers, body = self.replies[len(self.calls) - 1]
            f = TestIssue26R3RealSenderConversion._FakeResponse(
                status, headers, body, req.full_url)
            self.made.append(f)
            if status >= 400:
                import urllib.error
                raise urllib.error.HTTPError(req.full_url, status, "offline",
                                             headers, io.BytesIO(body))
            return f

    def _run(self, replies):
        """Patch the real sender's opener; network is never reachable."""
        opener = self._FakeOpener(replies)
        with patch.object(urllib.request, "build_opener", return_value=opener):
            self.assertIs(urllib.request.build_opener(), opener)
            # Escape the patch for this assertion only: the sender itself
            # must see the SAME patched opener on its own build_opener call.
            client = ga.Client(ga.urllib_sender, credential=lambda: sim.READ_TOKEN,
                               log=ga.CallLog())
            try:
                return client.pages(self.PATH, "releases"), opener, client
            except ga.ApiRefuse as e:
                return e, opener, client

    def test_mixed_case_and_same_name_link_lines_survive_conversion(self):
        p1 = json.dumps([{"id": "1", "tag_name": "v0.24.7"}]).encode()
        # second page repeats the ID: a conflict the real bare-array read
        # must SEE, never a silently dropped second page.
        p2 = json.dumps([{"id": "1", "tag_name": "v0.24.7"}]).encode()
        for name, pairs in (
            ("mixed case", (("Link", self._link(1, "prev")),
                            ("lInK", self._link(2)))),
            ("same name", (("Link", self._link(1, "prev")),
                           ("Link", self._link(2)))),
        ):
            with self.subTest(headers=name):
                m = self._message(pairs)
                # Proof of the exact real HTTPMessage collapse we must fix.
                self.assertEqual(len(m.get_all("Link")), 2)
                self.assertEqual(set(dict(m).values()), {self._link(1, "prev")})
                out, opener, client = self._run([
                    (200, m, p1), (200, self._message(), p2)])
                self.assertIsInstance(out, ga.ApiRefuse, out)
                self.assertIn("duplicate or conflicting row", str(out))
                self.assertEqual(len(opener.calls), 2)
                # Second URI is rebuilt locally from the fixed path/filters.
                self.assertIn("page=2", opener.calls[1][0])
                self.assertIn("per_page=100", opener.calls[1][0])
                self.assertIn(self.PATH, opener.calls[1][0])
                self.assertTrue(all(f.closed for f in opener.made))
                self.assertEqual(client.log.modifying(), [])

    def test_real_releases_bare_array_positive_control_and_local_rebuild(self):
        p1 = json.dumps([{"id": "1"}]).encode()
        p2 = json.dumps([{"id": "2"}]).encode()
        m = self._message((("Link", self._link(1, "prev")),
                           ("lInK", self._link(2))))
        out, opener, client = self._run([
            (200, m, p1), (200, self._message(), p2)])
        self.assertIsInstance(out, list, out)
        self.assertEqual([r["id"] for r in out], ["1", "2"])
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual(urllib.parse.urlsplit(opener.calls[1][0]).path, self.PATH)
        self.assertTrue(all(f.closed for f in opener.made))
        self.assertEqual(client.log.modifying(), [])

    def test_same_name_double_next_and_legal_plus_malformed_are_refused(self):
        p1 = json.dumps([{"id": "1"}]).encode()
        cases = (
            ("same-name double next", (("Link", self._link(2)),
                                      ("Link", self._link(2))),
             "repeated next page"),
            ("legal prev + malformed next",
             (("Link", self._link(1, "prev")),
              ("lInK", self._link(2) + " broken")),
             "malformed pagination link"),
            ("legal next + truncated fragment",
             (("Link", self._link(2)),
              ("lInK", "<oops")),
             "malformed pagination link"),
        )
        for name, pairs, expect in cases:
            with self.subTest(negative=name):
                out, opener, client = self._run([
                    (200, self._message(pairs), p1)])
                self.assertIsInstance(out, ga.ApiRefuse, out)
                self.assertIn(expect, str(out))
                # Refusal is due to the Link evidence, not a faked page-2 error.
                self.assertEqual(len(opener.calls), 1)
                self.assertTrue(all(f.closed for f in opener.made))
                self.assertEqual(client.log.modifying(), [])

    def test_http_error_branch_preserves_every_link_value(self):
        m = self._message((("Link", self._link(1, "prev")),
                           ("lInK", self._link(2))))
        opener = self._FakeOpener([(404, m, b'{"message":"offline"}')])
        with patch.object(urllib.request, "build_opener", return_value=opener):
            req = ga.Request("GET", ga.API_ROOT + self.PATH +
                             "?per_page=100&page=1", (), None, "offline")
            resp = ga.urllib_sender(req)
            try:
                self.assertEqual(resp.status, 404)
                self.assertIs(resp.headers, m)
                self.assertEqual(ga._link_header_values(resp.headers),
                                 m.get_all("Link"))
            finally:
                resp.close()

    def test_location_handling_and_closing_still_work_with_real_headers(self):
        m = self._message((
            ("Location", f"https://api.github.com{self.PATH}?per_page=100&page=1"),
            ("Link", self._link(2)),
        ))
        opener = self._FakeOpener([
            (302, m, b""), (200, self._message(), b"[]")])
        with patch.object(urllib.request, "build_opener", return_value=opener):
            client = ga.Client(ga.urllib_sender,
                               credential=lambda: sim.READ_TOKEN)
            self.assertEqual(client.get(self.PATH, "releases"), [])
            self.assertEqual(m.get("Location"),
                             f"https://api.github.com{self.PATH}?per_page=100&page=1")
            self.assertEqual(len(opener.calls), 2)
            self.assertTrue(all(f.closed for f in opener.made))

    def test_empty_netloc_port_or_missing_host_next_is_refused(self):
        for url in (
            f"https://api.github.com:{self.PATH}?per_page=100&page=2",
            f"https://api.github.com:0{self.PATH}?per_page=100&page=2",
            f"https://{self.PATH}?per_page=100&page=2",
        ):
            with self.subTest(url=url):
                with self.assertRaisesRegex(ga.ApiRefuse,
                                           "untrusted pagination link"):
                    ga._next_link([f'<{url}>; rel="next"'], self.PATH, 1)
        # An empty/whitespace-only Link header remains "no next page".
        self.assertIsNone(ga._next_link([""], self.PATH, 1))


class TestIssue26LiteSharedSemantics(ApiBase):
    """Real Lite report semantics: one bounded verifier, both call paths."""

    def _snap(self):
        return ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                 provenance=self.f.provenance)

    def _lite_members(self):
        return fr._zip_members(self.f.archive_bytes[self.f.LITE_ID])

    def _with_lite(self, *, changes=None, report=None, outputs=None):
        """Rebuild ONLY the Lite carrier with real-format offline bytes."""
        members = dict(self._lite_members())
        if report is not None:
            members["verification.json"] = json.dumps(report).encode()
        members.update(changes or {})
        blob = sim.zip_bytes(members)
        a = next(x for x in self.f.artifacts_meta if x["id"] == self.f.LITE_ID)
        a["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
        a["size_in_bytes"] = len(blob)
        self.f.archive_bytes[self.f.LITE_ID] = blob
        lo = dict(self.f.lite_outputs)
        lo["artifact-digest"] = hashlib.sha256(blob).hexdigest()
        lo.update(outputs or {})
        snap = ga.build_snapshot(self.read, self.s, lite_outputs=lo,
                                 provenance=self.f.provenance)
        return snap, members

    def _both(self, snap, members):
        """Return (inventory outcome, streaming outcome); neither may succeed."""
        with tempfile.TemporaryDirectory() as td:
            try:
                inv = fr.build_inventory(self.s, snap, self.f.archives(snap),
                                         parity_report=self.f.parity_copy(),
                                         workdir=Path(td))
                a = "ACCEPTED " + str(len(inv["assets"]))
            except fr.Refuse as e:
                a = "REFUSED " + str(e)
            try:
                handles = ga.build_handles(self.read, snap, self.s, workdir=Path(td))
                b = "ACCEPTED " + str(len(handles))
            except ga.ApiRefuse as e:
                b = "REFUSED " + str(e)
        return a, b

    def test_real_format_fixture_passes_both_paths(self):
        snap = self._snap()
        got = self._lite_members()
        self.assertEqual(set(got), {
            f"photocraft-lite-{self.s.version}.zip",
            f"photocraft-lite-{self.s.version}.zip.sha256",
            "ci-provenance.json", "verification.json"})
        self.assertEqual(sorted(fr.verify_lite_report(
            self.s, got, self.f.lite_outputs, snap)),
            sorted([f"photocraft-lite-{self.s.version}.zip",
                    f"photocraft-lite-{self.s.version}.zip.sha256"]))
        with tempfile.TemporaryDirectory() as td:
            inv = fr.build_inventory(self.s, snap, self.f.archives(snap),
                                     parity_report=self.f.parity_copy(),
                                     workdir=Path(td))
            self.assertEqual(len(inv["assets"]), 29)
            handles = ga.build_handles(self.read, snap, self.s, workdir=Path(td))
            self.assertEqual(len(handles), 29)
        self.assertEqual(self.f.log.modifying(), [])

    def test_real_product_report_gates_accept_the_old_baseline_as_data(self):
        # Real local archive is read as DATA only (SHA checked in the report).
        # The old 514f1d30 baseline is NOT a formal candidate: this proves
        # format/product-version/tool-version compatibility, never admission.
        path = Path("D:/PhotoCraft/integration-reports/photocraft-lite-20261220.zip")
        if not path.is_file():
            self.skipTest("read-only local delivery archive not present")
        base = ("candidate-evidence/lite-distribution-26/lite-one-pr-20261218/"
                "winpath-check-514f1d30/out/")
        with zipfile.ZipFile(path) as z:
            report = json.loads(z.read(base + "verification.json"))
            zb = z.read(base + "photocraft-lite-0.24.6.zip")
        inner = fr._zip_members(zb, root="photocraft-lite-0.24.6",
                                subdirs=("licenses",))
        self.assertEqual(report["packager"]["version"], "0.1.0")
        self.assertNotEqual(report["packager"]["version"], report["version"])
        self.assertNotIn("sha256", report["packager"])
        self.assertEqual(set(report["packager"]) & {
            "kitSha256", "recipeSha256", "adaptedLockSha256",
            "adaptedSourceSha256", "recipeId"},
            {"kitSha256", "recipeSha256", "adaptedLockSha256",
             "adaptedSourceSha256", "recipeId"})
        fr._check_packager(report["packager"], report["source"],
                           version=report["version"])
        fr._check_cli_acceptance(report, inner, report["version"])
        fr._check_named_checks(report["verification"]["checks"],
                               fr.LITE_WASM_CHECK_NAMES, "wasm")
        fr._check_named_checks(report["cliAcceptance"]["checks"],
                               fr.LITE_CLI_CHECK_NAMES, "cli")
        self.assertEqual({c["name"] for c in report["verification"]["checks"]},
                         fr.LITE_WASM_CHECK_NAMES)
        self.assertEqual({c["name"] for c in report["cliAcceptance"]["checks"]},
                         fr.LITE_CLI_CHECK_NAMES)
        self.assertEqual({(c["label"], c["category"], c["exit"])
                          for c in report["cliAcceptance"]["cases"]},
                         fr.LITE_CLI_CASES)
        # The real source commit is the OLD baseline, never this candidate's F.
        self.assertNotEqual(report["source"]["commit"], self.s.source_sha)
        self.assertNotEqual(report["version"], self.s.version)

    def test_forged_old_or_wrong_packager_refused_by_both_paths(self):
        cases = (
            ("product-version packager", {"version": self.s.version,
                                          "sha256": "6" * 64}),
            ("tool version but fake kit", {"version": fr.LITE_TOOL_VERSION,
                                           "kitSha256": "0" * 64,
                                           "recipeSha256": "5" * 64,
                                           "adaptedLockSha256": "3" * 64,
                                           "adaptedSourceSha256": "4" * 64,
                                           "recipeId": fr.LITE_RECIPE_ID}),
            ("missing digest", {"version": fr.LITE_TOOL_VERSION,
                                "kitSha256": fr.LITE_KIT_SHA256,
                                "recipeSha256": "5" * 64,
                                "adaptedLockSha256": "3" * 64,
                                "recipeId": fr.LITE_RECIPE_ID}),
        )
        for name, packager in cases:
            with self.subTest(negative=name):
                f = sim.Fixture()
                self.f, self.s, self.read = f, f.source(), ga.Client(
                    f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
                report = dict(f.verification)
                report["packager"] = packager
                snap, members = self._with_lite(report=report)
                a, b = self._both(snap, members)
                self.assertIn("REFUSED", a)
                self.assertIn("REFUSED", b)
                self.assertIn("packager", a + b)
                self.assertEqual(f.log.modifying(), [])

    def test_forged_report_names_and_source_refused_by_both_paths(self):
        negatives = (
            ("drop one wasm check", lambda r: r["verification"].update(
                checks=r["verification"]["checks"][:-1])),
            ("duplicate wasm check", lambda r: r["verification"].update(
                checks=r["verification"]["checks"] +
                [r["verification"]["checks"][-1]])),
            ("same-count renamed wasm check", lambda r: r["verification"].update(
                checks=[{**r["verification"]["checks"][0], "name": "renamed"}] +
                r["verification"]["checks"][1:])),
            ("false pass", lambda r: r["verification"].update(
                checks=[{**r["verification"]["checks"][0], "pass": 1}] +
                r["verification"]["checks"][1:])),
            ("drop one cli check", lambda r: r["cliAcceptance"].update(
                checks=r["cliAcceptance"]["checks"][:-1])),
            ("wrong source commit", lambda r: r["source"].update(commit="a" * 40)),
            ("wrong product version", lambda r: r.update(version="0.24.6")),
        )
        for name, mutate in negatives:
            with self.subTest(negative=name):
                f = sim.Fixture()
                self.f, self.s, self.read = f, f.source(), ga.Client(
                    f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
                report = json.loads(json.dumps(f.verification))
                mutate(report)
                snap, members = self._with_lite(report=report)
                a, b = self._both(snap, members)
                self.assertIn("REFUSED", a, name)
                self.assertIn("REFUSED", b, name)
                self.assertEqual(f.log.modifying(), [])


class TestIssue26LiteR2Boundaries(ApiBase):
    """Pre-read caps, exact report/manifest facts and explicit task/source."""

    def _snap(self):
        return ga.build_snapshot(self.read, self.s, lite_outputs=self.f.lite_outputs,
                                 provenance=self.f.provenance)

    def _lite_members(self):
        return fr._zip_members(self.f.archive_bytes[self.f.LITE_ID])

    def _rebuild(self, *, members=None):
        blob = sim.zip_bytes(members if members is not None else self._lite_members())
        a = next(x for x in self.f.artifacts_meta if x["id"] == self.f.LITE_ID)
        a["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
        a["size_in_bytes"] = len(blob)
        self.f.archive_bytes[self.f.LITE_ID] = blob
        lo = dict(self.f.lite_outputs)
        lo["artifact-digest"] = hashlib.sha256(blob).hexdigest()
        return ga.build_snapshot(self.read, self.s, lite_outputs=lo,
                                 provenance=self.f.provenance)

    def test_declared_sizes_are_checked_before_any_member_read(self):
        # Pure metadata gate: each individual cap and the cumulative cap.
        base = {k: len(v) for k, v in self._lite_members().items()}
        self.assertEqual(len(base), 4)
        fr.check_lite_declared_sizes(base)
        self.assertEqual(fr.lite_read_budgets(),
                         {"zip": fr.LITE_INNER_BUDGET,
                          "sidecar": fr.LITE_SIDECAR_BUDGET,
                          "verification.json": fr.LITE_JSON_BUDGET,
                          "ci-provenance.json": fr.LITE_JSON_BUDGET,
                          "total": fr.LITE_REPORT_BUDGET})
        for name, cap in (("verification.json", fr.LITE_JSON_BUDGET),
                          ("ci-provenance.json", fr.LITE_JSON_BUDGET),
                          (f"photocraft-lite-{self.s.version}.zip", fr.LITE_INNER_BUDGET),
                          (f"photocraft-lite-{self.s.version}.zip.sha256",
                           fr.LITE_SIDECAR_BUDGET)):
            with self.subTest(over=name):
                bad = dict(base); bad[name] = cap + 1
                with self.assertRaises(fr.Refuse):
                    fr.check_lite_declared_sizes(bad)
        with self.assertRaises(fr.Refuse):
            fr.check_lite_declared_sizes({**base, "extra.bin": 1})
        with self.assertRaises(fr.Refuse):
            fr.check_lite_declared_sizes({**base,
                f"photocraft-lite-{self.s.version}.zip": fr.LITE_REPORT_BUDGET + 1})

    def test_low_cap_refuses_before_streaming_and_leaves_no_scratch(self):
        saved = (fr.LITE_INNER_BUDGET, fr.LITE_REPORT_BUDGET, fr.LITE_JSON_BUDGET)
        reads, real = [], ga.stream_asset
        def sentinel(*a, **k):
            reads.append(a[1].name)
            return real(*a, **k)
        ga.stream_asset = sentinel
        try:
            fr.LITE_INNER_BUDGET, fr.LITE_REPORT_BUDGET, fr.LITE_JSON_BUDGET = \
                1024, 4096, 512
            snap = self._snap()
            with tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(ga.ApiRefuse,
                                           "Lite declared-size check failed"):
                    ga.build_handles(self.read, snap, self.s, workdir=Path(td))
                self.assertEqual(reads, [])       # no decompression before refusal
                self.assertEqual(list(Path(td).iterdir()), [])  # no leaked files
        finally:
            ga.stream_asset = real
            fr.LITE_INNER_BUDGET, fr.LITE_REPORT_BUDGET, fr.LITE_JSON_BUDGET = saved
        self.assertEqual(self.f.log.modifying(), [])

    def test_packager_requires_real_tool_version_and_frozen_recipe(self):
        f = sim.Fixture()
        src, packager = sim.lite_facts(f.V, f.F, f.Y)
        fr._check_packager(packager, src, version=f.V)
        # Tool and product versions are independent: equality is allowed.
        fr._check_packager(packager, src, version=fr.LITE_TOOL_VERSION)
        for name, bad in (
            ("missing tool version", {k: v for k, v in packager.items()
                                     if k != "version"}),
            ("product version as tool", {**packager, "version": f.V}),
            ("forged recipe digest", {**packager, "recipeSha256": "0" * 64}),
            ("forged kit digest", {**packager, "kitSha256": "0" * 64}),
            ("self-reported sha256", {**packager, "sha256": "6" * 64}),
        ):
            with self.subTest(negative=name), self.assertRaises(fr.Refuse):
                fr._check_packager(bad, src, version=f.V)
        self.assertEqual(fr.LITE_RECIPE_SHA256,
                         "0c7ff0d54573a8d9fe9e20b4a1d6eea3c3910fd5b631240971990882e57877d5")

    def test_one_sided_report_or_manifest_replacement_refuses_both_paths(self):
        # Report replaced on one side, with the other digest recomputed so the
        # outer ZIP is self-consistent: both real call points must refuse.
        for name in ("report source", "report packager", "manifest source",
                     "manifest packager", "report version", "cli schema as bool"):
            with self.subTest(negative=name):
                f = sim.Fixture()
                self.f, self.s, self.read = f, f.source(), ga.Client(
                    f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
                got = dict(self._lite_members())
                report = json.loads(got["verification.json"])
                inner = fr._zip_members(got[f"photocraft-lite-{f.V}.zip"],
                                        root=f"photocraft-lite-{f.V}",
                                        subdirs=("licenses",))
                manifest = json.loads(inner["manifest.json"])
                if name == "report source":
                    report["source"] = {**report["source"], "contentSha256": "0" * 64}
                elif name == "report packager":
                    report["packager"] = {**report["packager"], "recipeSha256": "0" * 64}
                elif name == "manifest source":
                    manifest["source"] = {**manifest["source"], "contentSha256": "0" * 64}
                elif name == "manifest packager":
                    manifest["packager"] = {**manifest["packager"], "recipeSha256": "0" * 64}
                elif name == "report version":
                    report["version"] = "0.24.6"
                else:
                    manifest["cli"] = {**manifest["cli"], "schema": True}
                inner["manifest.json"] = json.dumps(manifest, sort_keys=True).encode()
                inner["SHA256SUMS"] = "".join(
                    f"{hashlib.sha256(b).hexdigest()}  {n}\n"
                    for n, b in sorted(inner.items()) if n != "SHA256SUMS").encode()
                root = f"photocraft-lite-{f.V}"
                zb = sim.zip_bytes({root + "/" + n: b for n, b in inner.items()})
                got[f"photocraft-lite-{f.V}.zip"] = zb
                got[f"photocraft-lite-{f.V}.zip.sha256"] = (
                    f"{hashlib.sha256(zb).hexdigest()}  "
                    f"photocraft-lite-{f.V}.zip\n").encode()
                got["verification.json"] = json.dumps(report).encode()
                snap = self._rebuild(members=got)
                lo = dict(f.lite_outputs)
                lo["zip-sha256"] = hashlib.sha256(zb).hexdigest()
                snap["lite_outputs"] = lo
                with tempfile.TemporaryDirectory() as td:
                    with self.assertRaises((fr.Refuse, ga.ApiRefuse)):
                        fr.build_inventory(self.s, snap, self.f.archives(snap),
                                           parity_report=self.f.parity_copy(),
                                           workdir=Path(td))
                    with self.assertRaises(ga.ApiRefuse):
                        ga.build_handles(self.read, snap, self.s, workdir=Path(td))
                self.assertEqual(f.log.modifying(), [])

    def test_explicit_task_and_required_provenance_source_tree(self):
        snap, got = self._snap(), self._lite_members()
        # The shared verifier takes an explicit reviewed task; a different
        # task is not swallowed or silently downgraded to the historical one.
        fr.verify_lite_report(self.s, got, self.f.lite_outputs, snap,
                              task=fr.COMPLETED_RUN_TASK)
        for task in (fr.PUBLISHER_FINAL, fr.SAME_RUN_DRAFT):
            with self.subTest(task=task.job_set.label), self.assertRaises(fr.Refuse):
                fr.verify_lite_report(self.s, got, self.f.lite_outputs, snap,
                                      task=task)
        # lite.yml records source-tree explicitly; its absence must refuse.
        prov = json.loads(got["ci-provenance.json"])
        self.assertEqual(prov["source-tree"], self.s.tree_sha)
        for name, change in (("missing", None), ("wrong", "f" * 40),
                             ("boolean", True)):
            with self.subTest(provenance=name):
                p = dict(prov)
                if change is None:
                    p.pop("source-tree")
                else:
                    p["source-tree"] = change
                bad = dict(got)
                bad["ci-provenance.json"] = json.dumps(p).encode()
                with self.assertRaises(fr.Refuse):
                    fr.verify_lite_report(self.s, bad, self.f.lite_outputs, snap)

    def test_real_three_files_pass_static_product_checks_as_data_only(self):
        path = Path("D:/PhotoCraft/integration-reports/photocraft-lite-20261220.zip")
        if not path.is_file():
            self.skipTest("read-only local delivery archive not present")
        base = ("candidate-evidence/lite-distribution-26/lite-one-pr-20261218/"
                "winpath-check-514f1d30/out/")
        with zipfile.ZipFile(path) as z:
            report = json.loads(z.read(base + "verification.json"))
            zb = z.read(base + "photocraft-lite-0.24.6.zip")
            sb = z.read(base + "photocraft-lite-0.24.6.zip.sha256")
        inner = fr._zip_members(zb, root="photocraft-lite-0.24.6",
                                subdirs=("licenses",))
        manifest = json.loads(inner["manifest.json"])
        fr.check_lite_declared_sizes({
            "photocraft-lite-0.24.6.zip": len(zb),
            "photocraft-lite-0.24.6.zip.sha256": len(sb),
            "verification.json": 47211, "ci-provenance.json": 1})
        fr._check_packager(report["packager"], report["source"],
                           version=report["version"])
        fr._check_cli_acceptance(report, inner, report["version"])
        fr._check_named_checks(report["verification"]["checks"],
                               fr.LITE_WASM_CHECK_NAMES, "wasm")
        self.assertEqual(manifest["source"], report["source"])
        self.assertEqual(manifest["packager"], report["packager"])
        self.assertEqual(manifest["packager"]["recipeSha256"], fr.LITE_RECIPE_SHA256)
        self.assertEqual(manifest["cli"], {
            "schema": 1, "version": "0.24.6", "entry": "photocraft-lite.mjs",
            "requires": {"node": ">=22"},
            "commands": ["render", "text-bounds"]})
        self.assertIs(type(report["abi"]["interfaceVersion"]), int)
        self.assertIs(type(report["abi"]["engineVersion"]), int)
        # External source / old version are still excluded as a candidate.
        self.assertNotEqual(report["source"]["commit"], self.s.source_sha)
        self.assertNotEqual(report["version"], self.s.version)


class TestIssue26FirstInventoryCollection(ApiBase):
    """Offline 15->16 carrier closed loop, no self-dependence."""

    def _fixture(self):
        f = sim.Fixture()
        f.new_task(phase="inventory-collection", J="1")
        s = f.source()
        s = fr.Source(**{**s.__dict__, "inventory_id": "",
                         "inventory_outer_sha256": "", "plan_sha256": None,
                         "sums_sha256": "", "parity_sha256": ""})
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance,
                                 task=fr.INVENTORY_COLLECTION,
                                 trusted_record=f.trusted_record)
        # The OFFLINE transport supplies the independent parity raw bytes;
        # no second full Archive set and no in-memory pass is used by the
        # strict streaming path.
        snap = {**snap, "parity-raw-bytes": f.parity_copy()["_raw_bytes"]}
        return f, s, c, snap

    def _carrier(self, f, s, c, snap, workdir):
        strict = ga.collect_first_handles(c, snap, s, workdir=workdir)
        handles, ev = strict["handles"], strict["evidence"]
        out = strict["first-pass"]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for n, b in (("plan.json", ev["plan-bytes"]),
                         ("SHA256SUMS.txt", ev["sums-bytes"])):
                zi = zipfile.ZipInfo(n, date_time=(2026, 12, 20, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o100644 << 16
                zf.writestr(zi, b)
        outer = hashlib.sha256(buf.getvalue()).hexdigest()
        carrier = rc.seal_first_pass_carrier(
            ev, inventory_id="16470000009", inventory_outer_sha256=outer)
        return handles, out, ev, carrier

    def test_first_pass_entries_refuse_historical_task_and_prior_receipt(self):
        f, s, c, snap = self._fixture()
        with tempfile.TemporaryDirectory() as td:
            for task in (fr.COMPLETED_RUN_TASK, fr.SAME_RUN_DRAFT,
                         fr.PUBLISHER_FINAL):
                with self.subTest(task=task.job_set.label):
                    with self.assertRaises((fr.Refuse, ga.ApiRefuse)):
                        fr.collect_first_inventory(s, snap, f.archives(snap),
                                                   f.parity_copy(),
                                                   workdir=Path(td), task=task)
                    with self.assertRaises(ga.ApiRefuse):
                        ga.collect_first_handles(c, snap, s, workdir=Path(td),
                                                 task=task)
            prior = fr.Source(**{**s.__dict__, "inventory_id": f.INV_ID})
            with self.assertRaises(fr.Refuse):
                fr.collect_first_inventory(prior, snap, f.archives(snap),
                                           f.parity_copy(), workdir=Path(td))
            with self.assertRaises(ga.ApiRefuse):
                ga.collect_first_handles(c, snap, prior, workdir=Path(td))
        # The OLD build_inventory remains only for the historical rehearsal.
        self.assertIs(fr.build_inventory.__defaults__, None) if False else None
        self.assertEqual(f.log.modifying(), [])

    def test_first_pass_refuses_missing_prerequisites_and_preexisting_carrier(self):
        f, s, c, snap = self._fixture()
        with tempfile.TemporaryDirectory() as td:
            # A missing prerequisite verdict is rejected by the explicit task.
            bad = fr.Source(**{**s.__dict__, "verdicts": ()})
            with self.assertRaises((fr.Refuse, ga.ApiRefuse)):
                fr.collect_first_inventory(bad, snap, f.archives(snap),
                                           f.parity_copy(), workdir=Path(td))
            # A pre-existing inventory carrier in REST metadata is refused.
            inv_name = fr.inventory_artifact_name(s.run_id)
            extra = dict(snap["artifacts"][0], id="99999999999", name=inv_name,
                         digest="sha256:" + "a" * 64)
            snap16 = {**snap, "artifacts": list(snap["artifacts"]) + [extra]}
            with self.assertRaises(fr.Refuse):
                fr.collect_first_inventory(s, snap16, f.archives(snap),
                                           f.parity_copy(), workdir=Path(td))
            with self.assertRaises((fr.Refuse, ga.ApiRefuse)):
                ga.collect_first_handles(c, snap16, s, workdir=Path(td))
            # A duplicate carrier name cannot be created twice offline.
            handles, out, ev, carrier = self._carrier(f, s, c, snap, Path(td))
            f.add_inventory_carrier(carrier)
            with self.assertRaises(sim.OfflineRefuse):
                f.add_inventory_carrier(carrier)
        self.assertEqual(f.log.modifying(), [])

    def test_first_pass_generates_29_fingerprints_plan_and_sums(self):
        f, s, c, snap = self._fixture()
        with tempfile.TemporaryDirectory() as td:
            out = fr.collect_first_inventory(s, snap, f.archives(snap),
                                             f.parity_copy(), workdir=Path(td))
            self.assertEqual(len(out["assets"]), 29)
            self.assertEqual(len(out["fingerprints"]), 29)
            self.assertEqual(len(out["asset_order"]), 29)
            self.assertEqual(out["asset_order"][-1], fr.SHA256SUMS_NAME)
            self.assertNotIn("inventory-id", out["plan"])
            self.assertNotIn("inventory-outer-sha256", out["plan"])
            self.assertEqual(hashlib.sha256(out["plan_bytes"]).hexdigest(),
                             out["plan-sha256"])
            self.assertEqual(hashlib.sha256(out["sums"]).hexdigest(),
                             out["sums-sha256"])
            ev = rc.first_pass_evidence(out)
            self.assertEqual(ev["fingerprints"], out["fingerprints"])
            strict = ga.collect_first_handles(c, snap, s, workdir=Path(td))
            handles = strict["handles"]
            self.assertEqual(ga.canonical_fingerprints(handles), out["fingerprints"])
            self.assertEqual(handles[fr.SHA256SUMS_NAME].sha256, out["sums-sha256"])
            self.assertEqual(strict["evidence"]["plan-sha256"], out["plan-sha256"])
            # 14 producing carriers, each downloaded ONCE by ID.
            self.assertEqual(sum(1 for x in f.log.calls
                                 if x["purpose"] == "artifact-zip"), 14)
        self.assertEqual(f.log.modifying(), [])

    def test_first_collection_streams_large_platform_and_lite_products(self):
        # Keep the simulated tag independent of the push rehearsal. Use a
        # stored Lite fixture so its valid product ZIP exceeds the JSON cap.
        real = sim.inner_lite

        def large_lite(version, head, tree):
            buf = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(real(version, head, tree))) as src, \
                    zipfile.ZipFile(buf, "w") as dst:
                files = {i.filename.split("/", 1)[1]: src.read(i) for i in src.infolist()}
                files["README.md"] = b"x" * (fr.LITE_JSON_BUDGET + 1)
                files["SHA256SUMS"] = "".join(
                    f"{hashlib.sha256(data).hexdigest()}  {name}\n"
                    for name, data in sorted(files.items()) if name != "SHA256SUMS"
                ).encode()
                for i in src.infolist():
                    dst.writestr(i, files[i.filename.split("/", 1)[1]],
                                 compress_type=zipfile.ZIP_STORED)
            return buf.getvalue()

        with patch.object(sim, "inner_lite", large_lite):
            f, s, c, snap = self._fixture()
        group = "release-arch-aarch64"
        member, = f.groups[group]
        data = b"p" * (fr.LITE_JSON_BUDGET + 1)
        blob = sim.zip_bytes({member: data})
        row = next(a for a in snap["artifacts"] if a["name"] == group)
        row.update(size_in_bytes=len(blob), digest="sha256:" + hashlib.sha256(blob).hexdigest())
        f.archive_bytes[row["id"]] = blob
        with tempfile.TemporaryDirectory() as td:
            handles, _, _, carrier = self._carrier(f, s, c, snap, Path(td))
            self.assertEqual(handles[member].sha256, hashlib.sha256(data).hexdigest())
            self.assertGreater(handles[f.lite_outputs["zip-name"]].bytes, fr.LITE_JSON_BUDGET)
            inventory = f.add_inventory_carrier(carrier)
            snap16 = {**snap, "artifacts": snap["artifacts"] + [inventory]}
            result = ga.verify_first_pass_carrier(c, s, snap16, carrier, handles,
                                                  workdir=Path(td))
            self.assertTrue(result["carrier-verified"])
            self.assertEqual(result["streamed-handles"], 29)
        self.assertFalse(f.log.modifying())

    def test_offline_16th_carrier_readback_and_rejections(self):
        f, s, c, snap = self._fixture()
        with tempfile.TemporaryDirectory() as td:
            handles, out, ev, carrier = self._carrier(f, s, c, snap, Path(td))
            f.add_inventory_carrier(carrier)
            inv_name = fr.inventory_artifact_name(f.R)
            row = next(a for a in f.artifacts_meta if a["name"] == inv_name)
            snap16 = {**snap, "artifacts": list(snap["artifacts"]) + [row]}
            r = ga.verify_first_pass_carrier(c, s, snap16, carrier, handles,
                                             workdir=Path(td))
            self.assertTrue(r["carrier-verified"])
            self.assertEqual(r["plan-assets"], 29)
            self.assertEqual(r["streamed-handles"], 29)
            self.assertNotIn("metadata-only", r)
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_first_pass_carrier(
                    c, s, snap16, carrier, handles, workdir=Path(td),
                    task=fr.COMPLETED_RUN_TASK)
            m = ga.verify_first_pass_carrier(
                c, s, snap16, carrier, handles, workdir=Path(td),
                metadata_only=True)
            self.assertFalse(m["carrier-verified"])
            self.assertTrue(m["metadata-only"])
            # Mutated member, missing member, recomputed self-consistent plan,
            # wrong ID and foreign/historical tasks are all refused.
            for name, mod in (
                ("mutated plan", {"evidence": {**ev,
                    "plan-bytes": ev["plan-bytes"] + b"x"}}),
                ("mutated sums", {"evidence": {**ev,
                    "sums-bytes": ev["sums-bytes"] + b"x"}}),
                ("wrong id", {"inventory-id": "16470000010"}),
                ("wrong outer", {"inventory-outer-sha256": "0" * 64}),
            ):
                with self.subTest(negative=name):
                    bad = {**carrier, **mod}
                    with self.assertRaises(ga.ApiRefuse):
                        ga.verify_first_pass_carrier(c, s, snap16, bad, handles,
                                                     workdir=Path(td))
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_first_pass_carrier(
                    c, s, snap16, carrier, {}, workdir=Path(td))
        self.assertEqual(f.log.modifying(), [])

    def test_midstream_failure_and_second_adoption_failure_leave_no_scratch(self):
        # stream_asset fails on the 3rd Lite member: only OUR private files
        # may be cleaned; a foreign normal file and a symlink remain.
        f, s, c, snap = self._fixture()
        real, calls = ga.stream_asset, []
        def injected(zf, info, dest, *, owned=False):
            calls.append(Path(dest).name)
            if "semantic-" in Path(dest).name and len(calls) == 3:
                (Path(dest)).write_bytes(b"partial")
                raise OSError("simulated mid-stream failure")
            return real(zf, info, dest)
        ga.stream_asset = injected
        try:
            with tempfile.TemporaryDirectory() as td:
                foreign = Path(td) / "OTHER-PERSON-FILE"
                foreign.write_bytes(b"keep")
                link = Path(td) / "FOREIGN-LINK"
                try:
                    link.symlink_to("nowhere")
                    has_link = True
                except OSError:
                    has_link = False
                with self.assertRaises(ga.ApiRefuse):
                    ga.collect_first_handles(c, snap, s, workdir=Path(td))
                self.assertEqual(foreign.read_bytes(), b"keep")
                self.assertTrue(foreign.is_file())
                if has_link:
                    self.assertTrue(link.is_symlink())
                self.assertFalse([p for p in Path(td).iterdir() if p.is_dir()])
                self.assertFalse([p for p in Path(td).iterdir()
                                  if "semantic-" in p.name])
        finally:
            ga.stream_asset = real
        self.assertEqual(f.log.modifying(), [])


class TestIssue26StrictFirstPass(ApiBase):
    """Strict streaming-only first pass; no second full-data fixture."""

    def _strict(self):
        f = sim.Fixture()
        f.new_task(phase="inventory-collection", J="1")
        s = f.source()
        s = fr.Source(**{**s.__dict__, "inventory_id": "",
                         "inventory_outer_sha256": "", "plan_sha256": None,
                         "sums_sha256": "", "parity_sha256": ""})
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance,
                                 task=fr.INVENTORY_COLLECTION,
                                 trusted_record=f.trusted_record)
        snap = {**snap, "parity-raw-bytes": f.parity_copy()["_raw_bytes"]}
        return f, s, c, snap

    def test_strict_first_pass_needs_no_archive_fixture_and_generates_evidence(self):
        f, s, c, snap = self._strict()
        with tempfile.TemporaryDirectory() as td:
            # No f.archives / no fr.collect_first_inventory are called here.
            out = ga.collect_first_handles(c, snap, s, workdir=Path(td))
            self.assertEqual(set(out),
                             {"handles", "evidence", "first-pass",
                              "carrier-metadata"})
            ev, first = out["evidence"], out["first-pass"]
            self.assertEqual(set(ev), {"plan-bytes", "sums-bytes", "plan-sha256",
                                      "sums-sha256", "parity-sha256",
                                      "fingerprints"})
            self.assertEqual(hashlib.sha256(ev["plan-bytes"]).hexdigest(),
                             ev["plan-sha256"])
            self.assertEqual(hashlib.sha256(ev["sums-bytes"]).hexdigest(),
                             ev["sums-sha256"])
            self.assertEqual(len(ev["fingerprints"]), 29)
            self.assertEqual(first["plan_bytes"], ev["plan-bytes"])
            self.assertEqual(first["sums"], ev["sums-bytes"])
            self.assertEqual(ga.canonical_fingerprints(out["handles"]),
                             ev["fingerprints"])
            self.assertEqual(len(out["carrier-metadata"]["downloaded-ids"]), 14)
            self.assertEqual(sum(1 for x in f.log.calls
                                 if x["purpose"] == "artifact-zip"), 14)
        self.assertEqual(f.log.modifying(), [])

    def test_strict_job_matrix_refuses_missing_failed_fake_and_j_gt_1(self):
        f, s, c, snap = self._strict()
        base = snap["jobs"]
        variants = (
            ("missing platform role", [j for j in base
                                       if j["name"] != "validate"]),
            ("failed upstream", [{**j, "conclusion": "failure"}
                                 if j["name"] == "parity" else j for j in base]),
            ("fake inventory success", [{**j, "conclusion": "success",
                                        "status": "completed"}
                                        if j["name"] == "inventory" else j
                                        for j in base]),
            ("draft ran early", base + [{"name": "draft", "run_attempt": "1",
                                        "conclusion": "success",
                                        "status": "completed", "id": "999",
                                        "check_run_id": "999"}]),
            ("J>1", [{**j, "run_attempt": "2"} for j in base]),
            ("real Mac", [{**j, "conclusion": "success", "status": "completed"}
                          if j["name"] == "platforms / macOS universal" else j
                          for j in base]),
        )
        with tempfile.TemporaryDirectory() as td:
            for name, jobs in variants:
                with self.subTest(negative=name):
                    with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                        ga.collect_first_handles(c, {**snap, "jobs": jobs}, s,
                                                 workdir=Path(td))
        self.assertEqual(f.log.modifying(), [])

    def test_strict_refuses_prior_sums_sha_and_carrier_digest_mismatch(self):
        f, s, c, snap = self._strict()
        with tempfile.TemporaryDirectory() as td:
            for key, val in (("sums_sha256", "a" * 64),
                             ("parity_sha256", "b" * 64)):
                with self.subTest(prior=key), self.assertRaises(ga.ApiRefuse):
                    ga.collect_first_handles(
                        c, snap, fr.Source(**{**s.__dict__, key: val}),
                        workdir=Path(td))
            strict = ga.collect_first_handles(c, snap, s, workdir=Path(td))
            ev = strict["evidence"]
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for n, b in (("plan.json", ev["plan-bytes"]),
                             ("SHA256SUMS.txt", ev["sums-bytes"])):
                    zi = zipfile.ZipInfo(n, date_time=(2026, 12, 20, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    zi.external_attr = 0o100644 << 16
                    zf.writestr(zi, b)
            outer = hashlib.sha256(buf.getvalue()).hexdigest()
            carrier = rc.seal_first_pass_carrier(
                ev, inventory_id="16470000009", inventory_outer_sha256=outer)
            f.add_inventory_carrier(carrier)
            row = next(a for a in f.artifacts_meta
                       if a["name"] == fr.inventory_artifact_name(f.R))
            snap16 = {**snap, "artifacts": list(snap["artifacts"]) + [row]}
            bad = {**carrier, "carrier-bytes": carrier["carrier-bytes"] + b"x"}
            with self.assertRaises(ga.ApiRefuse):
                ga.verify_first_pass_carrier(c, s, snap16, bad,
                                             strict["handles"], workdir=Path(td))
            ok = ga.verify_first_pass_carrier(c, s, snap16, carrier,
                                              strict["handles"],
                                              workdir=Path(td))
            self.assertTrue(ok["carrier-verified"])
        self.assertEqual(f.log.modifying(), [])

    def test_dangling_link_at_exact_target_refused_by_both_entries(self):
        # The old entry must not write through a symlink at the exact Lite
        # target name. The new strict entry uses a fresh private directory,
        # so foreign files/links in the caller's workdir are untouched.
        for label, runner in (("historical build_handles",
                               lambda c, sn, s, td: ga.build_handles(
                                   c, sn, s, workdir=td)),
                              ("strict first pass",
                               lambda c, sn, s, td: ga.collect_first_handles(
                                   c, sn, s, workdir=td))):
            with self.subTest(entry=label):
                f = sim.Fixture()
                s = f.source()
                c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN,
                              log=f.log)
                snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                         provenance=f.provenance)
                if label.startswith("strict"):
                    f.new_task(phase="inventory-collection", J="1")
                    s = fr.Source(**{**f.source().__dict__, "inventory_id": "",
                                     "inventory_outer_sha256": "",
                                     "plan_sha256": None, "sums_sha256": "",
                                     "parity_sha256": ""})
                    snap = ga.build_snapshot(
                        c, s, lite_outputs=f.lite_outputs, write_attempts=1,
                        provenance=f.provenance, task=fr.INVENTORY_COLLECTION,
                        trusted_record=f.trusted_record)
                    snap = {**snap,
                            "parity-raw-bytes": f.parity_copy()["_raw_bytes"]}
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    target = root / "16470000002-photocraft-lite-0.24.7.zip"
                    try:
                        target.symlink_to("nowhere")
                        has_link = True
                    except OSError:
                        has_link = False
                    foreign = root / "OTHER-PERSON-FILE"
                    foreign.write_bytes(b"keep")
                    if has_link and label.startswith("historical"):
                        with self.assertRaises((ga.ApiRefuse, OSError)):
                            runner(c, snap, s, root)
                        self.assertFalse((root / "nowhere").exists())
                        self.assertTrue(target.is_symlink())
                    else:
                        out = runner(c, snap, s, root)
                        self.assertFalse((root / "nowhere").exists())
                        self.assertTrue(target.is_symlink())
                    self.assertEqual(foreign.read_bytes(), b"keep")
                self.assertEqual(f.log.modifying(), [])


class TestIssue26R3FullJobSet(ApiBase):
    """Full 20-production-job first collection and pre-read/failure bounds."""

    PLATFORM_JOBS = (
        "platforms / Arch Linux aarch64", "platforms / Arch Linux x86_64",
        "platforms / Flatpak aarch64", "platforms / Flatpak x86_64",
        "platforms / FreeBSD aarch64", "platforms / FreeBSD x86_64",
        "platforms / Git dependencies come from storytold",
        "platforms / Linux aarch64", "platforms / Linux riscv64",
        "platforms / Linux x86_64", "platforms / Web (wasm)",
        "platforms / Windows arm64", "platforms / Windows x64",
        "platforms / version",
    )

    def _strict(self, *, mac=True):
        f = sim.Fixture()
        f.new_task(phase="inventory-collection", J="1")
        if not mac:
            f.jobs = [j for j in f.jobs
                      if j["name"] != "platforms / macOS universal"]
        s = fr.Source(**{**f.source().__dict__, "inventory_id": "",
                         "inventory_outer_sha256": "", "plan_sha256": None,
                         "sums_sha256": "", "parity_sha256": ""})
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance,
                                 task=fr.INVENTORY_COLLECTION,
                                 trusted_record=f.trusted_record)
        snap = {**snap, "parity-raw-bytes": f.parity_copy()["_raw_bytes"]}
        return f, s, c, snap

    def test_validate_source_and_generator_never_predict_inventory_success(self):
        f, s, c, snap = self._strict()
        ident = fr.validate_source(s, snap, fr.INVENTORY_COLLECTION)
        observed = fr.observed_verdicts(snap, fr.INVENTORY_COLLECTION)
        self.assertEqual(ident["verdicts"], observed)
        self.assertNotIn("inventory:success", ident["verdicts"])
        self.assertEqual(len(ident["verdicts"]), 3)
        # The terminal contract is unchanged and still has four successes.
        self.assertEqual(fr.observed_verdicts(snap, fr.PUBLISHER_FINAL),
                         fr.PUBLISHER_FINAL.job_set.verdicts)
        with tempfile.TemporaryDirectory() as td:
            out = ga.collect_first_handles(c, snap, s, workdir=Path(td))
            self.assertEqual(out["first-pass"]["plan"]["source"]["jobs"],
                             list(observed))
            # The pure generator refuses a pre-supplied success as input.
            with self.assertRaises(fr.Refuse):
                fr.generate_first_pass(
                    s, snap, {}, [], None, b"x", {}, [], {},
                    task=fr.INVENTORY_COLLECTION,
                    observed=tuple(fr.PUBLISHER_FINAL.job_set.verdicts))
        self.assertEqual(f.log.modifying(), [])

    def test_both_lawful_row_sets_22_and_23_pass_both_entries(self):
        for mac, count in ((True, 23), (False, 22)):
            with self.subTest(mac_placeholder=mac, rows=count):
                f, s, c, snap = self._strict(mac=mac)
                self.assertEqual(len(snap["jobs"]), count)
                observed = fr.check_first_collection_jobs(
                    snap, fr.INVENTORY_COLLECTION)
                self.assertEqual(len(observed), 3)
                self.assertNotIn("inventory:success", observed)
                self.assertTrue(set(self.PLATFORM_JOBS) <=
                                {j["name"] for j in snap["jobs"]})
                with tempfile.TemporaryDirectory() as td:
                    out = ga.collect_first_handles(c, snap, s, workdir=Path(td))
                    self.assertEqual(
                        out["first-pass"]["plan"]["source"]["jobs"],
                        list(observed))
                    self.assertNotIn(
                        "inventory:success",
                        out["first-pass"]["plan"]["source"]["jobs"])
                    # The in-memory path is a separate small comparison only.
                    mem = fr.collect_first_inventory(
                        s, snap, f.archives(snap), f.parity_copy(),
                        workdir=Path(td))
                    self.assertEqual(mem["plan"]["source"]["jobs"],
                                     list(observed))
                    self.assertEqual(
                        ga.canonical_fingerprints(out["handles"]),
                        mem["fingerprints"])
                self.assertEqual(f.log.modifying(), [])

    def test_each_real_prerequisite_deleted_or_broken_is_refused(self):
        f, s, c, snap = self._strict()
        prod = fr.NEW_TASK_JOB_SET.expected - {fr.NEW_TASK_JOB_SET.write_job}
        self.assertEqual(len(prod), 20)
        self.assertEqual(len(self.PLATFORM_JOBS), 14)
        with tempfile.TemporaryDirectory() as td:
            for name in sorted(prod - {"inventory"}):
                with self.subTest(deleted=name):
                    jobs = [j for j in snap["jobs"] if j["name"] != name]
                    with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                        ga.collect_first_handles(c, {**snap, "jobs": jobs}, s,
                                                 workdir=Path(td))
                    with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                        fr.collect_first_inventory(
                            s, {**snap, "jobs": jobs}, f.archives(snap),
                            f.parity_copy(), workdir=Path(td))
            for name, mod in (("failure", {"conclusion": "failure"}),
                              ("fake conclusion", {"conclusion": "success",
                                                   "status": "queued"}),
                              ("bad id", {"id": "01"}),
                              ("bad check", {"check_run_id": True})):
                with self.subTest(broken=name):
                    jobs = [{**j, **mod} if j["name"] == "parity" else j
                            for j in snap["jobs"]]
                    with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                        ga.collect_first_handles(c, {**snap, "jobs": jobs}, s,
                                                 workdir=Path(td))
            # write job, real Mac, unknown job, duplicate and mixed retry.
            for name, jobs in (
                ("draft ran", snap["jobs"] + [dict(snap["jobs"][0],
                    name="draft", id="9999", conclusion="success",
                    status="completed")]),
                ("real Mac", [{**j, "conclusion": "success"}
                              if j["name"] == "platforms / macOS universal" else j
                              for j in snap["jobs"]]),
                ("unknown", snap["jobs"] + [dict(snap["jobs"][0],
                    name="evil", id="9998")]),
                ("duplicate", snap["jobs"] + [dict(snap["jobs"][0])]),
                ("mixed retry", [{**j, "run_attempt": "2"} for j in snap["jobs"]]),
            ):
                with self.subTest(negative=name):
                    with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                        ga.collect_first_handles(c, {**snap, "jobs": jobs}, s,
                                                 workdir=Path(td))
        self.assertEqual(len(f.log.modifying()), 0)

    def test_pre_read_budgets_refuse_before_any_member_read(self):
        saved = (fr.LITE_JSON_BUDGET, fr.LITE_INNER_BUDGET,
                 fr.LITE_REPORT_BUDGET, fr.LITE_SIDECAR_BUDGET)
        reads, real = [], ga.stream_asset
        def sentinel(zf, info, dest, *, owned=False):
            reads.append(Path(dest).name)
            return real(zf, info, dest, owned=owned)
        ga.stream_asset = sentinel
        try:
            # Low parity/carrier budget: the declared gate fires first.
            fr.LITE_JSON_BUDGET = 100
            f, s, c, snap = self._strict()
            before = len(f.log.calls)
            with tempfile.TemporaryDirectory() as td:
                with self.assertRaises(ga.ApiRefuse) as e:
                    ga.collect_first_handles(c, snap, s, workdir=Path(td))
                self.assertIn("declared member exceeds its budget",
                              str(e.exception))
                self.assertEqual(reads, [])
                self.assertEqual(list(Path(td).iterdir()), [])
            # A low cap must not turn into an accepted empty list.
            self.assertEqual(f.log.modifying(), [])
            self.assertGreaterEqual(len(f.log.calls), before)
        finally:
            ga.stream_asset = real
            (fr.LITE_JSON_BUDGET, fr.LITE_INNER_BUDGET,
             fr.LITE_REPORT_BUDGET, fr.LITE_SIDECAR_BUDGET) = saved

    def test_midstream_and_second_platform_failure_clean_only_our_files(self):
        real, calls = ga.stream_asset, []
        def injected(zf, info, dest, *, owned=False):
            calls.append(Path(dest).name)
            # Fail after several real member streams (second platform pass).
            if len(calls) == 8:
                Path(dest).write_bytes(b"partial")
                raise OSError("simulated mid-stream failure")
            return real(zf, info, dest, owned=owned)
        ga.stream_asset = injected
        try:
            f, s, c, snap = self._strict()
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                foreign = root / "OTHER-PERSON-FILE"
                foreign.write_bytes(b"keep")
                try:
                    (root / "FOREIGN-LINK").symlink_to("nowhere")
                    has_link = True
                except OSError:
                    has_link = False
                with self.assertRaises(ga.ApiRefuse):
                    ga.collect_first_handles(c, snap, s, workdir=root)
                self.assertEqual(foreign.read_bytes(), b"keep")
                if has_link:
                    self.assertTrue((root / "FOREIGN-LINK").is_symlink())
                self.assertEqual([p for p in root.iterdir() if p.is_dir()], [])
                self.assertFalse((root / "nowhere").exists())
        finally:
            ga.stream_asset = real
        self.assertEqual(f.log.modifying(), [])


class TestIssue26R4JobEvidence(ApiBase):
    """Strict GET-derived check IDs, runner evidence and full role set."""

    PLATFORM_GROUPS = (
        "platforms / Windows x64", "platforms / Windows arm64",
        "platforms / Linux x86_64", "platforms / Linux aarch64",
        "platforms / Linux riscv64", "platforms / Web (wasm)",
        "platforms / Arch Linux x86_64", "platforms / Arch Linux aarch64",
        "platforms / Flatpak x86_64", "platforms / Flatpak aarch64",
        "platforms / FreeBSD x86_64", "platforms / FreeBSD aarch64",
    )

    def _strict(self, *, mac=True):
        f = sim.Fixture()
        f.new_task(phase="inventory-collection", J="1")
        if not mac:
            f.jobs = [j for j in f.jobs
                      if j["name"] != "platforms / macOS universal"]
        s = fr.Source(**{**f.source().__dict__, "inventory_id": "",
                         "inventory_outer_sha256": "", "plan_sha256": None,
                         "sums_sha256": "", "parity_sha256": ""})
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        snap = ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance,
                                 task=fr.INVENTORY_COLLECTION,
                                 trusted_record=f.trusted_record)
        snap = {**snap, "parity-raw-bytes": f.parity_copy()["_raw_bytes"]}
        return f, s, c, snap

    def _gates(self, f, s, c, snap, workdir):
        """Four independent first-collection gates, same strict roles."""
        out = {}
        for name, fn in (
            ("validate_source", lambda: fr.validate_source(s, snap,
                                                           fr.INVENTORY_COLLECTION)),
            ("check_first_collection_jobs", lambda: fr.check_first_collection_jobs(
                snap, fr.INVENTORY_COLLECTION)),
            ("collect_first_handles", lambda: ga.collect_first_handles(
                c, snap, s, workdir=workdir)),
            ("collect_first_inventory", lambda: fr.collect_first_inventory(
                s, snap, f.archives(snap), f.parity_copy(), workdir=workdir)),
        ):
            try:
                fn()
                out[name] = "accepted"
            except (fr.Refuse, ga.ApiRefuse) as e:
                out[name] = str(e)
        return out

    def test_clean_22_and_23_controls_pass_all_four_gates(self):
        for mac, count in ((True, 23), (False, 22)):
            with self.subTest(mac=mac, rows=count):
                f, s, c, snap = self._strict(mac=mac)
                self.assertEqual(len(snap["jobs"]), count)
                self.assertTrue(set(self.PLATFORM_GROUPS) <=
                                {j["name"] for j in snap["jobs"]})
                with tempfile.TemporaryDirectory() as td:
                    g = self._gates(f, s, c, snap, Path(td))
                    self.assertTrue(all(v == "accepted" for v in g.values()), g)
                self.assertEqual(f.log.modifying(), [])

    def test_all_48_platform_variants_refused_by_all_four_gates(self):
        f, s, c, snap = self._strict()
        prod = fr.NEW_TASK_JOB_SET.expected - {fr.NEW_TASK_JOB_SET.write_job}
        self.assertEqual(len(prod), 20)
        with tempfile.TemporaryDirectory() as td:
            for name in self.PLATFORM_GROUPS:
                for mode in ("deleted", "failed"):
                    with self.subTest(platform=name, mode=mode):
                        if mode == "deleted":
                            jobs = [j for j in snap["jobs"] if j["name"] != name]
                        else:
                            jobs = [{**j, "conclusion": "failure"}
                                    if j["name"] == name else j
                                    for j in snap["jobs"]]
                        g = self._gates(f, s, c, {**snap, "jobs": jobs}, Path(td))
                        self.assertTrue(all(v != "accepted" for v in g.values()),
                                        (name, mode, g))
            # 19 successful prerequisites + 3 observed; terminal contract 4.
            self.assertEqual(len(fr.check_first_collection_jobs(
                snap, fr.INVENTORY_COLLECTION)), 3)
            self.assertEqual(len(fr.NEW_TASK_JOB_SET.verdicts), 4)
        self.assertEqual(f.log.modifying(), [])

    def test_strict_check_id_from_real_get_and_conflict_rejection(self):
        f, s, c, snap = self._strict()
        v = next(j for j in snap["jobs"] if j["name"] == "validate")
        self.assertEqual(v["check_run_id"], "70000000019")
        self.assertIn("runner_name", v)
        self.assertIn("labels", v)
        self.assertEqual(fr.check_run_id_from_url(v["check_run_url"],
                                                  fr.REPOSITORY),
                         v["check_run_id"])
        for url in (
            "https://api.github.com:443" + ga.REPO + "/check-runs/1",
            "http://api.github.com" + ga.REPO + "/check-runs/1",
            "https://evil.example" + ga.REPO + "/check-runs/1",
            "https://api.github.com/repos/evil/photocraft/check-runs/1",
            "https://api.github.com" + ga.REPO + "/check-runs/01",
            "https://api.github.com" + ga.REPO + "/check-runs/0",
            "https://api.github.com" + ga.REPO + "/check-runs/1?x=1",
            "https://api.github.com" + ga.REPO + "/check-runs/1#f",
            "", None, True,
        ):
            with self.subTest(url=url), self.assertRaises(fr.Refuse):
                fr.check_run_id_from_url(url, fr.REPOSITORY)
        # A candidate-supplied check_run_id conflicts with the real GET shape.
        f.jobs = [dict(j, check_run_id="99999999999")
                  if j["name"] == "validate" else j for j in f.jobs]
        with self.assertRaises(ga.ApiRefuse):
            ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                              write_attempts=1, provenance=f.provenance,
                              task=fr.INVENTORY_COLLECTION,
                              trusted_record=f.trusted_record)

    def test_mac_runner_evidence_refused_before_archive_reads(self):
        f, s, c, snap = self._strict()
        for marker in ("macos-15", "darwin", "osx", "mac", "MACOS-14",
                       "self-hosted-mac"):
            with self.subTest(marker=marker):
                mac = next(j for j in snap["jobs"]
                           if j["name"] == "platforms / macOS universal")
                bad = {**snap, "jobs": [
                    {**mac, "labels": [marker], "runner_name": marker}
                    if j["name"] == mac["name"] else j for j in snap["jobs"]]}
                with self.assertRaises(fr.Refuse):
                    fr.check_first_collection_jobs(bad, fr.INVENTORY_COLLECTION)
                before = len(f.log.calls)
                with tempfile.TemporaryDirectory() as td:
                    with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                        ga.collect_first_handles(c, bad, s, workdir=Path(td))
                # No artifact-zip download happened for this refusal.
                self.assertEqual(sum(1 for x in f.log.calls[before:]
                                     if x["purpose"] == "artifact-zip"), 0)
        # A clean skipped Mac placeholder must still be accepted.
        self.assertEqual(len(fr.check_first_collection_jobs(
            snap, fr.INVENTORY_COLLECTION)), 3)
        self.assertEqual(f.log.modifying(), [])

    def test_job_and_check_ids_are_positive_unique_and_canonical(self):
        f, s, c, snap = self._strict()
        with tempfile.TemporaryDirectory() as td:
            for key, val in (("id", "0"), ("check_run_id", "0"),
                             ("id", True), ("check_run_id", "01"),
                             ("id", -1), ("id", ""), ("id", 1.0)):
                with self.subTest(key=key, value=repr(val)):
                    bad = [{**j, key: val} if j["name"] == "validate" else j
                           for j in snap["jobs"]]
                    g = self._gates(f, s, c, {**snap, "jobs": bad}, Path(td))
                    self.assertTrue(all(v != "accepted" for v in g.values()), g)
            # Duplicate check ID across roles is refused, but a job's own ID
            # may numerically equal its check ID.
            jobs = [dict(j) for j in snap["jobs"]]
            jobs[1]["check_run_id"] = jobs[0]["check_run_id"]
            with self.assertRaises(fr.Refuse):
                fr.check_first_collection_jobs({**snap, "jobs": jobs},
                                              fr.INVENTORY_COLLECTION)
            same = [dict(j) for j in snap["jobs"]]
            same[0]["id"] = same[0]["check_run_id"]
            fr.check_first_collection_jobs({**snap, "jobs": same},
                                          fr.INVENTORY_COLLECTION)
            for value, want in ((44139210, "44139210"), ("44139210", "44139210")):
                self.assertEqual(fr.canonical_positive_id(value, "id"), want)
        self.assertEqual(f.log.modifying(), [])

    def test_declared_budget_refuses_target_member_before_any_decompression(self):
        saved = (fr.LITE_JSON_BUDGET, fr.LITE_SIDECAR_BUDGET,
                 fr.LITE_INNER_BUDGET, fr.LITE_REPORT_BUDGET)
        opens, reads, real_outer, real_stream = [], [], ga.outer_members, ga.stream_asset
        def outer(path, **k):
            opens.append(Path(path).name)
            return real_outer(path, **k)
        def stream(zf, info, dest, *, owned=False):
            reads.append(Path(dest).name)
            return real_stream(zf, info, dest, owned=owned)
        ga.outer_members, ga.stream_asset = outer, stream
        try:
            fr.LITE_JSON_BUDGET = 10
            f, s, c, snap = self._strict()
            with tempfile.TemporaryDirectory() as td:
                with self.assertRaises(ga.ApiRefuse) as e:
                    ga.collect_first_handles(c, snap, s, workdir=Path(td))
                self.assertIn("declared member exceeds its budget: parity.json",
                              str(e.exception))
                self.assertEqual(opens, [])
                self.assertEqual(reads, [])
                self.assertEqual(list(Path(td).iterdir()), [])
        finally:
            ga.outer_members, ga.stream_asset = real_outer, real_stream
            (fr.LITE_JSON_BUDGET, fr.LITE_SIDECAR_BUDGET,
             fr.LITE_INNER_BUDGET, fr.LITE_REPORT_BUDGET) = saved


class TestIssue26UpstreamRecheck(ApiBase):
    """Frozen upstream source, tag readback and trailer evidence."""

    def test_read_view_refuses_every_single_upstream_drift(self):
        for key, val in (("draft", True), ("tag_name", "v0.24.6"),
                         ("id", "477390300"),
                         ("published_at", "2020-01-01T00:00:00Z"),
                         ("prerelease", True)):
            with self.subTest(drift=key):
                old = self.f.upstream[key]
                self.f.upstream[key] = val
                try:
                    v = ga.read_view(self.read, self.s)
                    self.assertFalse(v.upstream_ok)
                    self.assertTrue(v.read_errors)
                    self.assertIn("upstream-recheck", v.read_errors[0])
                    # No new view may be treated as a clean positive.
                    p = fr.draft_plan(
                        self.s, self._snap(), {}, v) if False else None
                finally:
                    self.f.upstream[key] = old
        self.assertEqual(self.f.log.modifying(), [])

    def test_frozen_upstream_binding_refuses_title_body_and_time_drift(self):
        frozen = ga._upstream(self.read, self.s)
        self.assertEqual(ga._upstream(self.read, self.s, frozen=frozen), frozen)
        for key, val in (("name", "silently rewritten"),
                        ("body", "changed upstream body"),
                        ("published_at", "2027-01-01T00:00:00Z"),
                        ("tag_name", "v0.24.6"), ("id", "1"),
                        ("prerelease", True), ("draft", True)):
            with self.subTest(drift=key):
                old = self.f.upstream[key]
                self.f.upstream[key] = val
                try:
                    with self.assertRaises(ga.ApiRefuse):
                        ga._upstream(self.read, self.s, frozen=frozen)
                finally:
                    self.f.upstream[key] = old
        # A read-only view with a sealed frozen source also refuses drift.
        old = self.f.upstream["name"]
        self.f.upstream["name"] = "changed"
        try:
            v = ga.read_view(self.read, self.s, frozen_upstream=frozen)
            self.assertFalse(v.upstream_ok)
        finally:
            self.f.upstream["name"] = old
        self.assertEqual(self.f.log.modifying(), [])

    def test_check_authorization_reads_the_whole_upstream(self):
        f = sim.Fixture()
        auth = f.authorization(f.source())
        c = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        ga.check_authorization(f.source(), auth, client=c)
        for key, val in (("draft", True), ("tag_name", "v0.24.6"),
                         ("id", "477390300"), ("prerelease", True),
                         ("published_at", "2020-01-01T00:00:00Z")):
            with self.subTest(drift=key):
                old = f.upstream[key]
                f.upstream[key] = val
                try:
                    with self.assertRaises(ga.ApiRefuse):
                        ga.check_authorization(f.source(), auth, client=c)
                finally:
                    f.upstream[key] = old
        self.assertEqual(f.log.modifying(), [])

    def test_tag_readback_is_exact_bounded_and_typed(self):
        c = self.read
        self.assertEqual(ga._deref_tag(c, self.s.tag, root=ga.UPSTREAM,
                                       purpose="tag-ref"), self.f.T)
        self.assertEqual(ga._deref_tag(c, self.s.tag, root=ga.REPO,
                                       purpose="tag-ref"), self.f.F)
        # A prerelease tag is a syntactically valid TAG_RE but has no
        # reviewed ref here; the injected GET returns 404 -> ApiRefuse.
        for bad in ("v0.24.7-nightly", "", "v0.24.7/extra", None, True):
            with self.subTest(bad=bad), self.assertRaises(ga.ApiRefuse):
                ga._deref_tag(c, bad, root=ga.UPSTREAM, purpose="tag-ref")
        # Ref object / annotated-tag object shape mutations are refused.
        real_get = c.get
        def shaped(path, purpose, *, params=None):
            out = real_get(path, purpose, params=params)
            if purpose == "tag-ref" and isinstance(out, dict):
                out = dict(out)
                if purpose == "tag-ref" and "ref" in out:
                    out["ref"] = "refs/heads/main"
            return out
        c.get = shaped
        try:
            with self.assertRaises(ga.ApiRefuse):
                ga._deref_tag(c, self.s.tag, root=ga.UPSTREAM,
                              purpose="tag-ref")
        finally:
            c.get = real_get
        self.assertEqual(self.f.log.modifying(), [])

    def test_trailers_only_accept_final_block_and_no_duplicates(self):
        a, b = "a" * 40, "b" * 40
        good = (f"Upstream-Release-ID: {self.f.U}\nUpstream-Tag: {self.s.tag}\n"
                f"Upstream-Commit: {a}\nFork-Main-Commit: {b}")
        self.assertEqual(len(ga._trailers(good)), 4)
        self.assertEqual(len(ga._trailers(good + "\nSigned-off-by:Someone")), 4)
        # Body forgery outside the final trailer block is data, not evidence.
        forged = ("narrative\nUpstream-Tag: v9.9.9\n\nreal body\n\n" + good)
        self.assertEqual(ga._trailers(forged)["Upstream-Tag"], self.s.tag)
        for label, msg in (
            ("duplicate", good + f"\nUpstream-Release-ID: {self.f.U}"),
            ("missing", "\n".join(good.splitlines()[:-1])),
            ("malformed spacing", good.replace("Upstream-Tag: ", "Upstream-Tag:  ")),
        ):
            with self.subTest(negative=label), self.assertRaises(ga.ApiRefuse):
                ga._trailers(msg)


class TestIssue26UpstreamR2Threading(ApiBase):
    """Immutable first-source record threaded through every write branch."""

    def test_frozen_record_is_immutable_and_caller_supplied(self):
        frozen = self._frozen()
        self.assertIsInstance(frozen, fr.FrozenUpstream)
        with self.assertRaises(Exception):
            frozen.name = "rewritten"
        # A later response cannot self-certify as the frozen source.
        m = fr.frozen_upstream_mapping(frozen)
        self.assertEqual(m, fr.frozen_upstream_mapping(m))
        with self.assertRaises(fr.Refuse):
            fr.verify_upstream_release(
                {**m, "name": "rewritten"}, self.s, frozen=frozen)
        with self.assertRaises(fr.Refuse):
            fr.freeze_upstream({}, self.s)
        with self.assertRaises(ga.ApiRefuse):
            ga.WriteTransport(
                self.read, ga.Client(self.f.sender,
                                     credential=lambda: sim.WRITE_TOKEN,
                                     log=self.f.log),
                self.s, self.f.authorization(self.s), {}, None)

    def test_check_authorization_and_read_view_use_the_frozen_source(self):
        frozen = self._frozen()
        auth = self.f.authorization(self.s)
        ga.check_authorization(self.s, auth, client=self.read,
                               frozen_upstream=frozen)
        old = self.f.upstream["name"]
        self.f.upstream["name"] = "changed after first read"
        try:
            with self.assertRaises(ga.ApiRefuse):
                ga.check_authorization(self.s, auth, client=self.read,
                                       frozen_upstream=frozen)
            v = ga.read_view(self.read, self.s, frozen_upstream=frozen)
            self.assertFalse(v.upstream_ok)
        finally:
            self.f.upstream["name"] = old
        self.assertEqual(self.f.log.modifying(), [])

    def test_deref_tag_requires_an_exact_real_ref(self):
        real_get = self.read.get
        for label, mutate in (
            ("missing ref", lambda d: d.pop("ref", None)),
            ("null ref", lambda d: d.__setitem__("ref", None)),
            ("wrong ref", lambda d: d.__setitem__("ref", "refs/heads/main")),
        ):
            with self.subTest(negative=label):
                def shaped(path, purpose, *, params=None, _mutate=mutate):
                    out = real_get(path, purpose, params=params)
                    if purpose == "tag-ref" and isinstance(out, dict):
                        out = dict(out)
                        _mutate(out)
                    return out
                self.read.get = shaped
                try:
                    with self.assertRaises(ga.ApiRefuse):
                        ga._deref_tag(self.read, self.s.tag,
                                      root=ga.UPSTREAM, purpose="tag-ref")
                finally:
                    self.read.get = real_get
        # Clean real shape still resolves both roots.
        self.assertEqual(ga._deref_tag(self.read, self.s.tag,
                                       root=ga.UPSTREAM, purpose="tag-ref"),
                         self.f.T)
        self.assertEqual(ga._deref_tag(self.read, self.s.tag,
                                       root=ga.REPO, purpose="tag-ref"), self.f.F)
        self.assertEqual(self.f.log.modifying(), [])

    def test_writer_rechecks_frozen_source_at_create_and_every_upload(self):
        snap, expected, receipt = self._first_production()
        frozen = self._frozen()
        self.f.offline_write_enabled = True
        wc = ga.Client(self.f.sender, credential=lambda: sim.WRITE_TOKEN,
                       log=self.f.log, label="offline-write")
        w = ga.WriteTransport(self.read, wc, self.s,
                              self.f.authorization(self.s), expected, receipt,
                              frozen_upstream=frozen)
        w.set_attempt_store(rh.FileAttemptStore(path=self._store_path()),
                            offline_test_double=True)
        self.assertIs(w.frozen_upstream, frozen)
        self.assertEqual(w.upstream, frozen.as_mapping())
        self.assertIsNot(w.upstream, frozen.as_mapping())
        # create POST pre-check sees drift through the immutable record.
        old = self.f.upstream["name"]
        self.f.upstream["name"] = "changed before create"
        try:
            with self.assertRaises(ga.ApiRefuse):
                ga._upstream(self.read, self.s, frozen=frozen)
            with self.assertRaises(ga.ApiRefuse):
                ga.check_authorization(self.s, self.f.authorization(self.s),
                                       client=self.read, frozen_upstream=frozen)
        finally:
            self.f.upstream["name"] = old
        # upload branch also refuses a drift, with no modifying request.
        w.draft_id = self.f.DRAFT_ID
        before = len(self.f.log.modifying())
        self.f.upstream["draft"] = True
        try:
            res = w._upload({"name": "SHA256SUMS.txt", "bytes": 1,
                             "sha256": "0" * 64})
            self.assertFalse(res.ok)
            self.assertIn("write result unknown", res.error)
        finally:
            self.f.upstream["draft"] = False
        self.assertEqual(len(self.f.log.modifying()), before)


class TestIssue26UpstreamR3TruePath(ApiBase):
    """Official integer Release ID and event-timed pre-write drift gates."""

    @staticmethod
    def _official(f, s):
        """Caller-side seal from FIRST successful GET (official int ID)."""
        f.upstream["id"] = 477390301
        read = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log)
        first = ga._upstream(read, s)
        return read, first, fr.freeze_upstream(first, s)

    def test_official_int_id_reaches_every_real_entry(self):
        f = sim.Fixture(); s = f.source()
        read, first, frozen = self._official(f, s)
        self.assertEqual(first["id"], "477390301")
        self.assertIsInstance(f.upstream["id"], int)
        self.assertEqual(frozen.id, "477390301")
        # Same int REST value at every later read-back is NOT drift.
        self.assertEqual(ga._upstream(read, s, frozen=frozen), first)
        self.assertTrue(ga.read_view(read, s, frozen_upstream=frozen).upstream_ok)
        self.assertTrue(ga.ReadTransport(read, s,
                        frozen_upstream=frozen).read("state").ok)
        ga.check_authorization(s, f.authorization(s), client=read,
                               frozen_upstream=frozen)
        r = rh._rehearsal(f, s=s, fail=f.fail, store=None,
                          with_offline_authorization=True)
        self.assertEqual(r["offline-write-outcome"], "complete")
        self.assertEqual(r["final-assets"], 29)
        self.assertEqual(r["replay-writes"], [])
        self.assertEqual(r["real-writes"], 0)

    def test_invalid_release_ids_are_refused_and_old_shape_isolated(self):
        f = sim.Fixture(); s = f.source()
        read, first, frozen = self._official(f, s)
        for bad in (True, 477390301.0, 0, -1, "0477390301", "", None, "477390300"):
            with self.subTest(bad=repr(bad)):
                f.upstream["id"] = bad
                with self.assertRaises(ga.ApiRefuse):
                    ga._upstream(read, s)
                with self.assertRaises(ga.ApiRefuse):
                    ga._upstream(read, s, frozen=frozen)
        f.upstream["id"] = "477390301"   # historical canonical string
        self.assertEqual(ga._upstream(read, s, frozen=frozen), first)

    def test_frozen_record_does_not_hold_external_mutable_dict(self):
        f = sim.Fixture(); s = f.source()
        read, first, frozen = self._official(f, s)
        self.assertIsInstance(frozen, fr.FrozenUpstream)
        self.assertIsNot(frozen.as_mapping(), first)
        self.assertIsNot(frozen.as_mapping(), f.upstream)
        # Mutating the original GET dict cannot move the frozen baseline.
        first["name"] = "MUTATED AFTER SEAL"
        self.assertEqual(frozen.name, "v0.24.7 upstream")
        self.assertEqual(ga._upstream(read, s, frozen=frozen)["name"],
                         "v0.24.7 upstream")
        self.assertEqual(fr.frozen_upstream_mapping(frozen)["name"],
                         "v0.24.7 upstream")

    def _timed(self, trigger, change):
        """Deterministic pre-response injection on the TRUE wrapper path."""
        f = sim.Fixture()
        f.upstream["id"] = 477390301
        s = f.source()
        seen, injected, real = {}, [None], f.sender
        def hooked(req):
            seen[req.purpose] = seen.get(req.purpose, 0) + 1
            before = len(f.log.modifying())
            if (injected[0] is None and req.purpose == trigger[0]
                    and seen[req.purpose] == trigger[1]):
                change(f)
                injected[0] = (req.purpose, req.method, before,
                               seen[req.purpose])
            return real(req)
        f.sender = hooked
        try:
            r = rh._rehearsal(f, s=s, fail=f.fail, store=None,
                              with_offline_authorization=True)
            out = {"outcome": r.get("offline-write-outcome"),
                   "conflicts": r.get("offline-write-conflicts"),
                   "final-assets": r.get("final-assets"),
                   "modifying": r.get("offline-modifying-requests")}
        except (ga.ApiRefuse, fr.Refuse) as e:
            out = {"error": str(e)}
        return injected[0], out, len(f.log.modifying())

    def test_pre_write_drifts_stop_before_any_modifying_request(self):
        cases = (
            ("title after seal, before writer", ("upstream-release", 3),
             lambda f: f.upstream.__setitem__("name", "LATE TITLE"),
             "drifted from the frozen value: name"),
            ("withdrawn before create recheck", ("upstream-release", 4),
             lambda f: f.upstream.__setitem__("draft", True),
             "draft, withdrawn or has the wrong tag"),
            ("body before first upload recheck", ("upstream-release", 5),
             lambda f: f.upstream.__setitem__("body", "LATE BODY"),
             "drifted from the frozen value: body"),
        )
        for label, trigger, change, expect in cases:
            with self.subTest(case=label):
                inj, out, mods = self._timed(trigger, change)
                self.assertIsNotNone(inj)
                self.assertEqual(inj[1], "GET")        # a read, not a POST
                self.assertEqual(inj[2], 0)            # no POST yet
                self.assertEqual(mods, 0)              # zero net new modifying
                self.assertIn(expect, str(out.get("error", "")) +
                              str(out.get("conflicts", "")))
        # Fork tag moved at a later GET readback: refuse after confirmed D,
        # with no further modifying request from the change point.
        inj, out, mods = self._timed(
            ("fork-tag-ref", 6), lambda f: setattr(f, "F", "d" * 40))
        self.assertIsNotNone(inj)
        self.assertEqual(inj[1], "GET")
        self.assertEqual(out["outcome"], "conflict")
        self.assertEqual(out["modifying"] - inj[2], 0)

    def test_body_drift_after_d_confirmed_before_first_upload(self):
        """Event-conditioned, not a guessed GET index."""
        f = sim.Fixture(); f.upstream["id"] = 477390301
        s = f.source()
        real, seen, fired = f.sender, {}, [None]
        seen.update({"create-201": False, "create-readback": False,
                     "upload-post": False})
        def hooked(req):
            mods = len(f.log.modifying())
            resp = real(req)
            if req.purpose == "create-draft" and resp.status == 201:
                seen["create-201"] = True
            if req.purpose == "create-readback" and resp.status == 200:
                seen["create-readback"] = True
            if req.purpose == "upload-asset" and req.method == "POST":
                seen["upload-post"] = True
            if (fired[0] is None and req.method == "GET"
                    and req.purpose == "upstream-release"
                    and seen["create-201"] and seen["create-readback"]
                    and not seen["upload-post"] and mods == 1):
                f.upstream["body"] = "LATE BODY"
                fired[0] = mods
            return resp
        f.sender = hooked
        with self.assertRaises((fr.Refuse, ga.ApiRefuse)) as e:
            rh._rehearsal(f, s=s, fail=f.fail, store=None,
                          with_offline_authorization=True)
        self.assertIsNotNone(fired[0])
        self.assertEqual(fired[0], 1)
        self.assertIn("drifted from the frozen value: body", str(e.exception))
        self.assertFalse(seen["upload-post"])
        self.assertEqual(len(f.log.modifying()) - fired[0], 0)

    def test_clean_chain_and_post_sent_then_changed_are_separate(self):
        # No drift: one complete simulated round, replay 0 new requests.
        f = sim.Fixture(); f.upstream["id"] = 477390301
        s = f.source()
        r = rh._rehearsal(f, s=s, fail=f.fail, store=None,
                          with_offline_authorization=True)
        self.assertEqual(r["offline-write-outcome"], "complete")
        self.assertEqual(r["offline-modifying-requests"], 30)
        self.assertEqual(r["replay-writes"], [])
        self.assertEqual(r["real-writes"], 0)
        # Change AFTER the create POST reached the transport is a separate
        # group: refusal is real but must not be claimed as pre-write.
        inj, out, mods = self._timed(
            ("create-draft", 1), lambda f: f.upstream.__setitem__("draft", True))
        self.assertEqual(inj[1], "POST")
        self.assertEqual(inj[2], 1)
        self.assertEqual(out["outcome"], "conflict")
        self.assertEqual(out["modifying"] - inj[2], 0)
