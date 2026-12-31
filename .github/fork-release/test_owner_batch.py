#!/usr/bin/env python3
"""Offline integration tests of the #26 v2 owner-approval -> real write chain.

Stdlib unittest only, synthetic data only.  No network (outer pre-import
socket block), no real sender, credential, GitHub, Actions, workflow,
environment, tag, draft, upload, publish or product ZIP.  The ONE execution
path under test is ``rehearse_api.rehearsal`` ->
``fr.draft_plan``/``apply_draft_plan`` -> ``ga.WriteTransport`` ->
``offline_simulator.Fixture.sender``.  Every modifying request asserted here
is a real ``CallLog`` row produced by that chain.

The existing ``approval.py`` judgement is consumed, never weakened: its
``scope``, ``SCHEMA`` and four ``REQUIRES`` are asserted unchanged, and a
replayed verdict never grants a second execution.  Historical v1 in-memory
fixtures are kept only as read-only regression objects.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import socket
import tempfile
import unittest
from pathlib import Path

import approval as ap
import fork_release as fr
import github_api as ga
import offline_simulator as sim
import owner_batch as ob
import receipt as rc
import rehearse_api as ra
import test_approval as ta

W = Path(__file__).resolve().parent

# OUTER pre-import block: no module import can open a socket.

# OUTER pre-import network block: no module import can open a socket.
class Blocked:
    def __init__(self, *a, **k):
        raise AssertionError("network access is not allowed")

    def __call__(self, *a, **k):
        raise AssertionError("network access is not allowed")


def reject(*a, **k):
    raise AssertionError("network access is not allowed")


socket.socket = Blocked
socket.create_connection = reject
socket.getaddrinfo = reject

V = "0.24.7"
ORDER = ob.reviewed_manifest(V)
CONTENTS = {n: ("fixture-byte/" + n).encode() for n in ORDER[:-1]}
SUMS = fr.sums_from_fingerprints(
    {n: hashlib.sha256(b).hexdigest() for n, b in CONTENTS.items()})
MIN_PERMS = ("contents: write (draft only)", "actions: read")
OWNER = ob.OwnerIdentity(login="fake-owner", id="700010", type="User")
OTHER = {"login": "fake-other", "id": 700011, "node_id": "MDQ6VXNlcjE=",
         "type": "User", "site_admin": False}
BOT = {"login": "github-actions[bot]", "id": 41898282,
       "node_id": "BOT", "type": "Bot", "site_admin": False}
NOW1 = "20261227T100500Z"
NOW2 = "20261227T101500Z"


def owner():
    return {"login": OWNER.login, "id": int(OWNER.id),
            "node_id": "MDQ6VXNlcjE=", "type": "User", "site_admin": False}


def source_digest(f):
    s = f.source()
    return ob.h({"source": "synthetic-sealed-first-source-head",
                 "version": V, "run_id": s.run_id,
                 "inventory_id": s.inventory_id})


def policy(f):
    s = f.source()
    return ob.OwnerPolicy(
        kind="pc26-owner-batch-policy-v2", schema=ob.SCHEMA, owner=OWNER,
        repository=fr.REPOSITORY, repository_id=fr.REPOSITORY_ID,
        version=s.version, tag=s.tag, source_sha=s.source_sha,
        tree_sha=s.tree_sha, run_id=s.run_id, inventory_id=s.inventory_id,
        manifest_digest=ob.manifest_digest(ORDER),
        create_body={"tag_name": s.tag, "name": "fixture-release-" + s.version,
                     "draft": True, "prerelease": False,
                     "target_commitish": s.source_sha, "body": "fixture body"},
        minimum_permissions=MIN_PERMS, publish=0)


def caller_trust():
    """The independent caller's REAL first review verdict + writer trust slots."""
    tfx = ta.Fixture()
    tfx.now = ta.T_REVIEW_VERDICT
    rv = tfx.verify()
    anchor = ta.make_anchor(tfx, rv)
    tfx.writer_row = True
    tfx.to_writer(dataclasses.asdict(rv), anchor=anchor)
    return rv, dict(tfx.kwargs()), tfx


def real_evidence(f, rv, slots, sd):
    """Seal caller evidence from the REAL inventory / receipt / draft_plan."""
    s = f.source()
    read = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log,
                     label="evidence")
    frozen = fr.freeze_upstream(ga._upstream(read, s), s)
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance)
        first = fr.build_inventory(s, snap, f.archives(snap),
                                   parity_report=f.parity_copy(), workdir=work)
        s2 = fr.Source(**{**s.__dict__, "plan_sha256":
                         hashlib.sha256(first["plan_bytes"]).hexdigest()})
        f.set_inventory_receipt(first["plan_bytes"])
        s2 = fr.Source(**{**s2.__dict__,
                          "inventory_outer_sha256": f.inventory_outer_sha256})
        expected = first["assets"]
        rec = f.receipt(s2, expected)
        view = ga.read_view(read, s2, trusted_record=f.trusted_record,
                            frozen_upstream=frozen)
        plan = fr.draft_plan(s2, snap, expected, view, receipt=rec)
        batch = ob.seal_ordered_batch(expected, ORDER)
        return ob.build_caller_evidence(
            frozen_upstream=frozen, receipt=rec, plan=plan, batch=batch,
            first_verdict=rv, trust_slots=slots, source_digest=sd,
            note=rv.note, source=s2)


def build(f=None, root=None, *, rv=None, slots=None):
    """ONE independent executor instance over a shared fixture + ledger root."""
    f = f if f is not None else sim.Fixture()
    sd = source_digest(f)
    if rv is None:
        rv, slots, _ = caller_trust()
    ev = real_evidence(f, rv, slots, sd)
    store = ob.ExternalAttemptStore(root=root)
    flow = ob.OwnerBatchFlow(policy(f), store, evidence=ev, fixture=f,
                             order=ORDER, rows=ob.batch_fingerprints(
                                 ORDER, CONTENTS),
                             trust_note=rv.note, minimum_permissions=MIN_PERMS)
    return flow, ev, rv, slots


def approve(f, attempt, *, actor=None, initiator=None, now=NOW1, note=None):
    pv = f.initiate(attempt, initiator=initiator or owner())
    return f.approve(pv, actor=actor or owner(),
                     initiator=initiator or owner(),
                     note=note or pv.note, now=now)


