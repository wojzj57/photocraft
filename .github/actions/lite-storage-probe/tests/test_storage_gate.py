"""Offline positive/negative cases for the storage-only create-intent gate.

Synthetic data only; no socket, no API, no credentials, no repository reads.
The gate's verdict is a necessary condition, never an authorisation to write.
"""
from __future__ import annotations

import hashlib
import json
import socket
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import storage_gate as sg

# HARD pre-import network block: no module or test may reach a socket.
class Blocked:
    def __init__(self, *a, **k):
        raise AssertionError("network access is not allowed")

    def __call__(self, *a, **k):
        raise AssertionError("network access is not allowed")


socket.socket = Blocked
socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))

BATCH, ATTEMPT, RUN, REPO = "51000000001", "1", "48695652290", "1416703228"
NAME = sg.new_attempt_name(BATCH, ATTEMPT)


def blob(state=sg.NOT_SENT, *, batch=BATCH, attempt=ATTEMPT,
         executor="executor-a", schema=sg.SCHEMA) -> bytes:
    return (json.dumps({"schema": schema, "batch": batch, "attempt": attempt,
                        "executor": executor, "state": state},
                       sort_keys=True, separators=(",", ":")) + "\n").encode()


def meta(*, name=NAME, digest="", expired=False, run=RUN, repo=REPO, aid="16485325711"):
    return {"id": aid, "name": name,
            "digest": "sha256:" + (digest or hashlib.sha256(blob()).hexdigest()),
            "expired": expired, "expires_at": "2999-01-01T00:00:00Z" if not expired else "",
            "workflow_run": {"id": int(run), "repository_id": int(repo),
                             "head_repository_id": int(repo)}}


def view(*, rows=None, read="default", digest="", batch=BATCH, attempt=ATTEMPT,
         name=NAME, run=RUN, repo=REPO):
    return sg.RecordView(name=name, batch=batch, attempt=attempt,
                         rows=(meta(),) if rows is None else rows,
                         read=blob() if read == "default" else read,
                         expected_digest=digest, run_id=run, repository_id=repo)


def refused(fn, reason=""):
    try:
        fn()
    except sg.Refuse as e:
        if reason:
            assert reason in str(e), (reason, str(e))
        return str(e)
    raise AssertionError("expected a fail-closed refusal")


