#!/usr/bin/env python3
"""Offline tests of the #26 owner-approval / first-batch state machine.

Stdlib unittest only, synthetic data only.  No network (``socket.socket`` is
replaced by a test double in ``setUp``), no real sender, credential, GitHub,
Actions, workflow, environment, tag, draft, upload, publish or product ZIP.
The 29-name matrix comes from the REAL ``fr.expected_asset_names`` and the
29th asset from ``fr.sums_from_fingerprints``; no second matrix is invented.

The existing ``approval.py`` judgement is consumed, never weakened: its
``scope``, ``SCHEMA`` and four ``REQUIRES`` are asserted unchanged, and a
replayed verdict never grants a second execution.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import socket
import unittest

import approval as ap
import fork_release as fr
import owner_batch as ob
import test_approval as ta

V = "0.24.7"
REPO = "example/fake-fork"
REPO_ID = "700001"
F = "c" * 40
Y = "d" * 40
RUN = "710001"
INV = "710002"
OWNER = ob.OwnerIdentity(login="fake-owner", id="700010", type="User")
OTHER = {"login": "fake-other", "id": 700011, "node_id": "MDQ6VXNlcjE=",
         "type": "User", "site_admin": False}
BOT = {"login": "github-actions[bot]", "id": 41898282,
       "node_id": "BOT", "type": "Bot", "site_admin": False}
NOW1 = "20261227T100500Z"
NOW2 = "20261227T101500Z"
MIN_PERMS = ("contents: write (draft only)", "actions: read")
ORDER = ob.reviewed_manifest(V)
CONTENTS = {n: ("fixture-byte/" + n).encode() for n in ORDER[:-1]}
SUMS = fr.sums_from_fingerprints(
    {n: hashlib.sha256(b).hexdigest() for n, b in CONTENTS.items()})
SOURCE = ob.h({"source": "synthetic-sealed-first-source-head",
               "version": V, "run_id": RUN, "inventory_id": INV})
CREATE_BODY = {"tag_name": "v" + V, "name": "fixture-release-v" + V,
               "body": "fixture create body v" + V + "\n"
                       + fr.MARKER_PREFIX + '{"schema":1} -->',
               "draft": True, "prerelease": True, "target_commitish": F}


def policy(**kw):
    fields = dict(kind="pc26-owner-batch-policy-v1", schema=ob.SCHEMA,
                  owner=OWNER, repository=REPO, repository_id=REPO_ID,
                  version=V, tag="v" + V, source_sha=F, tree_sha=Y,
                  run_id=RUN, inventory_id=INV,
                  manifest_digest=ob.manifest_digest(ORDER),
                  create_body=CREATE_BODY, minimum_permissions=MIN_PERMS,
                  publish=0)
    fields.update(kw)
    return ob.OwnerPolicy(**fields)


def flow(**kw):
    p = kw.pop("policy", None) or policy()
    led = kw.pop("ledger", None) or ob.SimulatedLedger()
    return ob.OwnerBatchFlow(p, led, contents=CONTENTS,
                             source_digest=kw.pop("source_digest", SOURCE),
                             minimum_permissions=MIN_PERMS, **kw)


def owner():
    return {"login": OWNER.login, "id": int(OWNER.id),
            "node_id": "MDQ6VXNlcjE=", "type": "User", "site_admin": False}


def approve(f, attempt, *, actor=None, initiator=None, now=NOW1, note=None):
    pv = f.initiate(attempt, initiator=initiator or owner())
    return f.approve(pv, actor=actor or owner(),
                     initiator=initiator or owner(),
                     note=note or pv.note, now=now)


class NetworkBlocked:
    def __call__(self, *a, **k):
        raise AssertionError("network access is not allowed in owner-batch tests")

    def __getattr__(self, name):
        raise AssertionError("network access is not allowed in owner-batch tests")


class OwnerBatchTests(unittest.TestCase):
    def setUp(self):
        self._socket = socket.socket
        socket.socket = NetworkBlocked()

    def tearDown(self):
        socket.socket = self._socket

    def ok(self, **kw):
        f = flow(**kw)
        a = approve(f, "1")
        return f, a, f.run_attempt("1")

    def expect(self, r, outcome, reason=None, writes=None):
        self.assertEqual(r.outcome, outcome, r.reason)
        if reason:
            self.assertIn(reason, r.reason)
        if writes is not None:
            self.assertEqual(len(r.writes), writes, r.reason)

    def refuse(self, fn, reason=None):
        with self.assertRaises((ob.Refuse, ap.Refuse)) as cm:
            fn()
        if reason:
            self.assertIn(reason, str(cm.exception))
        return str(cm.exception)

    # --- the reviewed matrix and the frozen policy ------------------------
    def test_reviewed_matrix_is_the_real_29_name_set(self):
        self.assertEqual(len(ORDER), 29)
        self.assertEqual(ORDER[-1], fr.SHA256SUMS_NAME)
        self.assertEqual(set(ORDER), set(fr.expected_asset_names(V)))
        self.assertTrue(any("lite" in n for n in ORDER))
        self.assertEqual(tuple(sorted(ORDER[:-1])), ORDER[:-1])
        self.assertEqual(ob.manifest_digest(ORDER), policy().manifest_digest)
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
        self.refuse(lambda: ob.batch_digest(tuple(reversed(rows))),
                    "wrong order")
        self.refuse(lambda: ob.batch_digest(tuple(
            list(rows[:28]) + [dict(rows[28], order=3)])), "wrong order")
        self.refuse(lambda: ob.batch_digest(tuple(rows[:-1])),
                    "exactly 29")

    def test_batch_fingerprints_refuse_bad_content(self):
        self.refuse(lambda: ob.batch_fingerprints(ORDER, {}), "content")
        bad = dict(CONTENTS, **{ORDER[0]: b""})
        self.refuse(lambda: ob.batch_fingerprints(ORDER, bad), "zero-byte")
        missing = dict(CONTENTS)
        del missing[ORDER[2]]
        self.refuse(lambda: ob.batch_fingerprints(ORDER, missing), "content")

    def test_policy_check_is_strict(self):
        p = policy()
        hp = ob.check_owner_policy(p)
        self.assertEqual(hp, p.digest())
        self.assertEqual(p.owner.as_mapping(),
                         {"login": "fake-owner", "id": "700010", "type": "User"})
        self.assertNotIn("enabled", p.object())
        self.assertNotIn("test", p.object())
        self.assertNotIn("dry_run", p.object())

    def test_policy_negatives(self):
        for kw, reason in (
                ({"kind": "other"}, "unreviewed owner-batch policy"),
                ({"schema": "other"}, "unreviewed owner-batch policy"),
                ({"owner": ob.OwnerIdentity("fake-owner", "700010", "Bot")},
                 "fixed official User"),
                ({"tag": "v0.24.8"}, "frozen version"),
                ({"source_sha": "bad"}, None),
                ({"manifest_digest": "not-a-digest"}, None),
                ({"publish": 1}, "publication is out of scope"),
                ({"minimum_permissions": ()}, "minimum permission"),
                ({"create_body": dict(CREATE_BODY, draft=False)},
                 "create body differs"),
                ({"create_body": dict(CREATE_BODY, target_commitish="a" * 40)},
                 "create body differs")):
            self.refuse(lambda kw=kw: ob.check_owner_policy(policy(**kw)),
                        reason)

    # --- approval preview -------------------------------------------------
    def test_preview_binds_every_field_and_shows_all_29(self):
        pv = flow().preview("1")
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
        self.assertEqual(pv.create_request["target_commitish"], F)
        self.assertEqual(pv.owner, OWNER.as_mapping())
        self.assertEqual(pv.policy_digest, policy().digest())
        self.assertEqual(pv.manifest_digest, ob.manifest_digest(ORDER))
        self.assertEqual(pv.batch_digest, ob.batch_digest(
            ob.batch_fingerprints(ORDER, CONTENTS)))
        self.assertEqual(pv.source_digest, SOURCE)
        self.assertEqual(pv.attempt, "1")
        # No draft number exists before a create.
        self.assertNotIn("draft-id", text)
        self.assertNotIn("release-id", text)
        self.assertEqual(len(text.splitlines()), 11 + 29 + 2)

    def test_preview_refuses_changed_manifest_or_zero_source(self):
        f = flow()
        self.refuse(lambda: f.preview("1",) if False else ob.build_preview(
            policy(), attempt="1", order=ORDER[:-1], rows=f.rows,
            source_digest=SOURCE), "reviewed 29-name matrix")
        self.refuse(lambda: ob.build_preview(
            policy(manifest_digest="e" * 64), attempt="1", order=ORDER,
            rows=f.rows, source_digest=SOURCE), "frozen policy")
        self.refuse(lambda: ob.build_preview(
            policy(), attempt="1", order=ORDER, rows=f.rows,
            source_digest=ob.ZERO), "sealed frozen first-source")
        self.refuse(lambda: f.preview("0"), None)
        self.refuse(lambda: f.preview("21"), "bounded offline range")

    def test_preview_note_is_deterministic_and_round_bound(self):
        f = flow()
        p1, p2 = f.preview("1"), f.preview("1")
        self.assertEqual(p1.note, p2.note)
        self.assertEqual(p1.digest(), p2.digest())
        self.assertNotEqual(p1.note, f.preview("2").note)
        self.assertNotEqual(p1.digest(), f.preview("2").digest())
        for t in p1.note.split(" "):
            self.assertRegex(t, r"^[0-9A-Za-z._:-]+$")

    # --- the human approval itself ----------------------------------------
    def test_owner_may_initiate_then_approve_once(self):
        f = flow()
        pv = f.initiate("1", initiator=owner())
        a = f.approve(pv, actor=owner(), initiator=owner(),
                      note=pv.note, now=NOW1)
        self.assertEqual(a.owner, OWNER.as_mapping())
        self.assertEqual(a.initiator["login"], OWNER.login)
        self.assertEqual(a.attempt, "1")
        self.assertEqual(a.preview_digest, pv.digest())
        self.assertEqual(("initiated", "1", pv.digest()), f.journal[0])
        self.assertEqual(("approved", "1", a.digest()), f.journal[1])
        self.assertEqual(f.leases.states, {})

    def test_approval_is_not_initiation_and_actor_must_be_fixed_owner(self):
        f = flow()
        pv = f.initiate("1", initiator=owner())
        self.assertIsNone(f.approvals.get("1"))
        self.refuse(lambda: f.approve(pv, actor=OTHER, initiator=owner(),
                                      note=pv.note, now=NOW1),
                    "official identity differs")
        self.refuse(lambda: f.approve(pv, actor=BOT, initiator=owner(),
                                      note=pv.note, now=NOW1), None)
        self.assertEqual(f.approvals, {})
        r = f.run_attempt("1")
        self.expect(r, "stopped", "no human approval", 0)

    def test_no_general_self_review_switch(self):
        f = flow()
        pv = f.initiate("1", initiator=owner())
        # A self-review flag on the actor is ignored; only the frozen owner
        # identity is the authority.
        self.refuse(lambda: f.approve(pv,
                                     actor=dict(OTHER, self_review_allowed=True),
                                     initiator=owner(), note=pv.note,
                                     now=NOW1), "official identity differs")
        self.assertNotIn("self_review", ob.OwnerPolicy.__dataclass_fields__)
        self.assertNotIn("enabled", ob.OwnerPolicy.__dataclass_fields__)

    def test_wrong_note_or_duplicate_approval_refused(self):
        f = flow()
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
        f = flow()
        pv = f.initiate("1", initiator=OTHER)
        a = f.approve(pv, actor=owner(), initiator=OTHER,
                      note=pv.note, now=NOW1)
        self.assertEqual(a.initiator["login"], OTHER["login"])
        self.assertEqual(a.owner, OWNER.as_mapping())

    # --- the happy path ---------------------------------------------------
    def test_one_approval_gives_1_create_and_29_ordered_uploads(self):
        f, a, r = self.ok()
        self.expect(r, "complete", "one approval", 30)
        self.assertEqual(r.writes[0]["kind"], "create-draft")
        self.assertEqual([w["name"] for w in r.writes[1:]], list(ORDER))
        self.assertEqual(len([w for w in r.writes if w["kind"] == "upload"]), 29)
        did = f.ledger.releases[0]["id"]
        self.assertEqual(r.draft_id, did)
        self.assertEqual(len(f.ledger.releases), 1)
        self.assertEqual(len(f.ledger.assets), 29)
        self.assertTrue(fr._author_ok(f.ledger.read_back(did)["author"]))
        self.assertTrue(f.ledger.releases[0]["draft"])
        self.assertIn(fr.MARKER_PREFIX, f.ledger.releases[0]["body"])
        self.assertTrue(all(x["release-id"] == did for x in f.ledger.assets))
        self.assertTrue(all(x["state"] == "uploaded" for x in f.ledger.assets))
        self.assertEqual({x["name"] for x in f.ledger.assets}, set(ORDER))
        self.assertEqual(f.leases.states, {RUN + "/1": "complete"})
        # The ID came from the ACTUAL 201 response, never from a fixture.
        self.assertEqual(did, "90000000001")
        self.assertEqual(r.preview_digest, f.preview("1").digest())
        self.assertIn(("readback-confirmed", "1", did), r.journal)
        self.assertGreater(f.recheck_count, 29)

    def test_create_precedes_every_upload_and_sums_is_last(self):
        f, a, r = self.ok()
        self.assertEqual(r.writes[0]["kind"], "create-draft")
        self.assertEqual(r.writes[-1]["name"], fr.SHA256SUMS_NAME)
        self.assertEqual(len({w["name"] for w in r.writes[1:]}), 29)
        self.assertTrue(all(w["release-id"] == r.draft_id
                            for w in r.writes[1:]))

    def test_replay_of_same_attempt_adds_zero_writes(self):
        f, a, r1 = self.ok()
        n = len(f.ledger.writes)
        r2 = f.run_attempt("1")
        self.expect(r2, "stopped", "one-time lease was already consumed", 0)
        self.assertEqual(len(f.ledger.writes), n)
        self.assertEqual(len(f.ledger.assets), 29)
        self.assertEqual(len(f.ledger.releases), 1)

    def test_no_approval_means_zero_writes(self):
        f = flow()
        r = f.run_attempt("1")
        self.expect(r, "stopped", "no human approval", 0)
        self.assertEqual(f.ledger.writes, [])
        self.assertEqual(f.leases.states, {})

    # --- refusal boundaries -----------------------------------------------
    def test_old_approval_reused_for_new_attempt_refused(self):
        f = flow()
        a1 = approve(f, "1")
        r = f.run_attempt("2", approval=a1, preview=f.preview("2"))
        self.expect(r, "stopped", "an old approval is reused", 0)
        self.assertEqual(f.ledger.writes, [])

    def test_changed_batch_after_approval_refused(self):
        f = flow()
        approve(f, "1")
        rows = list(f.rows)
        rows[3] = dict(rows[3], sha256="e" * 64)
        f.rows = tuple(rows)
        r = f.run_attempt("1")
        self.expect(r, "stopped", "changed manifest or target", 0)
        self.assertEqual(f.ledger.writes, [])

    def test_changed_target_or_policy_after_approval_refused(self):
        f = flow()
        approve(f, "1")
        f.policy = policy(repository="example/other-fork")
        r = f.run_attempt("1")
        self.expect(r, "stopped", "changed manifest or target", 0)
        self.assertEqual(f.ledger.writes, [])

    def test_changed_create_request_after_approval_refused(self):
        f = flow()
        approve(f, "1")
        f.policy = policy(create_body=dict(CREATE_BODY, name="other-name"))
        r = f.run_attempt("1")
        self.expect(r, "stopped", "changed manifest or target", 0)
        self.assertEqual(f.ledger.writes, [])

    def test_source_drift_before_and_during_writes_refused(self):
        f = flow()
        approve(f, "1")
        f.source_digest = "f" * 64
        self.expect(f.run_attempt("1"), "stopped", None, 0)
        g = flow()
        approve(g, "1")
        g.source_anchor = "e" * 64
        r = g.run_attempt("1")
        self.expect(r, "stopped", "frozen first-source record drifted", 0)
        self.assertEqual(g.ledger.writes, [])

    def test_frozen_source_anchor_is_independent_and_recomputable(self):
        p = policy()
        self.assertEqual(ob.frozen_source_digest(p, SOURCE),
                         ob.frozen_source_digest(policy(), SOURCE))
        self.assertNotEqual(ob.frozen_source_digest(p, SOURCE),
                            ob.frozen_source_digest(p, "f" * 64))
        self.assertNotEqual(ob.frozen_source_digest(p, SOURCE),
                            ob.frozen_source_digest(
                                policy(repository="example/other-fork"), SOURCE))

    def test_minimum_permission_declaration_is_bound(self):
        p = policy(minimum_permissions=("contents: admin",))
        self.refuse(lambda: ob.OwnerBatchFlow(
            p, ob.SimulatedLedger(), contents=CONTENTS,
            source_digest=SOURCE, minimum_permissions=MIN_PERMS),
            "permission declaration differs")
        self.refuse(lambda: ob.OwnerBatchFlow(
            policy(), ob.SimulatedLedger(), contents=CONTENTS,
            source_digest=SOURCE, minimum_permissions=("contents: admin",)),
            "permission declaration differs")

    # --- partial failure, new approval, only missing ----------------------
    def test_partial_failure_needs_new_approval_and_only_fills_missing(self):
        led = ob.SimulatedLedger(fail_at=ORDER[5])
        f = flow(ledger=led)
        a1 = approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "stopped", "partial failure", 7)
        did = f.ledger.releases[0]["id"]
        self.assertEqual(len(f.ledger.asset_rows(did)), 6)
        before = len(f.ledger.writes)
        r2 = f.run_attempt("2")
        self.expect(r2, "stopped", "no human approval", 0)
        self.assertEqual(len(f.ledger.writes), before)
        r3 = f.run_attempt("2", approval=a1, preview=f.preview("2"))
        self.expect(r3, "stopped", "an old approval is reused", 0)
        self.assertEqual(len(f.ledger.writes), before)
        a2 = approve(f, "2", now=NOW2)
        self.assertEqual(a2.attempt, "2")
        self.assertNotEqual(a2.digest(), a1.digest())
        r4 = f.run_attempt("2")
        self.expect(r4, "complete", "one approval", 23)
        self.assertEqual([w["name"] for w in r4.writes], list(ORDER[6:]))
        self.assertTrue(all(w["kind"] == "upload"
                            and w["release-id"] == did for w in r4.writes))
        self.assertEqual(len(f.ledger.releases), 1)
        self.assertEqual({x["name"] for x in f.ledger.asset_rows(did)},
                         set(ORDER))
        self.assertEqual(len(f.ledger.asset_rows(did)), 29)
        self.assertTrue(f.ledger.releases[0]["draft"])
        self.assertEqual({w["name"] for w in f.ledger.writes
                          if w["kind"] == "upload"}, set(ORDER))
        self.assertEqual(f.leases.states,
                         {RUN + "/1": "stopped", RUN + "/2": "complete"})

    def test_retry_never_recreates_or_overwrites(self):
        led = ob.SimulatedLedger(fail_at=ORDER[0])
        f = flow(ledger=led)
        approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "stopped", "partial failure", 2)
        did = r1.draft_id
        approve(f, "2", now=NOW2)
        r2 = f.run_attempt("2")
        self.expect(r2, "complete", "one approval", 28)
        self.assertEqual(r2.draft_id, did)
        self.assertEqual(len(f.ledger.releases), 1)
        self.assertEqual(len({w["name"] for w in f.ledger.writes
                              if w["kind"] == "upload"}), 29)
        self.assertEqual(len([w for w in f.ledger.writes
                              if w["kind"] == "create-draft"]), 1)

    # --- unknown create result --------------------------------------------
    def test_unknown_create_stops_and_never_resends(self):
        led = ob.SimulatedLedger(create_unknown=True)
        f = flow(ledger=led)
        approve(f, "1")
        r1 = f.run_attempt("1")
        self.expect(r1, "stopped", "create result unknown", 1)
        self.assertEqual(len(f.ledger.releases), 1)
        self.assertEqual(f.ledger.assets, [])
        did = f.ledger.releases[0]["id"]
        before = len(f.ledger.writes)
        r2 = f.run_attempt("1")
        self.expect(r2, "stopped", "one-time lease", 0)
        self.assertEqual(len(f.ledger.writes), before)
        approve(f, "2", now=NOW2)
        r3 = f.run_attempt("2")
        self.expect(r3, "complete", "one approval", 29)
        self.assertEqual(r3.draft_id, did)
        self.assertTrue(all(w["kind"] == "upload" for w in r3.writes))
        self.assertEqual(len(f.ledger.releases), 1)
        self.assertEqual(len(f.ledger.assets), 29)

    def test_simulated_ledger_refuses_a_second_create(self):
        led = ob.SimulatedLedger(owner_policy=policy())
        led.create(CREATE_BODY)
        self.refuse(lambda: led.create(CREATE_BODY), "never recreate")

    def test_simulated_ledger_refuses_overwrite_and_bad_bytes(self):
        led = ob.SimulatedLedger(owner_policy=policy())
        led.create(CREATE_BODY)
        did = led.releases[0]["id"]
        row = ob.batch_fingerprints(ORDER, CONTENTS)[0]
        led.upload(did, dict(row), CONTENTS)
        self.refuse(lambda: led.upload(did, dict(row), CONTENTS),
                    "no overwrite")
        bad = dict(CONTENTS, **{ORDER[1]: b"wrong"})
        self.refuse(lambda: led.upload(did, dict(
            ob.batch_fingerprints(ORDER, CONTENTS)[1]), bad),
            "approved fingerprint")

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
        f = flow()
        a = approve(f, "1")
        pv = f.preview("1")
        self.assertIsNone(ob.verify_owner_decision(
            policy=f.policy, batch_approval=a, preview=pv, trust=None))
        self.refuse(lambda: ob.verify_owner_decision(
            policy=f.policy, batch_approval=dataclasses.replace(
                a, preview_digest="e" * 64), preview=pv, trust=None),
            "does not match the previewed round")

    def test_owner_decision_with_real_trust_slots(self):
        """The pure judgement is called with the caller's real trust slots."""
        tfx = ta.Fixture()
        tfx.now = ta.T_REVIEW_VERDICT
        f = flow()
        a = approve(f, "1")
        pv = f.preview("1")
        # The fixture's run/attempt is deliberately the same as this batch's,
        # so the pure verdict binds; only a mismatched round is refused.
        v = ob.verify_owner_decision(policy=f.policy, batch_approval=a,
                                     preview=pv, trust=tfx.kwargs())
        self.assertEqual(v.scope, "necessary-condition-only")
        self.assertEqual(v.run_id, a.run_id)
        self.assertEqual(v.attempt, a.attempt)
        self.assertEqual(tuple(v.requires), ap.REQUIRES)
        self.refuse(lambda: ob.verify_owner_decision(
            policy=f.policy, batch_approval=dataclasses.replace(
                a, run_id="799999"), preview=pv,
            trust=tfx.kwargs()), "does not bind this round")

    # --- module and data boundary -----------------------------------------
    def test_no_cli_sender_or_network_surface(self):
        import ast
        import inspect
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
        for name in ("urllib", "requests", "subprocess", "http", "socket"):
            self.assertFalse(hasattr(ob, name))
        self.assertFalse(hasattr(ob, "main"))
        self.assertTrue(ob.__file__.endswith("owner_batch.py"))

    def test_judgement_has_no_write_authority_or_production_claim(self):
        f, a, r = self.ok()
        self.assertEqual(policy().publish, 0)
        self.assertNotIn("published", [e[0] for e in r.journal])
        self.assertNotIn("clobber", ob.SimulatedLedger.__doc__.lower() or "")
        self.assertEqual(r.outcome, "complete")
        self.assertTrue(all("published" not in str(w) for w in r.writes))
        self.assertIsInstance(r.journal, tuple)
        self.assertIsInstance(r.writes, tuple)

    def test_attempt_result_and_dataclasses_are_immutable_where_declared(self):
        f, a, r = self.ok()
        self.assertTrue(dataclasses.is_dataclass(r))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            r.outcome = "changed"
        with self.assertRaises(dataclasses.FrozenInstanceError):
            a.attempt = "9"
        self.assertEqual(r.object()["outcome"], "complete")
        self.assertEqual(r.object()["preview_digest"], f.preview("1").digest())

    def test_no_mutation_of_inputs_by_the_flow(self):
        before = copy.deepcopy((CONTENTS, CREATE_BODY, ORDER, SOURCE))
        self.ok()
        self.assertEqual((CONTENTS, CREATE_BODY, ORDER, SOURCE), before)


    # --- independent anchor and rerun timing ------------------------------
    def test_independent_anchor_comes_from_a_real_first_verdict(self):
        tfx = ta.Fixture()
        tfx.now = ta.T_REVIEW_VERDICT
        v = tfx.verify()
        f = flow()
        anchor = f.seal_anchor(v)
        self.assertEqual(anchor.source,
                         "trusted-caller-first-review-anchor-v1")
        self.assertEqual(anchor.run_id, RUN)
        self.assertEqual(anchor.attempt, "1")
        self.assertEqual(anchor.verdict_digest, v.verdict_digest)
        self.assertEqual(anchor.scope, "necessary-condition-only")
        self.assertIn(("independent-anchor-sealed", "", anchor.digest()),
                      f.journal)
        self.refuse(lambda: f.seal_anchor(v), "already sealed")
        self.refuse(lambda: ob.seal_independent_anchor(None),
                    "first successful review verdict")
        self.refuse(lambda: ob.seal_independent_anchor("self-computed"),
                    "first successful review verdict")

    def test_anchor_cannot_be_self_computed_or_round_swapped(self):
        tfx = ta.Fixture()
        tfx.now = ta.T_REVIEW_VERDICT
        v = tfx.verify()
        f = flow()
        approve(f, "1")
        good = f.seal_anchor(v)
        f.independent_anchor = dataclasses.replace(
            good, verdict_digest=f.preview("1").digest())
        self.expect(f.run_attempt("1"), "stopped",
                    "independent anchor was self-computed", 0)
        f2 = flow()
        approve(f2, "1")
        f2.independent_anchor = dataclasses.replace(good, attempt="2")
        self.expect(f2.run_attempt("1"), "stopped",
                    "independent anchor is bound to another round", 0)

    def test_external_anchor_still_allows_the_happy_path(self):
        tfx = ta.Fixture()
        tfx.now = ta.T_REVIEW_VERDICT
        v = tfx.verify()
        f = flow()
        approve(f, "1")
        f.seal_anchor(v)
        r = f.run_attempt("1")
        self.expect(r, "complete", "one approval", 30)
        self.assertEqual(len(f.ledger.assets), 29)

    def test_rerun_approval_must_be_new_and_later(self):
        led = ob.SimulatedLedger(fail_at=ORDER[5])
        f = flow(ledger=led)
        a1 = approve(f, "1")
        self.expect(f.run_attempt("1"), "stopped", "partial failure", 7)
        self.refuse(lambda: approve(f, "2", now=NOW1),
                    "predates an earlier attempt")
        a2 = approve(f, "2", now=NOW2)
        self.assertNotEqual(a2.digest(), a1.digest())
        self.expect(f.run_attempt("2"), "complete", "one approval", 23)

    def test_rerun_approval_before_an_unsettled_attempt_refused(self):
        f = flow()
        approve(f, "1")
        self.refuse(lambda: approve(f, "2", now=NOW2),
                    "earlier attempt has not settled")
        self.assertEqual(f.ledger.writes, [])

    def test_check_rerun_order_rejects_self_consistent_inputs(self):
        f = flow()
        a = approve(f, "1")
        self.refuse(lambda: ob.check_rerun_order({"1": a}, a, f.leases),
                    "cannot get a second approval")


if __name__ == "__main__":
    unittest.main()
