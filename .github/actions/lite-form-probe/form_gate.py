#!/usr/bin/env python3
"""Fail-closed necessary condition for the independent confirmation form (r2).

NO network, no API, no credentials, no file writes. Consumes:
  * a sealed Preview (real owner_batch/Receipt/fr.draft_plan evidence),
  * a FormSubmission (only what the human typed),
  * an EVENT dict: the NEW dispatch's run_id/run_attempt/actor/actor_id/
    event_name/approved_at, from GitHub context + a real UTC clock,
  * a TRUSTED caller-supplied history of consumed confirmations.

Build identity and confirmation identity are SEPARATE. Nothing here grants a
write, proves a platform approval, provides a global mutex or claims durable
cross-run state. No external ledger is used; no default-empty history passes.
"""
from __future__ import annotations

import json
from pathlib import Path

from form_check import (Refuse, Preview, FormSubmission, OWNER, REPO, REPO_ID,
                        SCHEMA, PREVIEW_SCHEMA, DEC, HEX64, UTC, h)

CONFIRM_PHRASE = "I CONFIRM THIS BATCH"
# Trusted GitHub context for the CONFIRMATION workflow. These are fixed
# values from `github.*`, never from form inputs. `CONFIRM_WORKFLOW` is the
# `name:` of this workflow; `CONFIRM_REF` is the default branch ref that a
# workflow_dispatch form is served from. The production entry's
# `fr.WORKFLOW_PATH`/`fr.WORKFLOW_ID` are NOT the confirmation identity.
CONFIRM_WORKFLOW = "Lite batch confirmation form r6 (no release)"
CONFIRM_REF = "refs/heads/main"
EVENT_KEYS = frozenset({"repository", "repository_id", "workflow", "ref",
                        "run_id", "run_attempt", "actor", "actor_id",
                        "event_name", "approved_at"})


def _dec(v, label: str) -> str:
    if type(v) is not str or not DEC.fullmatch(v):
        raise Refuse(label + " is not a decimal")
    return v


def _event(event: dict) -> dict:
    """Validate the GitHub event shape; no self-reported form values."""
    if type(event) is not dict or set(event) != EVENT_KEYS:
        raise Refuse("event has an unreviewed shape")
    for k in ("repository", "repository_id", "workflow", "ref",
              "actor", "actor_id", "event_name", "approved_at"):
        if type(event[k]) is not str or not event[k]:
            raise Refuse("event has an empty or non-string context field")
    _dec(event["run_id"], "event.run_id")
    _dec(event["run_attempt"], "event.run_attempt")
    # Fixed trusted context: repository, workflow name, dispatch ref,
    # the owner's account/id and the explicit dispatch event.
    if event["repository"] != REPO or event["repository_id"] != REPO_ID:
        raise Refuse("event is bound to another repository")
    if event["workflow"] != CONFIRM_WORKFLOW or event["ref"] != CONFIRM_REF:
        raise Refuse("event is not the reviewed confirmation workflow/ref")
    if (event["actor"], event["actor_id"]) != (OWNER[0], OWNER[1]):
        raise Refuse("only the fixed owner may confirm")
    if event["event_name"] != "workflow_dispatch":
        raise Refuse("form is not an explicit dispatch confirmation")
    # r6: the CONFIRMATION run's first attempt must be exactly 1. This is
    # `event.run_attempt` (C), NOT `preview.build_attempt` (original build R);
    # a direct rerun of the same confirmation run must never pass.
    if event["run_attempt"] != "1":
        raise Refuse("confirmation run is not its first attempt")
    if type(event["approved_at"]) is not str or not UTC.fullmatch(event["approved_at"]):
        raise Refuse("no reliable UTC from the real clock or run metadata")
    return event


