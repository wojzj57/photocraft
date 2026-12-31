"""Offline positive/negative cases over TWO real, differently sourced previews.

Synthetic event/history data only; import-time socket block; no network, no
API, no credentials, no repository writes. NO RELEASE.
"""
from __future__ import annotations

import socket
import sys
import unittest
import urllib.request
from pathlib import Path


class Blocked:
    def __init__(self, *a, **k):
        raise AssertionError("network access is not allowed")

    def __call__(self, *a, **k):
        raise AssertionError("network access is not allowed")


# Import-time block in THIS final process, BEFORE any in-repository module
# is imported (no reliance on a parent-process block being inherited).
socket.socket = Blocked
socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
urllib.request.build_opener = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from form_check import (SCHEMA, FormSubmission, OWNER, Preview, Refuse,  # noqa: E402
                        display, seal_preview, h)
from form_gate import (CONFIRM_PHRASE, duplicate_create_cost, verify,  # noqa: E402
                       verify_inputs)
from form_entry import seal_from_originals  # noqa: E402
from make_fixture import main as _fixture_main  # TEST-SIDE adapter only


# TEST-SIDE adapter produces two genuinely different BatchOriginal dirs;
# the formal entry's sealer consumes them (no fixture in production entry).
import os as _os
import subprocess as _sp, sys as _sys, tempfile as _tf
_PY = _sys.executable
_GUARD = str(Path(__file__).resolve().parent / "guard_launcher.py")
# Minimal, credential-free environment for the child: no tokens, proxies,
# PYTHONPATH, sitecustomize or other inherited configuration. The child's
# guard_launcher.py blocks networking in-process BEFORE any in-repo import.
_KEEP = ("TEMP", "TMP", "TMPDIR", "PATH", "SYSTEMROOT", "WINDIR",
         "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
         "NUMBER_OF_PROCESSORS", "OS", "PROCESSOR_ARCHITECTURE")
def _child_env():
    return {k: _os.environ[k] for k in _KEEP if k in _os.environ}
def _sealed(**kw):
    d = Path(_tf.mkdtemp(prefix="pc26-r6-test-"))
    args = [_PY, "-I", "-S", "-B", _GUARD, "--dir", str(d)]
    for k, v in kw.items(): args += ["--" + k.replace("_", "-"), str(v)]
    r = _sp.run(args, capture_output=True, env=_child_env())
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    return seal_from_originals(d)
_a = _sealed()
_b = _sealed(source_sha="c" * 40, variant="other")
P, Q = _a["preview"], _b["preview"]
BUILD = P.build_id
CONF_RUN = "52316919999"
NOW = "20261229T010000Z"
HIST = ({"confirmation_id": "confirm-0", "approved_at": "20261228T120000Z",
         "run_id": "52316919998", "run_attempt": "1",
         "preview_digest": P.preview_digest},)


def event(**kw):
    d = {"repository": "wojzj57/photocraft",
         "repository_id": "1416703228",
         "workflow": "Lite batch confirmation form r6 (no release)",
         "ref": "refs/heads/main",
         "run_id": CONF_RUN, "run_attempt": "1", "actor": OWNER[0],
         "actor_id": OWNER[1], "event_name": "workflow_dispatch",
         "approved_at": NOW}
    d.update(kw)
    return d


def form(**kw):
    d = dict(schema=SCHEMA, preview_digest=P.preview_digest, note=P.note,
             confirm_phrase=CONFIRM_PHRASE, confirmation_id="confirm-1")
    d.update(kw)
    return FormSubmission(**d)


def gate(f, *, ev=None, hist=HIST, trusted=True, preview=None, clock=None):
    return verify(f, preview or P, event=ev or event(), history=hist,
                  trusted_history=trusted, clock=clock)


def refused(fn, contains=""):
    try:
        fn()
    except Refuse as e:
        if contains:
            assert contains in str(e), (contains, str(e))
        return str(e)
    raise AssertionError("expected a fail-closed refusal")


