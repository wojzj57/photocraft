"""Offline tag-dispatch regression using the repository's synthetic bytes."""
import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import fork_release as fr
import github_api as ga
import offline_simulator as sim
import owner_batch  # Load the form display helpers before the client types are captured.
import tag_inventory as tag


class TagReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        f = self.f = sim.Fixture()
        self.rows = [a for a in f.artifacts_meta if a["name"] not in (f.par_name, f.inv_name)]
        self.credit = "contributor-snapshot-" + f.R + "-1"
        self.pack(self.credit, {"contributors.json": tag.encode({
            "schema": 1, "repo": fr.REPOSITORY, "head": f.F, "branch": f.TAG,
            "head_date": f.upstream["published_at"], "commits": 1, "unattributed_commits": 0,
            "contributors": [{"login": "sample"}], "models": []})})
        f.run.update(name=fr.TAG_WORKFLOW, status="in_progress", conclusion=None)
        self.jobs = [{"id": i, "name": name, "run_attempt": 1, "run_id": f.R,
                      "head_sha": f.F, "status": "completed", "conclusion": "success",
                      "check_run_url": ga.API_ROOT + ga.REPO + "/check-runs/" + str(i + 100)}
                     for i, name in enumerate(sorted(fr.TAG_JOBS.expected), 1)]
        self.current = tag.one(self.jobs, "inventory")
        self.current.update(status="in_progress", conclusion=None)
        self.env = dict(GITHUB_REPOSITORY=fr.REPOSITORY, GITHUB_REPOSITORY_ID=fr.REPOSITORY_ID,
                        GITHUB_EVENT_NAME=fr.EVENT, GITHUB_REF_TYPE="tag", GITHUB_REF_NAME=f.TAG,
                        GITHUB_REF="refs/tags/" + f.TAG, GITHUB_WORKFLOW=fr.TAG_WORKFLOW,
                        GITHUB_RUN_ID=f.R, GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=f.F,
                        GITHUB_ACTOR=fr.ACTOR, GITHUB_TRIGGERING_ACTOR=fr.ACTOR,
                        GITHUB_ACTOR_ID=fr.ACTOR_ID, TREE_SHA=f.Y, VERSION=f.V,
                        UPSTREAM_RELEASE_ID=f.U, PRERELEASE="false", CREDITS_NAME=self.credit,
                        LITE_OUTPUTS=json.dumps(f.lite_outputs), GITHUB_OUTPUT=str(self.root / "out"))
        self.client = ga.ActionsReader(self.send, credential=lambda: sim.READ_TOKEN)
        self.downloads = []

    def pack(self, name, members):
        row = tag.one(self.f.artifacts_meta, name)
        blob = sim.zip_bytes(members)
        self.f.archive_bytes[row["id"]] = blob
        row.update(size_in_bytes=len(blob), digest="sha256:" + tag.sha(blob))
        if row not in self.rows:
            self.rows.append(row)
        return row

    def send(self, req):
        f = self.f
        self.assertEqual(req.method, "GET")
        url = urlsplit(req.url)
        self.assertEqual("Authorization" in dict(req.headers),
                         url.path.startswith(ga.REPO + "/actions/"))

        def response(data):
            return ga.Response(200, {}, data if isinstance(data, bytes) else tag.encode(data), req.url)

        if url.path == ga.REPO + "/git/commits/" + f.M:
            return response({"sha": f.M, "tree": {"sha": f.Y}})
        if url.path == ga.REPO + "/contents/" + fr.WORKFLOW_PATH:
            ref = parse_qs(url.query)["ref"]
            if ref == [f.M]:
                return response(sim.workflow_contents(main=True))
            self.assertEqual(ref, [f.F])
            raw = (Path(__file__).parents[2] / fr.WORKFLOW_PATH).read_bytes().replace(b"\r\n", b"\n")
            return response({"path": fr.WORKFLOW_PATH, "encoding": "base64", "type": "file",
                             "sha": hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(),
                             "content": base64.b64encode(raw).decode(), "size": len(raw)})
        if url.path.endswith("/attempts/1/jobs"):
            return response({"jobs": self.jobs, "total_count": len(self.jobs)})
        if url.path.endswith("/artifacts"):
            return response({"artifacts": self.rows, "total_count": len(self.rows)})
        if url.path.endswith("/zip"):
            aid = url.path.split("/")[-2]
            self.downloads.append(aid)
            return response(f.archive_bytes[aid])
        return f.sender(req)

    def parity(self):
        raw = tag.encode(self.f.parity) + b"\n"
        row = self.pack(self.f.par_name, {"parity.json": raw})
        self.env.update(PARITY_ID=row["id"], PARITY_DIGEST=row["digest"][7:],
                        PARITY_REPORT=base64.b64encode(raw).decode())

    def collect(self):
        s, lo = tag.caller(self.client, self.env)
        tag.inventory(self.client, s, lo, self.root, self.env, fr.TAG_COLLECTION)
        self.env["SEAL"] = (self.root / "out").read_text().strip().split("=", 1)[1]
        report = self.root / "tag-report"
        files = {p.name: p.read_bytes() for p in report.iterdir()}
        row = self.pack(self.f.inv_name, files)
        self.env.update(INVENTORY_ID=row["id"], INVENTORY_DIGEST=row["digest"][7:])
        return s, lo, files

    def test_tag_first_collection_upload_and_terminal_read(self):
        s, lo = tag.caller(self.client, self.env)
        previous = self.jobs
        self.jobs = [dict(j) for j in previous if j["name"] != "inventory"]
        parity = tag.one(self.jobs, "parity")
        with self.assertRaisesRegex(ga.ApiRefuse, "comparison phase"):
            tag.prepare(self.client, s, lo, self.root)
        parity.update(status="in_progress", conclusion=None)
        tag.prepare(self.client, s, lo, self.root)
        self.jobs = previous
        self.assertEqual(len(set(self.downloads)), 2)
        self.downloads.clear()
        self.parity()
        s, lo, files = self.collect()
        self.assertEqual(len(set(self.downloads)), 15)
        self.assertEqual(len(files[fr.SHA256SUMS_NAME].splitlines()), 28)
        plan = json.loads(files["plan.json"])
        self.assertEqual(len(plan["assets"]), 29)
        self.assertNotIn("inventory:success", plan["source"]["jobs"])
        tag.inventory(self.client, s, lo, self.root, self.env, fr.TAG_READBACK)
        self.assertEqual(self.downloads[-1], self.env["INVENTORY_ID"])
        f = self.f
        with self.assertRaises(ga.ApiRefuse):
            tag.read_completed(self.client, f.run, f.R, "1", self.root)
        f.run.update(status="completed", conclusion="success")
        self.current.update(status="completed", conclusion="success")
        result = tag.read_completed(self.client, f.run, f.R, "1", self.root)
        self.assertTrue(result.handles_verified)
        self.assertFalse(result.history_complete)
        self.assertEqual([a["sha256"] for a in result.assets],
                         [a["sha256"] for a in plan["assets"]])
        for task in (fr.TAG_COLLECTION, fr.TAG_READBACK, fr.TAG_COMPLETE):
            with self.assertRaisesRegex(fr.Refuse, "cannot authorize"):
                fr.draft_plan(s, {}, {}, None, task=task)

    def test_reject_wrong_phase_role_or_result(self):
        self.parity()
        s, lo = tag.caller(self.client, self.env)
        for change in ({"name": "draft"}, {"name": "platforms / version"},
                       {"status": "completed", "conclusion": "success"},
                       {"run_attempt": 2}, {"check_run_url": ""}, {"runner_name": "macOS"}):
            with self.subTest(change=change):
                saved = self.current.copy()
                self.current.update(change)
                with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                    ga.build_snapshot(self.client, s, lite_outputs=lo, task=fr.TAG_COLLECTION)
                self.current.clear()
                self.current.update(saved)
        for name in fr.NEW_TASK_JOB_SET.skipped:
            self.jobs.append(dict(self.current, id=500, name=name, status="completed",
                                  check_run_url=ga.API_ROOT + ga.REPO + "/check-runs/550",
                                  conclusion="skipped"))
            with self.assertRaises(fr.Refuse):
                ga.build_snapshot(self.client, s, lite_outputs=lo, task=fr.TAG_COLLECTION)
            self.jobs.pop()
        self.assertFalse(self.downloads)

    def test_read_does_not_replace_a_write_handoff(self):
        self.parity()
        s, lo = tag.caller(self.client, self.env)
        with self.assertRaisesRegex(fr.Refuse, "no handoff"):
            ga.build_snapshot(self.client, s, lite_outputs=lo, task=fr.TAG_COLLECTION,
                              trusted_record={"J": "1"})
        with self.assertRaises(fr.Refuse):
            ga.build_snapshot(self.client, s, lite_outputs=lo, task=fr.INVENTORY_COLLECTION)
        with self.assertRaises(ga.ApiRefuse):
            tag.caller(self.client, dict(self.env, GITHUB_RUN_ATTEMPT="2"))
        self.assertFalse(self.downloads)

    def test_mismatched_original_and_resealed_carrier_refused(self):
        self.parity()
        self.env["PARITY_REPORT"] = base64.b64encode(tag.encode(self.f.parity)).decode()
        with self.assertRaisesRegex(ga.ApiRefuse, "raw-byte"):
            self.collect()
        self.assertFalse((self.root / "tag-report").exists())

    def test_changed_uploaded_plan_fails_full_readback(self):
        self.parity()
        s, lo, files = self.collect()
        files["plan.json"] += b" "
        row = self.pack(self.f.inv_name, files)
        self.env.update(INVENTORY_DIGEST=row["digest"][7:])
        with self.assertRaisesRegex(ga.ApiRefuse, "first-pass evidence"):
            tag.inventory(self.client, s, lo, self.root, self.env, fr.TAG_READBACK)