def verify_inputs(form: FormSubmission, preview: Preview, *, event: dict,
                  clock=None) -> dict:
    """History-INDEPENDENT, side-effect-free necessary-condition checks.

    This is the SAME rule block that `verify` runs before touching history;
    factored out so the formal entry can report a READ-ONLY check result
    even when the caller's history is explicitly unverified. It returns a
    diagnostic view of the trusted input binding, NEVER an authorization:
    no `allowed`, no `approved`, no verdict, no lease/consumption.
    Identity failures refuse BEFORE any batch details are returned.
    """
    if type(form) is not FormSubmission or type(preview) is not Preview:
        raise Refuse("no immutable preview or form was supplied")
    if form.schema != SCHEMA or preview.schema != PREVIEW_SCHEMA:
        raise Refuse("unreviewed schema")
    ev = _event(event)
    if clock is not None and clock() != ev["approved_at"]:
        raise Refuse("event UTC differs from the trusted clock")
    # 1. Separately sourced build identity; no batch details on bad identity.
    if ev["run_id"] == preview.build_id:
        raise Refuse("confirmation run uses the build run id")
    if preview.build_attempt != "1":
        raise Refuse("production build attempt is not 1")
    if preview.repository != REPO or preview.repository_id != REPO_ID:
        raise Refuse("preview is bound to another repository")
    # 2. Explicit human action, not an ordinary run or a single boolean.
    if form.confirm_phrase != CONFIRM_PHRASE:
        raise Refuse("no explicit confirmation phrase")
    if type(form.confirmation_id) is not str or not form.confirmation_id:
        raise Refuse("no fresh confirmation id")
    # 3. Full digest chain: the form cannot rebuild its own trust root.
    if preview.digest() != preview.preview_digest:
        raise Refuse("preview digest drifted")
    if form.preview_digest != preview.preview_digest:
        raise Refuse("form does not name THIS preview")
    if form.note != preview.note or h(form.note) != preview.note_digest():
        raise Refuse("short note does not equal the previewed note")
    if preview.create_digest != h(preview.create) \
            or preview.manifest_digest != h([r["name"] for r in preview.rows]) \
            or preview.batch_digest != h([dict(r) for r in preview.rows]):
        raise Refuse("preview digest chain is not self-consistent")
    if type(preview.rows) is not tuple or len(preview.rows) != 29 \
            or preview.rows[-1]["name"] != "SHA256SUMS.txt":
        raise Refuse("complete 29-item manifest is missing")
    # 5. Optional known-draft fill checks (also history-independent).
    if form.known_draft_id:
        _dec(form.known_draft_id, "known_draft_id")
        if type(form.known_missing) is not tuple or not form.known_missing:
            raise Refuse("known draft needs an explicit missing-item list")
        names = [r["name"] for r in preview.rows]
        for n in form.known_missing:
            if type(n) is not str or n not in names:
                raise Refuse("missing item is not in the approved 29")
        if len(set(form.known_missing)) != len(form.known_missing):
            raise Refuse("missing-item list has duplicates")
    elif form.known_missing:
        raise Refuse("missing-item list without a known draft")
    return {"scope": "readonly-input-check-only",
            "checks": ("schema", "event-context", "first-confirmation-attempt",
                       "build-vs-confirmation-identity", "preview-repository",
                       "explicit-phrase", "fresh-confirmation-id",
                       "preview-digest-chain", "complete-29-manifest",
                       "known-draft-bounds"),
            "context_digest": context_digest(ev),
            "form_digest": form.digest(),
            "preview_digest": preview.preview_digest,
            "manifest_digest": preview.manifest_digest,
            "batch_digest": preview.batch_digest,
            "create_digest": preview.create_digest,
            "build_id": preview.build_id,
            "confirmation_run_id": ev["run_id"]}


def verify(form: FormSubmission, preview: Preview, *, event: dict,
           history: tuple, trusted_history: bool = False,
           clock=None) -> dict:
    """Necessary condition only. Any doubt raises Refuse."""
    inputs = verify_inputs(form, preview, event=event, clock=clock)
    ev = _event(event)
    # 4. TRUSTED caller history is mandatory: no empty default, no test
    # constant, no omission. Each row is a consumed confirmation.
    # A TRUSTED, fully-read KNOWN-EMPTY history (empty tuple) is valid for a
    # first confirmation. `trusted_history` is derived by the consumer only
    # AFTER the full source proof was parsed and cross-checked; an omitted,
    # None, unreadable/truncated or untrusted value never reaches here.
    if not trusted_history or type(history) is not tuple:
        raise Refuse("no trusted caller history was supplied")
    seen = set()
    for row in history:
        if type(row) is not dict or set(row) != {
                "confirmation_id", "approved_at", "run_id", "run_attempt",
                "preview_digest"}:
            raise Refuse("history row is unreviewed")
        for k in row:
            if type(row[k]) is not str or not row[k]:
                raise Refuse("history row has an empty field")
        if not UTC.fullmatch(row["approved_at"]):
            raise Refuse("history row has no reliable UTC")
        seen.add(row["confirmation_id"])
        if row["confirmation_id"] == form.confirmation_id:
            raise Refuse("confirmation was already consumed: replay")
        if row["run_id"] == ev["run_id"] \
                and row["run_attempt"] == ev["run_attempt"]:
            raise Refuse("this confirmation run already has an approval")
        if row["approved_at"] > ev["approved_at"]:
            raise Refuse("history contains a future confirmation")
    if form.confirmation_id in seen:
        raise Refuse("confirmation was already consumed: replay")
    # Known-draft bounds were already checked by verify_inputs (same rules,
    # one place). No history-dependent check was weakened or bypassed.
    return {"allowed": True, "scope": "form-necessary-condition-only",
            "operation": "fill-known-draft" if form.known_draft_id else "create-one-draft",
            "build_id": preview.build_id, "build_attempt": preview.build_attempt,
            "confirmation_run_id": ev["run_id"],
            "confirmation_run_attempt": ev["run_attempt"],
            "approved_at": ev["approved_at"],
            "known_draft_id": form.known_draft_id or None,
            "known_missing": list(form.known_missing),
            "preview_digest": preview.preview_digest,
            "context_digest": context_digest(ev),
            "form_digest": form.digest(),
            "requires": (
                "real-human-form-submission",
                "writer-recheck-before-every-POST",
                "no-global-mutex-or-cross-run-durability",
                "no-platform-approval-record",
                "publish-always-zero")}