class FormGateTests(unittest.TestCase):
    # ---- two genuinely different real previews ----
    def test_two_real_sources_are_different(self):
        self.assertNotEqual(P.preview_digest, Q.preview_digest)
        self.assertNotEqual(P.evidence_digest, Q.evidence_digest)
        self.assertNotEqual(P.batch_digest, Q.batch_digest)
        self.assertNotEqual(P.create_digest, Q.create_digest)
        self.assertNotEqual(P.source_sha, Q.source_sha)
        self.assertNotEqual(P.batch_digest, Q.batch_digest)
        self.assertEqual(len(P.rows), 29)
        self.assertEqual(P.rows[-1]["name"], "SHA256SUMS.txt")
        self.assertTrue(any("lite" in r["name"] for r in P.rows))
        self.assertEqual(len(P.rows), 29)
        self.assertEqual(P.rows[-1]["name"], "SHA256SUMS.txt")

    def test_real_approval_preview_matches_sealed_preview(self):
        # The formal sealer binds the six reviewed create fields, the
        # verified 29 rows and the sealed note from the SAME originals.
        self.assertEqual(P.create_digest, __import__("form_check").h(P.create))
        self.assertEqual(P.manifest_digest,
                         __import__("form_check").h([r["name"] for r in P.rows]))
        self.assertEqual(P.batch_digest,
                         __import__("form_check").h([dict(r) for r in P.rows]))
        self.assertIn("ordered 29 items", display(P))

    # ---- the one positive: new dispatch != build id ----
    def test_owner_explicitly_confirms_this_batch(self):
        v = gate(form())
        self.assertTrue(v["allowed"])
        self.assertEqual(v["build_id"], BUILD)
        self.assertEqual(v["confirmation_run_id"], CONF_RUN)
        self.assertNotEqual(v["build_id"], v["confirmation_run_id"])
        self.assertEqual(v["approved_at"], NOW)
        self.assertEqual(v["operation"], "create-one-draft")
        self.assertIn("no-global-mutex-or-cross-run-durability", v["requires"])
        self.assertIn("no-platform-approval-record", v["requires"])

    def test_confirmation_run_cannot_be_build_run(self):
        refused(lambda: gate(form(), ev=event(run_id=BUILD)),
                "confirmation run uses the build run id")

    def test_controlled_clock_injection(self):
        self.assertTrue(gate(form(), clock=lambda: NOW)["allowed"])
        refused(lambda: gate(form(), clock=lambda: "20261230T000000Z"),
                "event UTC differs from the trusted clock")

    # ---- trusted history mandatory ----
    def test_no_trusted_history_refused(self):
        refused(lambda: gate(form(), trusted=False), "no trusted caller history")
        refused(lambda: gate(form(), hist=None), "no trusted caller history")
        # r3: a TRUSTED known-empty history is valid for the first confirmation.
        self.assertTrue(gate(form(), hist=())["allowed"])
        self.assertEqual(gate(form(), hist=())["operation"], "create-one-draft")

    def test_unreviewed_history_row_refused(self):
        refused(lambda: gate(form(), hist=({"x": "y"},)), "history row is unreviewed")

    def test_replay_and_old_run_rerun_refused(self):
        refused(lambda: gate(form(confirmation_id="confirm-0")), "already consumed")
        refused(lambda: gate(form(), hist=(
            {"confirmation_id": "confirm-9", "approved_at": "20261228T120000Z",
             "run_id": CONF_RUN, "run_attempt": "1",
             "preview_digest": P.preview_digest},)),
            "this confirmation run already has an approval")

    def test_new_confirmation_for_retry(self):
        # A NEW independent confirmation (new id, later UTC, fresh run).
        f2 = form(confirmation_id="confirm-2")
        ev2 = event(run_id="52316920000", approved_at="20261229T020000Z")
        v = gate(f2, ev=ev2)
        self.assertTrue(v["allowed"])
        self.assertEqual(v["confirmation_run_id"], "52316920000")
        refused(lambda: gate(form(confirmation_id="confirm-3"),
                             ev=event(approved_at="20261227T000000Z")),
                "history contains a future confirmation")

    # ---- fixed preview: change any original ----
    def test_changed_manifest_receipt_source_approver_or_note_refused(self):
        for kw in ({"batch_digest": "0" * 64}, {"receipt_digest": "0" * 64},
                   {"source_digest": "0" * 64}, {"evidence_digest": "0" * 64},
                   {"create_digest": "0" * 64}):
            p2 = Preview(**{**P.__dict__, **kw})
            refused(lambda p=p2: verify(form(), p, event=event(), history=HIST,
                                        trusted_history=True), "preview digest drifted")
        refused(lambda: gate(form(note=P.note + "x")), "short note")
        refused(lambda: gate(form(preview_digest=Q.preview_digest)),
                "does not name THIS preview")
        refused(lambda: gate(form(), ev=event(actor="other")),
                "only the fixed owner may confirm")

    def test_form_cannot_rebuild_trust_root(self):
        self.assertNotIn("create", FormSubmission.__dataclass_fields__)
        self.assertNotIn("rows", FormSubmission.__dataclass_fields__)
        with self.assertRaises(TypeError):
            form(create={})

    # ---- explicit phrase, no ordinary run / single boolean ----
    def test_no_phrase_or_push_event_refused(self):
        refused(lambda: gate(form(confirm_phrase="")), "confirmation phrase")
        refused(lambda: gate(form(), ev=event(event_name="push")),
                "not an explicit dispatch")

    # ---- known draft fill / unknown result ----
    def test_known_draft_only_fills_by_explicit_number_and_missing(self):
        v = gate(form(known_draft_id="90000000001",
                      known_missing=("photocraft-lite-0.24.7.zip",)))
        self.assertEqual(v["operation"], "fill-known-draft")
        self.assertEqual(v["known_missing"], ["photocraft-lite-0.24.7.zip"])
        refused(lambda: gate(form(known_draft_id="90000000001")),
                "explicit missing-item list")
        refused(lambda: gate(form(known_missing=("x.zip",))),
                "missing-item list without a known draft")
        refused(lambda: gate(form(known_draft_id="90000000001",
                                 known_missing=("evil.zip",))),
                "not in the approved 29")

    def test_unknown_result_does_not_auto_resend(self):
        with self.assertRaises(TypeError):
            form(resend=True)
        refused(lambda: gate(form(), hist=(
            {"confirmation_id": "confirm-1", "approved_at": "20261228T120000Z",
             "run_id": "52316919998", "run_attempt": "1",
             "preview_digest": P.preview_digest},)), "already consumed")

    # ---- explicit new approval may create again: no global mutex ----
    def test_second_explicit_approval_can_create_again(self):
        f2 = form(confirmation_id="confirm-3", preview_digest=Q.preview_digest)
        out = duplicate_create_cost(P, f2, HIST)
        self.assertTrue(out["second_create_possible"])
        refused(lambda: duplicate_create_cost(P, form(), HIST),
                "same preview cannot be confirmed twice")
        refused(lambda: duplicate_create_cost(P, form(known_draft_id="9001"), HIST),
                "same preview cannot be confirmed twice")

    def test_same_version_concurrent_forms_have_no_exclusion(self):
        a = gate(form(confirmation_id="confirm-a"))
        b = gate(form(confirmation_id="confirm-b"))
        self.assertTrue(a["allowed"] and b["allowed"])
        self.assertNotEqual(a["form_digest"], b["form_digest"])

    def test_r3_first_error_display_digest_must_equal_sealed(self):
        # r2 error 1: the displayed digest must equal the sealed job output.
        self.assertEqual(P.preview_digest, P.digest())
        refused(lambda: gate(form(preview_digest=Q.preview_digest)),
                "does not name THIS preview")
        refused(lambda: gate(form(preview_digest="0" * 64)),
                "does not name THIS preview")

    def test_r3_second_error_known_empty_history_is_allowed(self):
        # r2 error 2: a first confirmation with a trusted known-empty history
        # must pass; an untrusted/omitted one must not.
        self.assertTrue(gate(form(), hist=())["allowed"])
        refused(lambda: gate(form(), trusted=False, hist=()), "no trusted caller history")

    def test_no_write_fields_or_release_in_verdict(self):
        v = gate(form())
        for bad in ("publish", "draft_id", "token", "upload"):
            self.assertNotIn(bad, v)
        self.assertIn("publish-always-zero", v["requires"])


    # ---- confirmation-check increment: input checks are NOT authorization ----
    def test_verify_inputs_reuses_the_same_rules_and_never_authorizes(self):
        c = verify_inputs(form(), P, event=event())
        self.assertEqual(c["scope"], "readonly-input-check-only")
        self.assertEqual(c["preview_digest"], P.preview_digest)
        self.assertEqual(c["context_digest"], gate(form())["context_digest"])
        for bad in ("allowed", "approved", "verdict", "operation", "binding"):
            self.assertNotIn(bad, c)
        self.assertNotIn("allowed", repr(c).lower().replace("disallowed", ""))

    def test_verify_inputs_refuses_at_the_input_boundary(self):
        refused(lambda: verify_inputs(form(), P, event=event(actor="someone")),
                "only the fixed owner may confirm")
        refused(lambda: verify_inputs(form(), P, event=event(run_attempt="2")),
                "confirmation run is not its first attempt")
        refused(lambda: verify_inputs(form(preview_digest=Q.preview_digest), P,
                                      event=event()), "does not name THIS preview")
        refused(lambda: verify_inputs(form(note="changed"), P, event=event()),
                "short note does not equal the previewed note")

    def test_verify_calls_the_same_input_rules(self):
        # The full gate must refuse exactly where verify_inputs refuses.
        bad = event(run_attempt="2")
        refused(lambda: verify(form(), P, event=bad, history=(),
                               trusted_history=True), "not its first attempt")
        self.assertEqual(verify(form(), P, event=event(), history=(),
                                trusted_history=True)["operation"],
                         "create-one-draft")


if __name__ == "__main__":
    unittest.main(verbosity=2)