class StorageGateTests(unittest.TestCase):
    # ---- positives: exactly one proven NOT-SENT record + new approval ----
    def test_one_proven_not_sent_record_with_new_approval_passes(self):
        d = hashlib.sha256(blob()).hexdigest()
        v = sg.gate(view(digest=d), approval_is_new=True)
        self.assertEqual(v["state"], sg.NOT_SENT)
        self.assertEqual(v["scope"], "storage-necessary-condition-only")
        self.assertIn("exclusive-claim-before-any-create", v["requires"])
        self.assertIn("artifact-conflict-is-post-upload-only", v["requires"])

    def test_replay_is_deterministic_and_consumes_nothing(self):
        d = hashlib.sha256(blob()).hexdigest()
        self.assertEqual(sg.gate(view(digest=d), approval_is_new=True)["view_digest"],
                         sg.gate(view(digest=d), approval_is_new=True)["view_digest"])

    # ---- the core failure: conflict is known only after upload completes ----
    def test_duplicate_name_is_refused_even_with_a_new_approval(self):
        refused(lambda: sg.gate(view(rows=(meta(), meta(aid="16485325712"))),
                                approval_is_new=True), "not unique by name")

    def test_absent_record_is_never_first(self):
        refused(lambda: sg.gate(view(rows=()), approval_is_new=True),
                "not unique by name")

    def test_expired_or_deleted_record_is_never_first(self):
        refused(lambda: sg.gate(view(rows=(meta(expired=True),)),
                                approval_is_new=True), "expired or has no expiry")

    def test_unreadable_record_is_never_first(self):
        refused(lambda: sg.gate(view(read=b"not json"), approval_is_new=True),
                "content is not readable")
        refused(lambda: sg.gate(view(read=None), approval_is_new=True),
                "read-back failed")

    def test_digest_drift_is_refused_before_any_create(self):
        d = hashlib.sha256(blob()).hexdigest()
        refused(lambda: sg.gate(view(rows=(meta(digest="0" * 64),), digest=d),
                                approval_is_new=True), "digest differs")

    def test_changed_attempt_or_batch_is_refused(self):
        refused(lambda: sg.gate(view(attempt="2"), approval_is_new=True),
                "another batch or attempt")
        refused(lambda: sg.gate(view(batch="51000000002"), approval_is_new=True),
                "another batch or attempt")

    def test_another_run_or_repository_is_refused(self):
        refused(lambda: sg.gate(view(rows=(meta(run="48695652291"),)),
                                approval_is_new=True), "another run")
        refused(lambda: sg.gate(view(rows=(meta(repo="1416703229"),)),
                                approval_is_new=True), "another repository")

    def test_old_approval_is_refused_even_with_a_valid_record(self):
        d = hashlib.sha256(blob()).hexdigest()
        refused(lambda: sg.gate(view(digest=d), approval_is_new=False),
                "no new human approval")

    # ---- three create-intent semantics ----
    def test_unknown_result_can_never_become_not_sent(self):
        b = blob(sg.UNKNOWN)
        v = view(rows=(meta(digest=hashlib.sha256(b).hexdigest()),),
                 read=b, digest=hashlib.sha256(b).hexdigest())
        self.assertEqual(sg.read_state(v), sg.UNKNOWN)
        refused(lambda: sg.gate(v, approval_is_new=True), "no create")
        self.assertEqual(sg.gate(v, approval_is_new=True, target_state=sg.UNKNOWN)["state"],
                         sg.UNKNOWN)

    def test_confirmed_draft_only_allows_fill_not_create(self):
        b = blob(sg.CONFIRMED)
        v = view(rows=(meta(digest=hashlib.sha256(b).hexdigest()),),
                 read=b, digest=hashlib.sha256(b).hexdigest())
        self.assertEqual(sg.read_state(v), sg.CONFIRMED)
        refused(lambda: sg.gate(v, approval_is_new=True), "no create")
        self.assertEqual(sg.gate(v, approval_is_new=True, target_state=sg.CONFIRMED)["state"],
                         sg.CONFIRMED)

    def test_unknown_shape_or_state_is_refused(self):
        refused(lambda: sg.gate(view(read=b'{"schema":"x"}'), approval_is_new=True),
                "shape is unreviewed")
        refused(lambda: sg.gate(view(read=blob(state="invented")),
                                approval_is_new=True), "schema or state is unreviewed")
        refused(lambda: sg.gate(view(read=blob(schema="pc26-other-v9")),
                                approval_is_new=True), "schema or state is unreviewed")

    def test_record_bytes_must_match_the_approved_round(self):
        refused(lambda: sg.gate(view(read=blob(batch="51000000002")),
                                approval_is_new=True), "another batch or attempt")
        refused(lambda: sg.gate(view(read=blob(attempt="2")),
                                approval_is_new=True), "another batch or attempt")

    def test_unsafe_identifiers_are_refused(self):
        refused(lambda: sg.new_attempt_name("1;rm", ATTEMPT), "canonical decimal")
        refused(lambda: sg.new_attempt_name(BATCH, "01"), "canonical decimal")
        refused(lambda: sg.gate(view(name="other-name"), approval_is_new=True),
                "reviewed fixed prefix")

    def test_view_digest_binds_rows_and_read_content(self):
        a = view(read=blob())
        b = view(read=blob(executor="executor-b"))
        self.assertNotEqual(a.digest(), b.digest())
        self.assertNotEqual(view(rows=()).digest(), a.digest())


if __name__ == "__main__":
    unittest.main(verbosity=2)
