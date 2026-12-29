#!/usr/bin/env python3
"""REAL entry adapter for the independent confirmation form (r6).

Consumes the SAME reviewed-originals directory as T0/T1, cross-checks the
trusted GitHub context, enforces the confirmation run's FIRST attempt,
re-seals the preview from originals (no fixture fallback), and performs ONE
same-job consumption. NO network, NO REST, NO credentials, NO writes,
NO execution of downloaded content, NO form-supplied trust declaration.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from form_check import SCHEMA, FormSubmission, Refuse  # noqa: E402
from form_gate import (verify, consume_once, context_digest,
                         verify_consumption_scope, verify_inputs)  # noqa: E402
from form_entry import seal_from_originals  # noqa: E402
from source_contract import load_originals  # noqa: E402


def real_clock() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def event_from(a) -> dict:
    """Trusted context from GitHub `github.*`, never from form inputs."""
    return {"repository": a.repository, "repository_id": a.repository_id,
            "workflow": a.workflow, "ref": a.ref,
            "run_id": a.run_id, "run_attempt": a.run_attempt,
            "actor": a.actor, "actor_id": a.actor_id,
            "event_name": a.event_name, "approved_at": a.approved_at}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="offline r6 form verification")
    for k in ("sealed_preview", "sealed_note", "build_id", "evidence_dir",
              "lease_dir", "preview_digest", "note", "phrase",
              "confirmation_id", "repository", "repository_id", "workflow",
              "ref", "run_id", "run_attempt", "actor", "actor_id",
              "event_name", "approved_at", "known_draft_id", "known_missing"):
        ap.add_argument("--" + k.replace("_", "-"), dest=k, required=True)
    a = ap.parse_args(argv)
    if a.approved_at == "clock":
        a.approved_at = real_clock()
    # Preview re-sealed from the SAME originals interface as T0 (no fallback).
    try:
        d = Path(a.evidence_dir)
        # Controlled refusal for a missing/unreadable originals directory.
        from source_contract import load_originals
        load_originals(d)
        o = load_originals(d)
        built = seal_from_originals(d)
        preview = built["preview"]
        if preview.preview_digest != a.sealed_preview or preview.note != a.sealed_note:
            raise Refuse("sealed preview differs from the workflow job output")
        # History availability is NOT a source-loading error: the same
        # read_batch.object() explicitly reports it. The input checks below
        # run regardless; the final authorization still refuses (see below).
        history = tuple(o["history"])
    except (Refuse, ValueError, TypeError, OSError, KeyError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    missing = tuple(x for x in a.known_missing.split(",") if x)
    form = FormSubmission(schema=SCHEMA, preview_digest=a.preview_digest,
                          note=a.note, confirm_phrase=a.phrase,
                          confirmation_id=a.confirmation_id,
                          known_draft_id=a.known_draft_id,
                          known_missing=missing)
    ev = event_from(a)
    # STEP A: history-INDEPENDENT, side-effect-free input checks. Reuses the
    # exact same rule block as form_gate.verify (no second rule set). A bad
    # identity/context/form/preview is refused HERE at its accurate boundary,
    # before any batch detail is reported.
    try:
        check = verify_inputs(form, preview, event=ev)
    except (Refuse, ValueError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    # STEP B: final, history-dependent authorization. An explicitly
    # UNVERIFIED history is NEVER an empty set and NEVER trusted: report the
    # read-only check result plus the exact unauthorized reason, then STILL
    # exit nonzero. No allowed/approved/verdict/lease/consumption occurs.
    if o["history_complete"] is False:
        print(json.dumps({"read_only_check": check,
                          "authorization": "refused",
                          "reason": "history unverified: "
                                    + str(o["history_unavailable"]),
                          "no_write_no_draft_no_approval": True},
                         sort_keys=True))
        print("refused: confirmation entry must refuse: history unverified",
              file=sys.stderr)
        return 1
    try:
        verdict = verify(form, preview, event=ev,
                         history=history, trusted_history=True)
        verify_consumption_scope(event=ev, form=form, history=history,
                                lease_dir=a.lease_dir)
        # ONE consumption in this confirm job, bound to the trusted context.
        binding = consume_once(lease_dir=a.lease_dir, event=ev,
                               form=form, preview=preview, verdict=verdict)
    except (Refuse, ValueError, TypeError, OSError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({**verdict, "context_digest": context_digest(ev),
                      "consumption_binding": binding}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