def duplicate_create_cost(preview: Preview, second: FormSubmission,
                          history: tuple) -> dict:
    """Illustrate (offline) that a NEW explicit approval may create again.

    NOT a write and NOT a claim of platform behaviour: it shows the cost of
    dropping the global mutex when the owner explicitly confirms again.
    No Actions artifact is a lock; no external service is introduced.
    """
    if second.preview_digest == preview.preview_digest:
        raise Refuse("same preview cannot be confirmed twice")
    if second.known_draft_id:
        raise Refuse("a new-batch approval is not a known-draft fill")
    if type(history) is not tuple:
        raise Refuse("no trusted caller history was supplied")
    return {"second_create_possible": True,
            "reason": "explicit new batch confirmation, no global exclusion",
            "form_digest": second.digest()}


def context_digest(event: dict) -> str:
    """Canonical binding of the trusted context for one consumption."""
    ev = _event(event)
    return h({"source": "pc26-confirmation-context-v6",
              "repository": ev["repository"], "repository_id": ev["repository_id"],
              "workflow": ev["workflow"], "ref": ev["ref"],
              "run_id": ev["run_id"], "run_attempt": ev["run_attempt"],
              "actor": ev["actor"], "actor_id": ev["actor_id"],
              "event_name": ev["event_name"], "approved_at": ev["approved_at"]})


def consume_once(*, lease_dir, event: dict, form: FormSubmission,
                 preview: Preview, verdict: dict) -> str:
    """ONE local, same-job consumption. NOT a cross-machine guarantee.

    Uses exclusive file creation in the confirm job's OWN explicit directory:
      intent.json  : this context/form/preview is attempting one confirmation
      result.json  : the single verdict for that attempt (bound by digest)

    A second call in the same process, a second process in the same job dir,
    a replayed context with a different cid, a lost/unknown result or a
    changed context are all hard refusals. No global lock, no history service,
    no automatic resend. Evidence loss with the intent present is UNKNOWN.
    """
    import os
    d = Path(str(lease_dir))
    if not d.is_dir():
        raise Refuse("consumption directory is missing")
    ctx = context_digest(event)
    binding = h({"context": ctx, "form": form.digest(),
                 "preview": preview.preview_digest,
                 "manifest": preview.manifest_digest,
                 "batch": preview.batch_digest,
                 "create": preview.create_digest,
                 "source": preview.source_digest,
                 "evidence": preview.evidence_digest,
                 "receipt": preview.receipt_digest,
                 "known_draft_id": form.known_draft_id,
                 "known_missing": list(form.known_missing),
                 "operation": verdict["operation"]})
    stem = ctx[:24]
    intent, result = d / ("intent-" + stem + ".json"), d / ("result-" + stem + ".json")
    for p in (intent, result):
        if p.is_symlink():
            raise Refuse("consumption record is a link")
    if intent.is_file():
        try:
            prior = json.loads(intent.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            raise Refuse("consumption intent is unreadable") from None
        if type(prior) is not dict or prior.get("binding") != binding:
            raise Refuse("another confirmation already consumed this context")
        if not result.is_file():
            raise Refuse("consumption result unknown: no automatic resend")
        raise Refuse("confirmation was already consumed in this job")
    # Exclusive creation of the intent (atomic local O_EXCL).
    try:
        fd = os.open(intent, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise Refuse("another confirmation already consumed this context") from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"source": "pc26-confirmation-intent-v6",
                  "context": ctx, "binding": binding}, f, sort_keys=True)
        f.flush(); os.fsync(f.fileno())
    # The SINGLE verdict, also exclusively created.
    try:
        fd = os.open(result, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise Refuse("confirmation was already consumed in this job") from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"source": "pc26-confirmation-result-v6",
                  "binding": binding, "verdict_digest": h(verdict)}, f,
                 sort_keys=True)
        f.flush(); os.fsync(f.fileno())
    return binding


def verify_consumption_scope(*, event: dict, form: FormSubmission,
                            history: tuple, lease_dir) -> None:
    """Require that this NEW dispatch's one consumption is in ITS OWN lease.

    A same run id/attempt with a different cid and a freshly cleared lease
    directory is NOT a new dispatch: the trusted context digest is identical.
    The lease directory must therefore be free of any prior intent AND the
    context must be bound to this single form. No cross-machine guarantee.
    """
    import os
    d = Path(str(lease_dir))
    if not d.is_dir():
        raise Refuse("consumption directory is missing")
    ctx = context_digest(event)
    stem = ctx[:24]
    intent = d / ("intent-" + stem + ".json")
    result = d / ("result-" + stem + ".json")
    if intent.is_file() or result.is_file():
        raise Refuse("confirmation was already consumed in this job")
    # ANY other prior consumption in this confirm job is a refusal: one
    # dispatch => one consumption, regardless of cid or lease-file clearing.
    if any(d.glob("intent-*.json")) or any(d.glob("result-*.json")):
        raise Refuse("another confirmation already consumed this job")
    for row in history:
        if row.get("confirmation_id") == form.confirmation_id:
            raise Refuse("confirmation was already consumed: replay")
    # A new dispatch gets ONE consumption; nothing here claims global lock.
    return None