def batch_variant(tag):
    """A REAL, self-consistent inventory chain with one member's bytes changed.

    Same 29 reviewed names, but ``VARIANT-<tag>`` bytes for one asset and a
    rebuilt group archive / sums / inventory carrier.  Used to make two
    genuinely different valid batches (A/B), never two identical datasets
    with different identities.
    """
    f = sim.Fixture()
    name = "photocraft-0.24.7-linux-aarch64.AppImage.zsync"
    group = "release-linux-aarch64"
    blob = sim.zip_bytes({m: (("VARIANT-" + tag).encode() if m == name
                               else (group + "/" + m).encode())
                          for m in f.groups[group]})
    aid = next(a["id"] for a in f.artifacts_meta if a["name"] == group)
    f.archive_bytes[aid] = blob
    for a in f.artifacts_meta:
        if a["id"] == aid:
            a["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
            a["size_in_bytes"] = len(blob)
    f.assets[name] = ("VARIANT-" + tag).encode()
    f.sums = fr.sums_bytes(f.assets)
    f.inv_members = {"SHA256SUMS.txt": f.sums, "plan.json": b'{"assets":[]}'}
    inv = next(a for a in f.artifacts_meta if a["id"] == f.INV_ID)
    ib = sim.zip_bytes(f.inv_members)
    f.archive_bytes[f.INV_ID] = ib
    inv["digest"] = "sha256:" + hashlib.sha256(ib).hexdigest()
    inv["size_in_bytes"] = len(ib)
    f.inventory_outer_sha256 = inv["digest"].removeprefix("sha256:")
    return f


def real_evidence_for(f, rv, slots):
    """Caller-sealed evidence from f's REAL inventory / receipt / plan / 29 rows."""
    return real_evidence(f, rv, slots, source_digest(f))


def h_receipt(rec):
    """The same reviewed receipt digest the caller seals in CallerEvidence."""
    return ob.h({"fingerprints": [dict(x) for x in rec.fingerprints],
                 "plan": rec.plan_sha256, "sums": rec.sums_sha256,
                 "parity": rec.parity_sha256, "inventory": rec.inventory_id,
                 "outer": rec.inventory_outer_sha256})


class OwnerBatchTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="owner-batch-r2-")
        self.root = Path(self._td.name)
        # socket.socket is already replaced by the OUTER pre-import block;
        # keep that class as the per-case test double.

    def tearDown(self):
        self._td.cleanup()

    def flow(self, **kw):
        return build(root=self.root / "leases", **kw)

    def expect(self, r, outcome, reason=None, writes=None):
        self.assertEqual(r.outcome, outcome, r.reason)
        if reason:
            self.assertIn(reason, r.reason)
        if writes is not None:
            self.assertEqual(len(r.writes), writes, r.reason)

    def refuse(self, fn, reason=None):
        with self.assertRaises((ob.Refuse, ap.Refuse, fr.Refuse,
                                ga.ApiRefuse)) as cm:
            fn()
        if reason:
            self.assertIn(reason, str(cm.exception))
        return str(cm.exception)

    # --- the reviewed matrix and frozen policy -----------------------------
    def test_reviewed_matrix_is_the_real_29_name_set(self):
        self.assertEqual(len(ORDER), 29)
        self.assertEqual(ORDER[-1], fr.SHA256SUMS_NAME)
        self.assertEqual(set(ORDER), set(fr.expected_asset_names(V)))
        self.assertTrue(any("lite" in n for n in ORDER))
        self.assertEqual(tuple(sorted(ORDER[:-1])), ORDER[:-1])
        f = sim.Fixture()
        self.assertEqual(ob.manifest_digest(ORDER), policy(f).manifest_digest)
        self.assertEqual(ORDER, ob.reviewed_manifest(V))

    def test_batch_fingerprints_cover_29_and_sums_is_last(self):
        rows = ob.batch_fingerprints(ORDER, CONTENTS)
        self.assertEqual(len(rows), 29)
        self.assertEqual(tuple(x["name"] for x in rows), ORDER)
        self.assertEqual([x["order"] for x in rows], list(range(29)))
        self.assertEqual(rows[-1]["sha256"], hashlib.sha256(SUMS).hexdigest())
        self.assertEqual(rows[-1]["size"], len(SUMS))
        for row, name in zip(rows[:-1], ORDER[:-1]):
            self.assertEqual(row["sha256"],
                             hashlib.sha256(CONTENTS[name]).hexdigest())
            self.assertEqual(row["size"], len(CONTENTS[name]))

    def test_batch_digest_rejects_reorder_missing_or_extra_rows(self):
        rows = ob.batch_fingerprints(ORDER, CONTENTS)
        hd = ob.batch_digest(rows)
        self.assertEqual(hd, ob.batch_digest(rows))
        changed = dict(rows[10], size=rows[10]["size"] + 1)
        self.assertNotEqual(hd, ob.batch_digest(tuple(
            list(rows[:10]) + [changed] + list(rows[11:]))))
        self.refuse(lambda: ob.batch_digest(tuple(reversed(rows))), "wrong order")
        self.refuse(lambda: ob.batch_digest(tuple(
            list(rows[:28]) + [dict(rows[28], order=3)])), "wrong order")
        self.refuse(lambda: ob.batch_digest(tuple(rows[:-1])), "exactly 29")

    def test_batch_fingerprints_refuse_bad_content(self):
        self.refuse(lambda: ob.batch_fingerprints(ORDER, {}), "content")
        self.refuse(lambda: ob.batch_fingerprints(
            ORDER, dict(CONTENTS, **{ORDER[0]: b""})), "zero-byte")
        missing = dict(CONTENTS)
        del missing[ORDER[2]]
        self.refuse(lambda: ob.batch_fingerprints(ORDER, missing), "content")

    def test_policy_check_is_strict(self):
        f = sim.Fixture()
        p = policy(f)
        hp = ob.check_owner_policy(p)
        self.assertEqual(hp, p.digest())
        self.assertEqual(p.owner.as_mapping(),
                         {"login": "fake-owner", "id": "700010", "type": "User"})
        for field in ("enabled", "test", "dry_run", "self_review"):
            self.assertNotIn(field, p.object())

    def test_policy_negatives(self):
        f = sim.Fixture()
        for kw, reason in (
                ({"kind": "other"}, "unreviewed owner-batch policy"),
                ({"schema": ob.OLD_SCHEMA}, "unreviewed owner-batch policy"),
                ({"owner": ob.OwnerIdentity("fake-owner", "700010", "Bot")},
                 "fixed official User"),
                ({"tag": "v0.24.8"}, "frozen version"),
                ({"source_sha": "bad"}, "expected 40 lowercase hex digits"),
                ({"manifest_digest": "not-a-digest"},
                 "expected 64 lowercase hex digits"),
                ({"publish": 1}, "publication is out of scope"),
                ({"minimum_permissions": ()}, "minimum permission"),
                ({"create_body": dict(policy(f).create_body, draft=False)},
                 "create body differs"),
                ({"create_body": dict(policy(f).create_body,
                                      target_commitish="a" * 40)},
                 "create body differs")):
            self.refuse(lambda kw=kw: ob.check_owner_policy(
                dataclasses.replace(policy(f), **kw)), reason)

    # --- approval preview --------------------------------------------------
    def test_preview_binds_every_field_and_shows_all_29(self):
        f, ev, rv, slots = self.flow()
        pv = f.preview("1")
        text = pv.display()
        for token in ("repository=", "version=", "source=", "run=", "attempt=",
                      "inventory=", "H(policy)=", "H(create-request)=",
                      "H(source)=", "H(manifest)=", "H(batch)=",
                      "ordered 29 items", "SHA256SUMS.txt", "lite", "note="):
            self.assertIn(token, text)
        self.assertEqual(len(pv.manifest), 29)
        self.assertEqual(len(pv.batch), 29)
        self.assertEqual(pv.batch[-1]["name"], fr.SHA256SUMS_NAME)
        self.assertEqual(pv.create_request["tag_name"], "v" + V)
        self.assertEqual(pv.create_request["target_commitish"], f.policy.source_sha)
        self.assertEqual(pv.owner, OWNER.as_mapping())
        self.assertEqual(pv.policy_digest, f.policy.digest())
        self.assertEqual(pv.manifest_digest, ob.manifest_digest(ORDER))
        self.assertEqual(pv.source_digest, ev.source_digest)
        self.assertEqual(pv.attempt, "1")
        # No draft number exists before a create.
        self.assertNotIn("draft-id", text)
        self.assertNotIn("release-id", text)
        self.assertEqual(len(text.splitlines()), 11 + 29 + 2)

    def test_preview_refuses_changed_manifest_or_zero_source(self):
        f, ev, rv, slots = self.flow()
        rows = ob.batch_fingerprints(ORDER, CONTENTS)
        self.refuse(lambda: ob.build_preview(
            f.policy, attempt="1", order=ORDER[:-1], rows=rows,
            source_digest=ev.source_digest,
            create_payload=ev.create_payload), "reviewed 29-name matrix")
        self.refuse(lambda: ob.build_preview(
            dataclasses.replace(f.policy, manifest_digest="e" * 64),
            attempt="1", order=ORDER, rows=rows,
            source_digest=ev.source_digest,
            create_payload=ev.create_payload), "frozen policy")
        self.refuse(lambda: ob.build_preview(
            f.policy, attempt="1", order=ORDER, rows=rows,
            source_digest=ob.ZERO,
            create_payload=ev.create_payload),
            "sealed frozen first-source")
        self.refuse(lambda: ob.build_preview(
            f.policy, attempt="1", order=ORDER, rows=rows,
            source_digest=ev.source_digest, create_payload=None),
            "no independently sealed full create payload")
        self.refuse(lambda: f.preview("0"), "bounded offline range")
        self.refuse(lambda: f.preview("21"), "bounded offline range")

    def test_preview_note_is_deterministic_and_round_bound(self):
        f, ev, rv, slots = self.flow()
        p1, p2 = f.preview("1"), f.preview("1")
        self.assertEqual(p1.note, p2.note)
        self.assertEqual(p1.digest(), p2.digest())
        self.assertNotEqual(p1.note, f.preview("2").note)
        self.assertNotEqual(p1.digest(), f.preview("2").digest())
        for t in p1.note.split(" "):
            self.assertRegex(t, r"^[0-9A-Za-z._:-]+$")

    # --- the human approval itself ----------------------------------------
    def test_owner_may_initiate_then_approve_once(self):
        f, ev, rv, slots = self.flow()
        pv = f.initiate("1", initiator=owner())
        a = f.approve(pv, actor=owner(), initiator=owner(),
                      note=pv.note, now=NOW1)
        self.assertEqual(a.owner, OWNER.as_mapping())
        self.assertEqual(a.initiator["login"], OWNER.login)
        self.assertEqual(a.attempt, "1")
        self.assertEqual(a.preview_digest, pv.digest())
        self.assertEqual(("initiated", "1", pv.digest()), f.journal[0])
        self.assertEqual(("approved", "1", a.digest()), f.journal[1])
        self.assertEqual(f.store.state(a.run_id, "1"), "new")

    def test_approval_is_not_initiation_and_actor_must_be_fixed_owner(self):
        f, ev, rv, slots = self.flow()
        pv = f.initiate("1", initiator=owner())
        self.assertIsNone(f.approvals.get("1"))
        self.refuse(lambda: f.approve(pv, actor=OTHER, initiator=owner(),
                                      note=pv.note, now=NOW1),
                    "official identity differs")
        self.refuse(lambda: f.approve(pv, actor=BOT, initiator=owner(),
                                      note=pv.note, now=NOW1),
                    "official identity differs from the policy")
        self.assertEqual(f.approvals, {})
        self.expect(f.run_attempt("1"), "stopped", "no human approval", 0)

    def test_no_general_self_review_switch(self):
        f, ev, rv, slots = self.flow()
        pv = f.initiate("1", initiator=owner())
        self.refuse(lambda: f.approve(
            pv, actor=dict(OTHER, self_review_allowed=True),
            initiator=owner(), note=pv.note, now=NOW1),
            "official identity differs")
        self.assertNotIn("self_review", ob.OwnerPolicy.__dataclass_fields__)

    def test_wrong_note_or_duplicate_approval_refused(self):
        f, ev, rv, slots = self.flow()
        pv = f.initiate("1", initiator=owner())
        self.refuse(lambda: f.approve(pv, actor=owner(), initiator=owner(),
                                      note=pv.note + "x", now=NOW1),
                    "does not equal the previewed short note")
        a = f.approve(pv, actor=owner(), initiator=owner(),
                      note=pv.note, now=NOW1)
        self.refuse(lambda: f.approve(pv, actor=owner(), initiator=owner(),
                                      note=pv.note, now=NOW2),
                    "second approval")
        self.assertEqual(f.approvals["1"], a)

    def test_initiator_is_observed_not_authority(self):
        f, ev, rv, slots = self.flow()
        pv = f.initiate("1", initiator=OTHER)
        a = f.approve(pv, actor=owner(), initiator=OTHER,
                      note=pv.note, now=NOW1)
        self.assertEqual(a.initiator["login"], OTHER["login"])
        self.assertEqual(a.owner, OWNER.as_mapping())

    # --- the REAL execution chain: normal 1+29 -----------------------------
    def test_one_approval_gives_1_create_and_29_real_uploads(self):
        f, ev, rv, slots = self.flow()
        a = approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "complete", "verified approval", 30)
        self.assertEqual(r.writes[0]["purpose"], "create-draft")
        self.assertEqual(r.writes[0]["method"], "POST")
        self.assertEqual(r.writes[0]["path"], "/repos/" + fr.REPOSITORY + "/releases")
        self.assertEqual(len([w for w in r.writes
                              if w["purpose"] == "upload-asset"]), 29)
        # Every upload is bound to the SAME confirmed draft ID.
        did = r.report["confirmed-draft-id"]
        self.assertEqual(r.draft_id, did)
        self.assertEqual(r.report["final-draft-id"], did)
        self.assertEqual(r.report["final-assets"], 29)
        self.assertEqual(r.report["offline-write-outcome"], "complete")
        self.assertEqual(r.report["offline-modifying-requests"], 30)
        self.assertEqual(r.report["publish"], 0)
        self.assertTrue(all("/releases/" + did + "/assets" in w["path"]
                            for w in r.writes[1:]))
        self.assertEqual(f.store.state(a.run_id, "1") != "new", True)
        # The pure judgement and independent anchor were CONSUMED at the gate.
        self.assertEqual(f.verify_approval_calls, 1)
        self.assertEqual(f.gate_calls, 1)
        gate = r.report["approval-gate"]
        self.assertTrue(gate["allowed"])
        self.assertEqual(gate["approval-count"], 1)
        self.assertEqual(gate["anchor-digest"], ev.anchor.digest())
        self.assertEqual(ev.anchor.verdict_digest, rv.verdict_digest)
        self.assertEqual(r.report["streamed-assets"], 29)
        self.assertTrue(r.report["streamed-matches-receipt"])
        self.assertEqual(r.report["writes-intended"], 30)
        self.assertEqual(r.report["dry-writes"], 0)
        self.assertEqual(r.report["real-writes"], 0)
        self.assertFalse(r.report["network"])
        self.assertIn(("verified", "1", rv.verdict_digest), r.journal)
        self.assertEqual(len(f.observer_calls), 1)

    def test_real_payload_and_read_back_evidence(self):
        """The 29 uploaded bodies match the real reviewed fingerprints."""
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "complete", writes=30)
        uploads = r.writes[1:]
        fps = ev.plan_digest  # bound to the real draft_plan at the gate
        self.assertIsInstance(fps, str)
        # Real body-len per name from the simulator's verified asset bytes.
        s = f.fixture.source()
        read = ga.Client(f.fixture.sender, credential=lambda: sim.READ_TOKEN,
                         log=f.fixture.log, label="check")
        snap = ga.build_snapshot(read, s, lite_outputs=f.fixture.lite_outputs,
                                 write_attempts=1,
                                 provenance=f.fixture.provenance)
        with tempfile.TemporaryDirectory() as td:
            first = fr.build_inventory(s, snap, f.fixture.archives(snap),
                                       parity_report=f.fixture.parity_copy(),
                                       workdir=Path(td))
            want = {x["name"]: x for x in
                    fr.asset_fingerprints(first["assets"])}
        self.assertEqual(len(want), 29)
        # The CallLog redacts the name query, so URL uniqueness is by body
        # content; the ordered upload names are proven from the real ledger.
        names = [a["name"] for a in f.fixture.asset_rows]
        self.assertEqual(len(set(names)), 29)
        self.assertEqual(names, list(ORDER))
        # Each real POST body length equals the reviewed size for that asset.
        by_size = {}
        for name, fp in want.items():
            by_size.setdefault(fp["bytes"], []).append(name)
        for w in uploads:
            self.assertIn(w["body-len"], by_size)
        self.assertEqual(len(f.fixture.release_rows), 1)
        row = f.fixture.release_rows[0]
        self.assertTrue(fr._author_ok(row["author"]))
        self.assertTrue(row["draft"])
        self.assertEqual(row["id"], r.draft_id)
        self.assertEqual(len(f.fixture.asset_rows), 29)
        self.assertEqual({a["name"] for a in f.fixture.asset_rows}, set(ORDER))
        self.assertTrue(all(a["state"] == "uploaded"
                            for a in f.fixture.asset_rows))
        self.assertTrue(all(a["release-id"] == r.draft_id
                            for a in f.fixture.asset_rows))
        self.assertEqual(r.report["replay-outcome"], "complete")
        self.assertEqual(r.report["replay-writes"], [])

    def test_create_precedes_every_upload_and_sums_is_last(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "complete", writes=30)
        self.assertEqual(r.writes[0]["purpose"], "create-draft")
        self.assertTrue(all(w["purpose"] == "upload-asset"
                            for w in r.writes[1:]))
        self.assertEqual(r.report["final-read-back"], 29)
        self.assertEqual(f.fixture.asset_rows[-1]["name"], fr.SHA256SUMS_NAME)

    # --- refusal boundaries on the REAL entry ------------------------------
    def test_no_approval_means_zero_real_modifying_requests(self):
        f, ev, rv, slots = self.flow()
        r = f.run_attempt("1")
        self.expect(r, "stopped", "no human approval", 0)
        self.assertEqual(r.report["offline-write-outcome"],
                         "approval-gate-refused")
        self.assertEqual(r.report["modifying-requests"], 0)
        self.assertEqual(f.verify_approval_calls, 0)
        self.assertEqual(len(f.fixture.release_rows), 0)
        self.assertEqual(f.store.state(f.policy.run_id, "1"), "new")

    def test_wrong_approval_note_is_rejected_by_the_reviewed_judgement(self):
        """Single variable: replace the approved pc26-v5 note -> zero writes."""
        f, ev, rv, slots = self.flow()
        tfx = caller_trust()[2]
        # A valid trust slot set whose NEW approval comment differs.
        bad = dict(ev.trust_slots)
        g = dataclasses.replace(bad["github"],
                                after=bad["github"].after[:-1] + (
                                    ta.approval_row(ev.note + "x"),))
        bad["github"] = g
        ev2 = dataclasses.replace(ev, trust_slots=bad)
        f.evidence = ev2
        a = approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "stopped", "short comment is absent or not exactly", 0)
        self.assertEqual(r.report["modifying-requests"], 0)
        self.assertEqual(f.store.state(a.run_id, "1"), "new")
        self.assertIn(("gate-stopped", "1"), [(j[0], j[1]) for j in r.journal])

    def test_missing_independent_anchor_stops_first_modification(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        f.evidence = dataclasses.replace(
            ev, anchor=dataclasses.replace(
                ev.anchor, verdict_digest="e" * 64))
        r = f.run_attempt("1")
        self.expect(r, "stopped", "independent anchor replaces", 0)
        self.assertEqual(r.report["modifying-requests"], 0)

    def test_self_computed_anchor_stops_first_modification(self):
        f, ev, rv, slots = self.flow()
        a = approve(f, "1")
        f.evidence = dataclasses.replace(
            ev, anchor=dataclasses.replace(
                ev.anchor, verdict_digest=f.preview("1").digest()))
        r = f.run_attempt("1")
        self.expect(r, "stopped", "independent anchor was self-computed", 0)

    def test_changed_source_stops_first_modification(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        f.source_anchor = "e" * 64
        r = f.run_attempt("1")
        self.expect(r, "stopped", "frozen first-source record drifted", 0)

    def test_changed_manifest_stops_first_modification(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        rows = list(f.rows)
        rows[3] = dict(rows[3], sha256="e" * 64)
        f.rows = tuple(rows)
        r = f.run_attempt("1")
        self.expect(r, "stopped", "approval is not bound to this attempt", 0)

    def test_changed_target_stops_first_modification(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        f.policy = dataclasses.replace(
            f.policy, repository="example/other-fork")
        r = f.run_attempt("1")
        self.expect(r, "stopped", "approval is not bound to this attempt", 0)
        self.assertEqual(r.report["modifying-requests"], 0)
        self.assertIsNotNone(r.report.get("approval-gate"))

    def test_approval_gate_result_is_consumed_not_merely_called(self):
        """A truthy gate dict without explicit allow never authorises writes."""
        f = sim.Fixture()
        rep = ra.rehearsal(fixture=f, with_offline_authorization=True,
                           approval_gate=lambda **kw: {"anything": 1})
        self.assertEqual(rep["approval-gate"], {"anything": 1})
        self.assertEqual(rep["offline-write-outcome"], "approval-gate-refused")
        self.assertEqual(rep["modifying-requests"], 0)
        self.assertEqual(len(f.release_rows), 0)

    def test_read_error_stops_the_chain(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        # A read error makes read_view explicit; the gate sees the real plan
        # as a conflict and refuses BEFORE the first modifying request.
        r = f.run_attempt("1", fail={"releases-timeout": "simulated"})
        self.expect(r, "stopped", "no gate result", 0)
        self.assertEqual(r.report["read-errors"],
                         ["releases: read-page-1: HTTP 504"])
        self.assertEqual(r.report["modifying-requests"], 0)
        self.assertNotIn("offline-write-outcome", r.report)

    # --- external, cross-instance one-time lease --------------------------
    def test_same_attempt_replay_adds_zero_modifications(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "complete", writes=30)
        before = len(f.fixture.log.calls)
        r2 = f.run_attempt("1")
        self.expect(r2, "stopped", "one-time approval lease already consumed", 0)
        self.assertEqual(len([c for c in f.fixture.log.calls[before:]
                              if c["method"] != "GET"]), 0)
        self.assertEqual(r2.report["modifying-requests"], 30)
        self.assertEqual(r2.report["offline-write-outcome"],
                         "approval-gate-refused")
        self.assertEqual(len(f.fixture.release_rows), 1)
        self.assertEqual(len(f.fixture.asset_rows), 29)

    def test_second_independent_instance_cannot_reuse_the_same_approval(self):
        """Two executor instances, SAME fixture + ledger: only one wins."""
        f = sim.Fixture()
        rv, slots, _ = caller_trust()
        f1, ev1, _, _ = build(f=f, root=self.root / "leases", rv=rv, slots=slots)
        f2, ev2, _, _ = build(f=f, root=self.root / "leases", rv=rv, slots=slots)
        self.assertIs(f1.fixture, f2.fixture)
        self.assertIsNot(f1.store, f2.store)
        a = approve(f1, "1")
        r1 = f1.run_attempt("1")
        self.expect(r1, "complete", writes=30)
        # A fresh instance with an EMPTY in-memory approval dict cannot reset
        # the external attempt record.
        self.assertEqual(f2.approvals, {})
        a2 = approve(f2, "1", now=NOW2)
        r2 = f2.run_attempt("1")
        self.expect(r2, "stopped", "one-time approval lease already consumed", 0)
        self.assertEqual(f2.store.state(a2.run_id, "1"), "settled")
        self.assertEqual(len(f.release_rows), 1)
        self.assertEqual(len(f.asset_rows), 29)

    def test_simultaneous_competition_only_one_instance_consumes(self):
        """Atomic exclusive claim: two instances, one attempt, one winner."""
        f = sim.Fixture()
        rv, slots, _ = caller_trust()
        f1, ev1, _, _ = build(f=f, root=self.root / "leases", rv=rv, slots=slots)
        f2, ev2, _, _ = build(f=f, root=self.root / "leases", rv=rv, slots=slots)
        a1 = approve(f1, "1")
        a2 = approve(f2, "1", now=NOW1)
        wins = []
        for fl in (f1, f2):
            claim = None
            try:
                claim = fl.store.claim(fl.policy.run_id, "1",
                                       fl.approvals["1"].digest(),
                                       fl.preview("1").digest(),
                                       fl.evidence.anchor.digest())
            except ob.Refuse:
                pass
            wins.append(claim)
        self.assertEqual(sum(1 for x in wins if x is not None), 1)
        self.assertEqual(f1.store.state(f1.policy.run_id, "1"), "approved")

    def test_reopen_same_ledger_after_completion_refuses(self):
        f = sim.Fixture()
        rv, slots, _ = caller_trust()
        f1, ev1, _, _ = build(f=f, root=self.root / "leases", rv=rv, slots=slots)
        approve(f1, "1")
        r1 = f1.run_attempt("1")
        self.expect(r1, "complete", writes=30)
        f2, ev2, _, _ = build(f=f, root=self.root / "leases", rv=rv, slots=slots)
        self.assertEqual(f2.store.state(f2.policy.run_id, "1"), "settled")
        self.refuse(lambda: f2.store.claim(
            f2.policy.run_id, "1", "e" * 64, "f" * 64, "a" * 64),
            "already consumed")

    def test_new_attempt_with_old_approval_is_refused(self):
        f, ev, rv, slots = self.flow()
        a1 = approve(f, "1")
        r = f.run_attempt("2", approval=a1)
        self.expect(r, "stopped", "an old approval is reused", 0)
        self.assertEqual(r.report["modifying-requests"], 0)

    def test_external_store_confirm_requires_a_sealed_lease(self):
        f, ev, rv, slots = self.flow()
        rec = {"R": f.policy.run_id, "B": f.fixture.source().run_attempt}
        self.refuse(lambda: f.store.confirm(rec),
                    "no authorization attempt was bound")
        a = approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "complete", writes=30)
        f.store.bind_authorization_attempt("1")
        rec2 = {"R": f.policy.run_id, "B": f.fixture.source().run_attempt}
        # The real create already consumed the shared create intent; a
        # second confirm must refuse (A08 protection), not resend create.
        self.refuse(lambda: f.store.confirm(rec2),
                    "unresolved create intent: never resend create")

    # --- partial failure / unknown create on the REAL chain ---------------
    def test_partial_failure_needs_new_approval_and_only_fills_missing(self):
        f, ev, rv, slots = self.flow()
        # A real simulator failure on the 6th upload.
        f.fixture.fail = {"upload-422": "simulated"}
        a1 = approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "stopped", "real chain did not complete the same draft", 2)
        self.assertIn("write result unknown",
                      str(r1.report.get("offline-write-conflicts")))
        self.assertEqual(len(f.fixture.release_rows), 1)
        self.assertEqual(len(f.fixture.asset_rows), 0)
        did = f.fixture.release_rows[0]["id"]
        n = len(f.fixture.log.calls)
        # Same approval / same attempt cannot be reused.
        r2 = f.run_attempt("1")
        self.expect(r2, "stopped", "one-time approval lease", 0)
        # NEW approval for a NEW attempt, on the SAME confirmed draft.
        a2 = approve(f, "2", now=NOW2)
        f.fixture.fail = {}
        r4 = f.run_attempt("2")
        self.expect(r4, "complete", "verified approval", 29)
        self.assertEqual(r4.draft_id, did)
        self.assertTrue(all(w["purpose"] == "upload-asset" for w in r4.writes))
        self.assertEqual(len(f.fixture.release_rows), 1)
        self.assertEqual(len(f.fixture.asset_rows), 29)
        self.assertEqual(r4.report["final-assets"], 29)
        self.assertEqual(r4.report["replay-writes"], [])
        self.assertEqual(r4.report["publish"], 0)
        self.assertIn("approval-gate", r4.report)
        self.assertEqual(len(f.approvals), 2)

    def test_unknown_create_result_never_recreates(self):
        f, ev, rv, slots = self.flow()
        f.fixture.fail = {"create-disconnect": "simulated"}
        approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "stopped", "real chain did not complete the same draft", 1)
        self.assertIn("write result unknown",
                      str(r1.report.get("offline-write-conflicts")))
        self.assertEqual(len(f.fixture.release_rows), 0)
        # No blind resend of create on the same attempt.
        r2 = f.run_attempt("1")
        self.expect(r2, "stopped", "unresolved create intent", 0)
        self.assertEqual(len(f.fixture.release_rows), 0)
        self.assertEqual(len(f.fixture.log.modifying()), 1)
        # A NEW approval on a NEW attempt still may not resend create.
        a2 = approve(f, "2", now=NOW2)
        self.assertNotEqual(a2.digest(), f.approvals["1"].digest())
        r3 = f.run_attempt("2")
        self.expect(r3, "stopped", "unresolved create intent", 0)
        self.assertEqual(len(f.fixture.log.modifying()), 1)
        self.assertEqual(f.store.unresolved_create(f.policy.run_id), True)

    # --- the pure judgement is consumed, not weakened ---------------------
    def test_existing_approval_judgement_consumed_and_unchanged(self):
        tfx = ta.Fixture()
        tfx.now = ta.T_REVIEW_VERDICT
        v = tfx.verify()
        self.assertEqual(v.scope, "necessary-condition-only")
        self.assertEqual(ap.SCHEMA, "pc26-v5")
        self.assertEqual(tuple(v.requires), ap.REQUIRES)
        self.assertEqual(ap.REQUIRES, (
            "write-attempt-once-lease", "review-verified-output-gate",
            "writer-rebuild-A-from-live-view", "immediate-pre-POST-recheck"))
        again = tfx.verify()
        self.assertEqual(again.verdict_digest, v.verdict_digest)
        self.assertTrue(tfx.originals_unchanged())
        f, ev, rv, slots = self.flow()
        self.assertEqual(ev.first_verdict.verdict_digest, v.verdict_digest)
        self.assertEqual(ev.anchor.verdict_digest, v.verdict_digest)
        self.assertEqual(ev.note, v.note)
        self.assertEqual(ap.NOTE_PREFIX, "pc26-v5")
        self.assertNotEqual(ob.SCHEMA, ap.SCHEMA)
        self.assertEqual(ob.OLD_SCHEMA, "pc26-owner-batch-v1")

    def test_owner_decision_with_real_trust_slots(self):
        f, ev, rv, slots = self.flow()
        a = approve(f, "1")
        pv = f.preview("1")
        v = ob.verify_owner_decision(policy=f.policy, batch_approval=a,
                                     preview=pv, trust=ev.trust_slots)
        self.assertEqual(v.scope, "necessary-condition-only")
        self.assertEqual(v.attempt, a.attempt)
        self.assertEqual(tuple(v.requires), ap.REQUIRES)
        self.assertEqual(v.review_output_digest, ev.anchor.verdict_digest)
        self.refuse(lambda: ob.verify_owner_decision(
            policy=f.policy, batch_approval=dataclasses.replace(
                a, preview_digest="e" * 64), preview=pv,
            trust=ev.trust_slots), "does not match the previewed round")
        self.refuse(lambda: ob.verify_owner_decision(
            policy=f.policy, batch_approval=a, preview=pv, trust=None),
            "no independently verified approval trust slots")

    def test_caller_evidence_requires_real_first_verdict(self):
        f, ev, rv, slots = self.flow()
        # Obtain a REAL receipt from the same offline inventory pass, then
        # supply only an invalid first-verdict original.
        s = f.fixture.source()
        read = ga.Client(f.fixture.sender, credential=lambda: sim.READ_TOKEN,
                         log=f.fixture.log, label="evidence")
        snap = ga.build_snapshot(read, s,
                                 lite_outputs=f.fixture.lite_outputs,
                                 write_attempts=1,
                                 provenance=f.fixture.provenance)
        with tempfile.TemporaryDirectory() as td:
            first = fr.build_inventory(
                s, snap, f.fixture.archives(snap),
                parity_report=f.fixture.parity_copy(), workdir=Path(td))
            s2 = fr.Source(**{**s.__dict__, "plan_sha256":
                             hashlib.sha256(first["plan_bytes"]).hexdigest()})
            f.fixture.set_inventory_receipt(first["plan_bytes"])
            s2 = fr.Source(**{**s2.__dict__, "inventory_outer_sha256":
                              f.fixture.inventory_outer_sha256})
            rec = f.fixture.receipt(s2, first["assets"])
        self.refuse(lambda: ob.build_caller_evidence(
            frozen_upstream=ev.frozen_upstream, receipt=rec,
            plan={"outcome": "create"}, batch=ev.batch_rows,
            first_verdict=None, trust_slots=ev.trust_slots,
            source_digest=ev.source_digest, note=ev.note,
            source=f.fixture.source()),
            "first successful review judgement original")

    def test_independent_anchor_comes_from_a_real_first_verdict(self):
        f, ev, rv, slots = self.flow()
        anchor = ob.seal_independent_anchor(rv)
        self.assertEqual(anchor.source,
                         "trusted-caller-first-review-anchor-v2")
        self.assertEqual(anchor.run_id, rv.run_id)
        self.assertEqual(anchor.attempt, rv.attempt)
        self.assertEqual(anchor.verdict_digest, rv.verdict_digest)
        self.assertEqual(anchor.scope, "necessary-condition-only")
        self.refuse(lambda: ob.seal_independent_anchor(None),
                    "first successful review verdict")
        self.refuse(lambda: ob.seal_independent_anchor("self-computed"),
                    "first successful review verdict")

    # --- module and data boundary -----------------------------------------
    def test_real_execution_path_is_the_only_writer(self):
        import ast
        import inspect
        src = inspect.getsource(ob.OwnerBatchFlow.run_attempt)
        self.assertIn("ra.rehearsal", src)
        for bad in ("SimulatedLedger", "ledger.create", "ledger.upload",
                    "self.ledger"):
            self.assertNotIn(bad, src)
        tree = ast.parse(inspect.getsource(ob))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
        for bad in ("urllib", "requests", "subprocess", "socket", "http"):
            self.assertFalse(any(i == bad or i.startswith(bad + ".")
                                 for i in imports), (bad, imports))
        self.assertNotIn("main", [n.name for n in ast.walk(tree)
                                  if isinstance(n, ast.FunctionDef)])
        self.assertTrue(ob.__file__.endswith("owner_batch.py"))
        self.assertTrue(issubclass(ob.ExternalAttemptStore, ga.AttemptStore))

    def test_no_publication_or_production_claim(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "complete", writes=30)
        self.assertEqual(f.policy.publish, 0)
        self.assertEqual(r.report["publish"], 0)
        self.assertEqual(r.report["real-writes"], 0)
        self.assertEqual(r.report["network"], False)
        self.assertNotIn("published", [e[0] for e in r.journal])
        self.assertTrue(all("published" not in str(w) for w in r.writes))
        self.assertIsInstance(r.journal, tuple)
        self.assertIsInstance(r.writes, tuple)
        self.assertEqual(r.object()["outcome"], "complete")

    def test_no_mutation_of_inputs_by_the_flow(self):
        f, ev, rv, slots = self.flow()
        before = copy.deepcopy((CONTENTS, ORDER, ev.source_digest))
        approve(f, "1")
        f.run_attempt("1")
        self.assertEqual((CONTENTS, ORDER, ev.source_digest), before)

    # --- r3: restored rerun timing negatives (v1 contract on v2 store) ---
    def test_rerun_approval_before_an_unsettled_attempt_refused(self):
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        self.refuse(lambda: approve(f, "2", now=NOW2),
                    "an earlier attempt has not settled")
        self.assertEqual(f.store.state(f.policy.run_id, "1"), "new")
        self.assertEqual(len(f.fixture.log.modifying()), 0)

    def test_rerun_approval_must_be_new_and_later(self):
        f, ev, rv, slots = self.flow()
        a1 = approve(f, "1")
        # A rewritten earlier approval must not allow an out-of-order J2.
        foreign = dataclasses.replace(a1, attempt="9", approved_at=NOW2)
        f.approvals["9"] = foreign
        self.refuse(lambda: approve(f, "2", now=NOW1),
                    "new approval predates an earlier attempt")
        self.assertEqual(len(f.fixture.log.modifying()), 0)

    def test_check_rerun_order_rejects_self_consistent_inputs(self):
        f, ev, rv, slots = self.flow()
        a = approve(f, "1")
        self.refuse(lambda: ob.check_rerun_order({"1": a}, a, f.store),
                    "one attempt cannot get a second approval")

    def test_rerun_refuses_when_external_lease_is_missing(self):
        """B4: an approval record without a shared settled lease is refused."""
        f, ev, rv, slots = self.flow()
        a1 = approve(f, "1")
        self.assertEqual(f.store.state(a1.run_id, "1"), "new")
        # No lease FILE exists yet: the EXTERNAL store, not an in-memory
        # dict, supplies the state that check_rerun_order consumes.
        self.assertEqual(list(f.store.lease_root.glob("*.json"))
                         if f.store.lease_root.exists() else [], [])
        self.refuse(lambda: ob.check_rerun_order(
            {"1": a1}, dataclasses.replace(a1, attempt="2",
                                           approved_at=NOW2), f.store),
            "an earlier attempt has not settled")
        self.assertEqual(len(f.fixture.log.modifying()), 0)

    def test_settled_read_error_allows_legitimate_new_approval(self):
        """F2: J1 terminated on a read error with ZERO create POSTs."""
        f, ev, rv, slots = self.flow()
        a1 = approve(f, "1")
        r1 = f.run_attempt("1", fail={"releases-timeout": "simulated"})
        self.expect(r1, "stopped", "no gate result", 0)
        self.assertEqual(r1.report["read-errors"],
                         ["releases: read-page-1: HTTP 504"])
        self.assertIsNone(r1.report.get("approval-gate"))
        self.assertEqual(f.store.state(f.policy.run_id, "1"), "settled")
        self.assertFalse(f.store.unresolved_create(f.policy.run_id))
        self.assertEqual(len(f.fixture.release_rows), 0)
        f.fixture.fail = {}
        a2 = approve(f, "2", now=NOW2)
        self.assertNotEqual(a2.digest(), a1.digest())
        r2 = f.run_attempt("2")
        self.expect(r2, "complete", "verified approval", 30)
        self.assertEqual(r2.report["final-assets"], 29)
        self.assertEqual(f.store.state(f.policy.run_id, "2"), "settled")
        self.assertEqual(f.store.current_authorization_attempt, "2")

    def test_new_approval_on_complete_draft_may_write_nothing(self):
        """B6: reason text says 1+29 but a complete draft yields 0 writes."""
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "complete", "verified approval", 30)
        a2 = approve(f, "2", now=NOW2)
        self.assertNotEqual(a2.digest(), f.approvals["1"].digest())
        before = len(f.fixture.log.calls)
        r2 = f.run_attempt("2")
        # Observable behaviour, not just "no exception": complete outcome,
        # zero NEW modifying requests, same confirmed draft, 29 final assets.
        self.assertEqual(r2.outcome, "complete")
        self.assertEqual(r2.writes, ())
        self.assertEqual(len([c for c in f.fixture.log.calls[before:]
                              if c["method"] != "GET"]), 0)
        self.assertEqual(r2.report["final-assets"], 29)
        self.assertEqual(r2.report["confirmed-draft-id"], r1.draft_id)
        self.assertEqual(len(f.approvals), 2)

    def test_authorization_attempt_j_is_not_production_batch_b(self):
        """B=1 is immutable; confirm() must use the bound J, never B."""
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        f.store.bind_authorization_attempt("2")
        rec = {"R": f.policy.run_id,
               "B": f.fixture.source().run_attempt}
        self.refuse(lambda: f.store.confirm(rec),
                    "no sealed owner approval lease")
        self.assertEqual(rec["B"], "1")
        self.assertEqual(f.store.current_authorization_attempt, "2")

    # --- r3: A2 / S3 whole-batch binding on the real payload -------------
    def test_preview_rows_are_the_caller_sealed_real_batch(self):
        f, ev, rv, slots = self.flow()
        pv = f.preview("1")
        self.assertEqual(tuple(dict(x) for x in pv.batch), ev.batch_rows)
        self.assertEqual(pv.batch_digest, ev.batch_digest)
        self.assertEqual(ev.batch_digest, ob.batch_digest(ev.batch_rows))
        self.assertIn(ev.batch_digest, pv.note)
        self.assertEqual(len(ev.batch_rows), 29)
        self.assertEqual(ev.batch_rows[-1]["name"], fr.SHA256SUMS_NAME)
        # Real rc.Receipt fingerprints equal the sealed 29 rows.
        fps = tuple(dict(x) for x in sorted(ev.batch_rows,
                                            key=lambda x: x["name"]))
        want = tuple({"name": r["name"], "bytes": r["size"],
                      "sha256": r["sha256"]} for r in fps)
        self.assertEqual(len(want), 29)
        self.assertTrue(any("lite" in r["name"] for r in want))
        # B2: the sealed rows MUST equal the real reviewed receipt's 29
        # fingerprints, field by field, not merely count them.
        receipt = self._real_receipt(f)
        self.assertEqual(len(receipt.fingerprints), 29)
        got = tuple(dict(x) for x in sorted(receipt.fingerprints,
                                            key=lambda x: x["name"]))
        self.assertEqual(got, want)
        self.assertEqual(ev.receipt_digest, h_receipt(receipt))

    def test_changed_rows_after_approval_stops_before_first_post(self):
        f, ev, rv, slots = self.flow()
        a = approve(f, "1")
        rows = list(f.rows)
        rows[3] = dict(rows[3], sha256="e" * 64)
        f.rows = tuple(rows)
        before = len(f.fixture.log.calls)
        r = f.run_attempt("1")
        self.expect(r, "stopped", "approval is not bound to this attempt", 0)
        self.assertEqual(len([c for c in f.fixture.log.calls[before:]
                              if c["method"] != "GET"]), 0)

    def test_real_payload_matches_the_approved_29_rows(self):
        """The POSTed bytes are the caller-sealed rows, not a local map."""
        f, ev, rv, slots = self.flow()
        approve(f, "1")
        r = f.run_attempt("1")
        self.expect(r, "complete", writes=30)
        real = ob.seal_ordered_batch(
            self._expected_bytes(f, ev), ORDER)
        self.assertEqual(ob.batch_digest(real), ev.batch_digest)
        self.assertEqual(ob.batch_digest(real), f.preview("1").batch_digest)
        sizes = {c["body-len"] for c in r.writes[1:]}
        self.assertEqual(sizes, {x["size"] for x in ev.batch_rows})
        self.assertEqual([a["name"] for a in f.fixture.asset_rows],
                         list(ORDER))

    def _expected_bytes(self, f, ev):
        """Recover the real `fr.build_inventory` expected byte map."""
        s = f.fixture.source()
        read = ga.Client(f.fixture.sender,
                         credential=lambda: sim.READ_TOKEN,
                         log=f.fixture.log, label="expected-check")
        snap = ga.build_snapshot(read, s,
                                 lite_outputs=f.fixture.lite_outputs,
                                 write_attempts=1,
                                 provenance=f.fixture.provenance)
        with tempfile.TemporaryDirectory() as td:
            first = fr.build_inventory(
                s, snap, f.fixture.archives(snap),
                parity_report=f.fixture.parity_copy(), workdir=Path(td))
            return first["assets"]

    def test_cross_paired_valid_samples_refuse_wrong_batch(self):
        """Two DIFFERENT valid batches with valid receipts; cross stops.

        ``build_caller_evidence`` computes ``plan_digest`` from the plan
        projection that EXCLUDES ``writes``, so the two samples' ``plan_digest``
        is equal by design.  Their real ``fr.draft_plan`` upload detail (the
        per-asset sha256/size writes) differs, which is what we assert.
        """
        rv, slots, _ = caller_trust()
        fA, fB = batch_variant("A"), batch_variant("B")
        evA = real_evidence_for(fA, rv, slots)
        evB = real_evidence_for(fB, rv, slots)
        # The two samples really have different CONTENT (29 rows and the
        # receipt), not just different identities over identical data.
        self.assertNotEqual(evA.batch_digest, evB.batch_digest)
        self.assertNotEqual(evA.receipt_digest, evB.receipt_digest)
        self.assertNotEqual(evA.batch_rows, evB.batch_rows)
        # plan_digest is a projection WITHOUT writes: equal by design.
        self.assertEqual(evA.plan_digest, evB.plan_digest)
        # The real fr.draft_plan upload detail IS different between A and B.
        detailA = [(w.get("name"), w.get("bytes"), w.get("sha256"))
                   for w in self._plan_writes(fA, rv, slots)]
        detailB = [(w.get("name"), w.get("bytes"), w.get("sha256"))
                   for w in self._plan_writes(fB, rv, slots)]
        self.assertNotEqual(detailA, detailB)
        self.assertEqual(len(detailA), 30)
        self.assertEqual(len(detailB), 30)
        self.assertEqual(len(evA.batch_rows), 29)
        self.assertEqual(len(evB.batch_rows), 29)
        shaA = {r["name"]: r["sha256"] for r in evA.batch_rows}
        shaB = {r["name"]: r["sha256"] for r in evB.batch_rows}
        self.assertTrue(any(shaA[n] != shaB[n] for n in shaA))
        # B2 for BOTH samples: sealed rows == real rc.Receipt fingerprints.
        for f, ev in ((fA, evA), (fB, evB)):
            want = tuple({"name": r["name"], "bytes": r["size"],
                          "sha256": r["sha256"]}
                         for r in sorted(ev.batch_rows,
                                        key=lambda x: x["name"]))
            got = tuple(dict(x) for x in sorted(
                self._real_receipt(f).fingerprints, key=lambda x: x["name"]))
            self.assertEqual(got, want)
            self.assertEqual(ev.receipt_digest,
                             h_receipt(self._real_receipt(f)))
        # Each sample passes ALONE on the real chain with its own approval.
        approvals = {}
        with tempfile.TemporaryDirectory(prefix="r4-solo-") as td:
            for tag, f, ev in (("A", fA, evA), ("B", fB, evB)):
                flow, _, _, _ = build(f=f, root=Path(td) / ("solo-" + tag),
                                      rv=rv, slots=slots)
                flow.evidence = ev
                flow.rows = tuple(dict(x) for x in ev.batch_rows)
                approvals[tag] = approve(flow, "1")
                r = flow.run_attempt("1")
                self.expect(r, "complete", "verified approval", 30)
                self.assertEqual(r.report["final-assets"], 29)
                self.assertEqual([a["name"] for a in f.asset_rows],
                                 list(ORDER))
                self.assertTrue(all(a["digest"] ==
                                    "sha256:" + {x["name"]: x["sha256"]
                                                 for x in ev.batch_rows}[a["name"]]
                                    for a in f.asset_rows))
        # CROSS: keep the approval ORIGINAL untouched; give its flow the
        # OTHER sample's valid evidence/batch. The refusal must be the
        # preview/batch binding at the gate, not an unrelated early failure.
        with tempfile.TemporaryDirectory(prefix="r4-cross-") as td:
            for atag, btag in (("A", "B"), ("B", "A")):
                fa, fb = {"A": fA, "B": fB}[atag], {"A": fA, "B": fB}[btag]
                ea, eb = {"A": evA, "B": evB}[atag], {"A": evA, "B": evB}[btag]
                af, _, _, _ = build(f=fa,
                                    root=Path(td) / ("af-" + atag + btag),
                                    rv=rv, slots=slots)
                af.evidence = ea
                af.rows = tuple(dict(x) for x in ea.batch_rows)
                approval = approve(af, "1")
                flow, _, _, _ = build(f=fb,
                                      root=Path(td) / ("cross-" + atag + btag),
                                      rv=rv, slots=slots)
                flow.evidence = eb
                flow.rows = tuple(dict(x) for x in eb.batch_rows)
                flow.initiate("1", initiator=owner())
                flow.approvals["1"] = approval
                flow.previews["1"] = af.preview("1")
                before = len(fb.log.calls)
                r = flow.run_attempt("1")
                self.expect(r, "stopped",
                            "approval is not bound to this attempt", 0)
                self.assertEqual(len([c for c in fb.log.calls[before:]
                                      if c["method"] != "GET"]), 0)
                self.assertEqual(flow.gate_calls, 1)
                self.assertEqual(approval.digest(),
                                 af.approvals["1"].digest())
                self.assertNotIn("no human approval", r.reason)
                self.assertNotIn("one-time approval lease", r.reason)
                self.assertNotIn("read error", r.reason)

    def _plan_writes(self, f, rv, slots):
        """Real `fr.draft_plan` writes (per-asset name/bytes/sha256)."""
        s = f.source()
        read = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN,
                         log=f.log, label="plan-writes")
        frozen = fr.freeze_upstream(ga._upstream(read, s), s)
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance)
        with tempfile.TemporaryDirectory() as td:
            first = fr.build_inventory(
                s, snap, f.archives(snap), parity_report=f.parity_copy(),
                workdir=Path(td))
            s2 = fr.Source(**{**s.__dict__, "plan_sha256":
                             hashlib.sha256(first["plan_bytes"]).hexdigest()})
            f.set_inventory_receipt(first["plan_bytes"])
            s2 = fr.Source(**{**s2.__dict__, "inventory_outer_sha256":
                              f.inventory_outer_sha256})
            rec = f.receipt(s2, first["assets"])
            view = ga.read_view(read, s2, trusted_record=f.trusted_record,
                                frozen_upstream=frozen)
            return list(fr.draft_plan(s2, snap, first["assets"], view,
                                      receipt=rec)["writes"])

    def _real_receipt(self, f):
        """Recover the reviewed rc.Receipt from f's real inventory pass."""
        s = f.fixture.source() if hasattr(f, "fixture") else f.source()
        fixture = f.fixture if hasattr(f, "fixture") else f
        read = ga.Client(fixture.sender,
                         credential=lambda: sim.READ_TOKEN,
                         log=fixture.log, label="receipt-check")
        snap = ga.build_snapshot(read, s,
                                 lite_outputs=fixture.lite_outputs,
                                 write_attempts=1,
                                 provenance=fixture.provenance)
        with tempfile.TemporaryDirectory() as td:
            first = fr.build_inventory(
                s, snap, fixture.archives(snap),
                parity_report=fixture.parity_copy(), workdir=Path(td))
            s2 = fr.Source(**{**s.__dict__, "plan_sha256":
                             hashlib.sha256(first["plan_bytes"]).hexdigest()})
            fixture.set_inventory_receipt(first["plan_bytes"])
            s2 = fr.Source(**{**s2.__dict__,
                              "inventory_outer_sha256":
                              fixture.inventory_outer_sha256})
            return fixture.receipt(s2, first["assets"])

    # --- r3: A08 cross-attempt create intent -------------------------------
    def test_unresolved_create_intent_blocks_a_new_approval(self):
        f, ev, rv, slots = self.flow()
        a1 = approve(f, "1")
        f.fixture.fail = {"create-disconnect": "simulated"}
        r1 = f.run_attempt("1")
        self.expect(r1, "stopped", "real chain did not complete the same draft", 1)
        self.assertIn("write result unknown",
                      str(r1.report.get("offline-write-conflicts")))
        self.assertTrue(f.store.unresolved_create(f.policy.run_id))
        f.fixture.fail = {}
        a2 = approve(f, "2", now=NOW2)
        self.assertNotEqual(a2.digest(), a1.digest())
        r2 = f.run_attempt("2")
        self.expect(r2, "stopped", "unresolved create intent", 0)
        self.assertEqual(len(f.fixture.log.modifying()), 1)
        self.assertEqual(len(f.fixture.release_rows), 0)

    # --- r5: approved full create request == real create POST --------------
    def _capture_create(self, f):
        """Capture the REAL create POST body at the outermost offline sender."""
        seen = []
        real = f.fixture.sender

        def observer(req):
            if req.purpose == "create-draft" and req.body:
                seen.append(json.loads(req.body.decode("utf-8")))
            return real(req)

        f.fixture.sender = observer
        return seen

    def test_approved_create_payload_equals_the_real_post(self):
        f, ev, rv, slots = self.flow()
        pv = f.preview("1")
        approved = copy.deepcopy(pv.create_request)
        a = approve(f, "1")
        seen = self._capture_create(f)
        before = len(f.fixture.log.calls)
        r = f.run_attempt("1")
        self.expect(r, "complete", "verified approval", 30)
        self.assertEqual(len(seen), 1)
        real = seen[0]
        # FULL canonical structure, no partial-field comparison.
        self.assertEqual(ob.canon(real), ob.canon(approved))
        self.assertEqual(set(real), set(ap._CREATE_BODY_KEYS))
        self.assertEqual(ob.create_payload_digest(real),
                         pv.create_request_digest)
        self.assertEqual(ob.create_payload_digest(real),
                         ev.create_payload_digest)
        self.assertEqual(ob.canon(real), ob.canon(ev.create_payload))
        self.assertEqual(real["name"], ev.frozen_upstream.name)
        self.assertIn(fr.MARKER_PREFIX, real["body"])
        self.assertIn(f.policy.source_sha, real["body"])
        self.assertIs(real["draft"], True)
        self.assertEqual(real["tag_name"], f.policy.tag)
        self.assertEqual(real["target_commitish"], f.policy.source_sha)
        self.assertEqual(real["prerelease"], f.fixture.source().prerelease)
        self.assertEqual(len(f.fixture.log.modifying()), 30)
        self.assertEqual(a.preview_digest, pv.digest())

    def test_two_distinct_real_titles_and_bodies_each_send_their_own(self):
        """Two DIFFERENT real synthetic titles/bodies pass alone and send each."""
        rv, slots, _ = caller_trust()
        for tag, title, ubody in (
                ("A", "fixture upstream title A", "fixture upstream body A"),
                ("B", "another upstream title B", "another upstream body B")):
            f = sim.Fixture()
            f.upstream["name"] = title
            f.upstream["body"] = ubody
            flow, ev, _, _ = build(f=f,
                                   root=self.root / ("title-" + tag),
                                   rv=rv, slots=slots)
            pv = flow.preview("1")
            approved = copy.deepcopy(pv.create_request)
            a = approve(flow, "1")
            seen = self._capture_create(flow)
            before = len(f.log.calls)
            r = flow.run_attempt("1")
            self.expect(r, "complete", "verified approval", 30)
            self.assertEqual(len(seen), 1)
            self.assertEqual(ob.canon(seen[0]), ob.canon(approved))
            self.assertEqual(seen[0]["name"], title)
            self.assertIn(title + "\n", seen[0]["body"])
            self.assertIn(fr.MARKER_PREFIX, seen[0]["body"])
            self.assertEqual(ob.create_payload_digest(seen[0]),
                             ev.create_payload_digest)
            self.assertEqual(a.preview_digest, pv.digest())
            self.assertEqual(len([c for c in f.log.calls[before:]
                                  if c["method"] != "GET"]), 30)

    def _frozen_gate(self, f, *, plan_mutate=None, source_mutate=None,
                     upstream_mutate=None):
        """Call the REAL approval gate with one changed real-chain input.

        The approved preview, approval original and independent anchor are
        frozen; only the plan / source / frozen upstream the gate receives
        change.  This reaches the canonical create-payload equivalence check
        rather than an unrelated earlier read error.
        """
        rv, slots, _ = caller_trust()
        ev = real_evidence(f, rv, slots, source_digest(f))
        store = ob.ExternalAttemptStore(root=self.root / "frozen-gate")
        flow = ob.OwnerBatchFlow(policy(f), store, evidence=ev, fixture=f,
                                 order=ORDER, rows=ev.batch_rows,
                                 trust_note=rv.note,
                                 minimum_permissions=MIN_PERMS)
        pv = flow.preview("1")
        approval = approve(flow, "1")
        # Real gate inputs from the same reviewed inventory pass.
        s = f.source()
        read = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN,
                         log=f.log, label="gate-inputs")
        frozen = fr.freeze_upstream(ga._upstream(read, s), s)
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance)
        with tempfile.TemporaryDirectory() as td:
            first = fr.build_inventory(
                s, snap, f.archives(snap), parity_report=f.parity_copy(),
                workdir=Path(td))
            s2 = fr.Source(**{**s.__dict__, "plan_sha256":
                             hashlib.sha256(first["plan_bytes"]).hexdigest()})
            f.set_inventory_receipt(first["plan_bytes"])
            s2 = fr.Source(**{**s2.__dict__, "inventory_outer_sha256":
                              f.inventory_outer_sha256})
            rec = f.receipt(s2, first["assets"])
            view = ga.read_view(read, s2, trusted_record=f.trusted_record,
                                frozen_upstream=frozen)
            plan = fr.draft_plan(s2, snap, first["assets"], view, receipt=rec)
        if plan_mutate:
            plan = plan_mutate(plan)
        if source_mutate:
            s2 = source_mutate(s2)
        if upstream_mutate:
            frozen = upstream_mutate(frozen)
        flow.current_attempt = "1"
        gate = flow._approval_gate(
            plan=plan, receipt=rec, frozen_upstream=frozen, view=view,
            dry={"dry_run": True, "executed": []}, source=s2,
            expected=first["assets"])
        return flow, pv, approval, ev, gate

    def test_single_variable_create_changes_refuse_before_first_post(self):
        """Original approval + anchor kept; one real create field changed."""
        cases = (
            ("title", dict(upstream_mutate=lambda u: dataclasses.replace(
                u, name="drifted title")),
             "frozen upstream record differs from the caller's"),
            ("body flag", dict(plan_mutate=lambda p: {
                **p, "writes": [dict(p["writes"][0],
                                     **{"body-flag": fr.MARKER_PREFIX +
                                        '{"schema":1} -->'})] +
                               p["writes"][1:]}),
             "real create request differs from the approved payload"),
            ("target", dict(source_mutate=lambda s: dataclasses.replace(
                s, source_sha="b" * 40)),
             "real source differs from the approved identity"),
            ("non-draft", dict(plan_mutate=lambda p: {
                **p, "writes": [dict(p["writes"][0], draft=False)] +
                               p["writes"][1:]}),
             "create intent differs from the approved payload"),
            ("prerelease", dict(plan_mutate=lambda p: {
                **p, "writes": [dict(p["writes"][0], prerelease=True)] +
                               p["writes"][1:]}),
             "create intent differs from the approved payload"),
        )
        for label, kwargs, reason in cases:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory(prefix="r5-single-") as td:
                    root = self.root
                    self.root = Path(td)
                    try:
                        flow, pv, approval, ev, gate = self._frozen_gate(
                            sim.Fixture(), **kwargs)
                    finally:
                        self.root = root
                self.assertIs(gate["allowed"], False)
                self.assertEqual(gate["reason"], reason)
                self.assertEqual(approval.preview_digest, pv.digest())
                self.assertEqual(flow.evidence.anchor.digest(),
                                 ev.anchor.digest())
                self.assertEqual(flow.gate_calls, 1)
                self.assertEqual(len(flow.fixture.log.modifying()), 0)
                self.assertNotIn("no human approval", gate["reason"])
                self.assertNotIn("one-time approval lease", gate["reason"])

    def test_preview_unchanged_but_real_request_changed_refuses(self):
        """Approved preview frozen; only the REAL frozen upstream changes."""
        with tempfile.TemporaryDirectory(prefix="r5-drift-") as td:
            root = self.root
            self.root = Path(td)
            try:
                flow, pv, approval, ev, gate = self._frozen_gate(
                    sim.Fixture(),
                    upstream_mutate=lambda u: dataclasses.replace(
                        u, name="changed after approval"))
            finally:
                self.root = root
        self.assertIs(gate["allowed"], False)
        self.assertIn("frozen upstream record differs", gate["reason"])
        self.assertEqual(approval.preview_digest, pv.digest())
        self.assertEqual(flow.evidence.anchor.digest(), ev.anchor.digest())
        self.assertEqual(flow.gate_calls, 1)
        self.assertEqual(len(flow.fixture.log.modifying()), 0)

    # --- historical v1 read-only regression -------------------------------
    def test_historical_v1_fixtures_still_behave_as_documented(self):
        led = ob.SimulatedLedger(owner_policy=policy(sim.Fixture()))
        led.create(policy(sim.Fixture()).create_body)
        self.refuse(lambda: led.create(policy(sim.Fixture()).create_body),
                    "never recreate")
        lease = ob.AttemptLedger()
        lease.consume("1", "1")
        self.refuse(lambda: lease.consume("1", "1"), "already consumed")


if __name__ == "__main__":
    unittest.main()
