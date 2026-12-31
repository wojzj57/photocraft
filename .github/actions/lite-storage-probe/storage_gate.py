#!/usr/bin/env python3
"""Fail-closed storage gate for the Lite #26 create-intent decision.

OFFLINE MODEL ONLY. It models the necessary condition that must hold BEFORE
any create request may be sent, using a caller-supplied artifact-listing view
and a caller-supplied record read-back result. It never opens a socket, calls
an API, reads a credential or writes a repository file.

The three create-intent semantics (NOT-SENT / UNKNOWN / CONFIRMED) are
represented as explicit states of one record name. The rule is the point of
the probe: a conflict is only knowable AFTER an upload completes, and an
unreadable / expired / changed / duplicate record is NEVER "first".
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

SCHEMA = "pc26-lite-storage-probe-v1"
NOT_SENT, UNKNOWN, CONFIRMED = "not-sent", "unknown", "confirmed"
STATES = (NOT_SENT, UNKNOWN, CONFIRMED)


class Refuse(Exception):
    pass


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def h(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RecordView:
    """One independent executor's read-only observation of the record name.

    rows: exact rows from a full-paged artifact listing, each a dict with
          id/name/digest/expired/expires_at/workflow_run (real GET shape).
    read: the bytes downloaded by that exact ID, or None when the read failed
          (deleted, expired, 403/404, timeout, malformed JSON, digest drift).
    """
    name: str
    batch: str
    attempt: str
    rows: tuple
    read: bytes | None
    expected_digest: str = ""
    run_id: str = ""
    repository_id: str = ""

    def digest(self) -> str:
        return h({"schema": SCHEMA, "name": self.name, "batch": self.batch,
                  "attempt": self.attempt,
                  "rows": [canonical(r) for r in self.rows],
                  "read": self.read.hex() if self.read is not None else None,
                  "expected_digest": self.expected_digest,
                  "run_id": self.run_id, "repository_id": self.repository_id})


def dec(v, label: str) -> str:
    if type(v) is not str or not v.isascii() or not v.isdecimal() \
            or str(int(v)) != v:
        raise Refuse(f"{label} is not a canonical decimal")
    return v


def _unique_matching_rows(view: RecordView) -> list:
    if not isinstance(view.rows, tuple):
        raise Refuse("artifact listing is not a frozen tuple")
    return [r for r in view.rows if isinstance(r, dict) and r.get("name") == view.name]


def read_state(view: RecordView) -> str:
    """Return the ONE proven state, or refuse. Absence is never NOT-SENT."""
    dec(view.batch, "batch")
    dec(view.attempt, "attempt")
    if type(view.name) is not str or not view.name.startswith("fork-intent-"):
        raise Refuse("record name is not the reviewed fixed prefix")
    rows = _unique_matching_rows(view)
    if len(rows) != 1:
        # 0 rows == expired/deleted/list truncated/attempt changed; >1 == duplicate.
        raise Refuse("record is not unique by name: absence is not first")
    r = rows[0]
    if r.get("expired") is not False or not r.get("expires_at"):
        raise Refuse("record expired or has no expiry")
    if view.run_id and str(r.get("workflow_run", {}).get("id")) != view.run_id:
        raise Refuse("record belongs to another run")
    if view.repository_id and str(r.get("workflow_run", {}).get("repository_id")) != view.repository_id:
        raise Refuse("record belongs to another repository")
    if view.expected_digest and r.get("digest") != "sha256:" + view.expected_digest:
        raise Refuse("record digest differs from the approved claim")
    if view.read is None or type(view.read) not in (bytes, bytearray):
        raise Refuse("record read-back failed: never treat as first")
    # The downloaded BYTES must equal the artifact's outer digest. A model
    # that only checks the response shape could accept swapped content.
    if view.expected_digest and hashlib.sha256(bytes(view.read)).hexdigest() \
            != view.expected_digest:
        raise Refuse("downloaded bytes differ from the approved claim")
    try:
        obj = json.loads(view.read.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise Refuse("record content is not readable") from None
    if not isinstance(obj, dict) or set(obj) != {
            "schema", "batch", "attempt", "executor", "state"}:
        raise Refuse("record shape is unreviewed")
    if obj["schema"] != SCHEMA or obj["state"] not in STATES:
        raise Refuse("record schema or state is unreviewed")
    if obj["batch"] != view.batch or obj["attempt"] != view.attempt:
        raise Refuse("record is from another batch or attempt")
    return obj["state"]


def gate(view: RecordView, *, approval_is_new: bool,
         target_state: str = NOT_SENT) -> dict:
    """Necessary condition before any create request. No verdict grants a write."""
    if target_state not in STATES:
        raise Refuse("unreviewed target state")
    state = read_state(view)
    if not approval_is_new:
        raise Refuse("no new human approval for this attempt")
    if state != target_state:
        raise Refuse(f"record state is {state}, not {target_state}: no create")
    return {"allowed": True, "scope": "storage-necessary-condition-only",
            "state": state, "view_digest": view.digest(),
            "requires": (
                "exclusive-claim-before-any-create",
                "real-approval-and-review-gate",
                "writer-recheck-before-POST",
                "artifact-conflict-is-post-upload-only",
                "cross-run-and-retention-boundaries-unproven")}


def new_attempt_name(batch: str, attempt: str) -> str:
    return f"fork-intent-{dec(batch, 'batch')}-{dec(attempt, 'attempt')}"
