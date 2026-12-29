#!/usr/bin/env python3
"""Independent, read-only source attestation for the r4 confirmation form.

NO network, NO credentials, NO writes to the repository, NO execution of
downloaded content. This module NEVER trusts a form input. It consumes a
`SourceBundle` produced by an INDEPENDENT read-only caller step from the
actual reviewed GET evidence, and cross-checks it against the verifier's own
independently sealed preview (`form_entry.build_preview_for`).

The bundle carries structured, verifiable fields: identity (who/what),
scope (which build/confirmation), integrity (digests), time source, and
history completeness. A missing, truncated, unreadable or unknown bundle
is a hard refusal. No external service, no self-reported trust flag, no
hardcoded platform history, and no expansion of the reviewed API surface.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

SCHEMA = "pc26-evidence-source-v4"
DEC = re.compile(r"^(0|[1-9][0-9]*)$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
UTC = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
REPOSITORY = "wojzj57/photocraft"
REPOSITORY_ID = "1416703228"
OWNER = ("wojzj57", "44139210", "User")
HISTORY_ROW_KEYS = frozenset({"confirmation_id", "approved_at", "run_id",
                              "run_attempt", "preview_digest",
                              "attestation_digest"})


# ONE Refuse type for the whole chain: form_check.Refuse is the reviewed
# exception used by form_gate.verify; aliasing it prevents an uncaught
# evidence_source.Refuse traceback on a controlled refusal.
from form_check import Refuse  # noqa: E402


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def h(obj) -> str:
    return hashlib.sha256(canon(obj)).hexdigest()


def _dec(v, label: str) -> str:
    if type(v) is not str or not DEC.fullmatch(v):
        raise Refuse(label + " is not a decimal")
    return v


def _digest(v, label: str) -> str:
    if type(v) is not str or not HEX64.fullmatch(v):
        raise Refuse(label + " is not a sha256 digest")
    return v


@dataclass(frozen=True)
class SourceBundle:
    """What the INDEPENDENT read-only caller job actually observed.

    identity/scope/integrity/time_source are cross-checked by the verifier;
    `history` is a structured record set, `history_complete` is the caller's
    statement that its required reads were complete. None of these come from
    the confirmation form.
    """
    schema: str
    repository: str
    repository_id: str
    build_id: str
    build_attempt: str
    source_sha: str
    tree_sha: str
    preview_digest: str
    evidence_digest: str
    receipt_digest: str
    confirmation_run_id: str
    confirmation_attempt: str
    actor: dict
    time_source: str
    observed_at: str
    reads_complete: bool
    history_complete: bool
    history: tuple
    attestation_digest: str

    def object(self) -> dict:
        return {"schema": self.schema, "repository": self.repository,
                "repository_id": self.repository_id, "build_id": self.build_id,
                "build_attempt": self.build_attempt, "source_sha": self.source_sha,
                "tree_sha": self.tree_sha, "preview_digest": self.preview_digest,
                "evidence_digest": self.evidence_digest,
                "receipt_digest": self.receipt_digest,
                "confirmation_run_id": self.confirmation_run_id,
                "confirmation_attempt": self.confirmation_attempt,
                "actor": dict(self.actor), "time_source": self.time_source,
                "observed_at": self.observed_at,
                "reads_complete": self.reads_complete,
                "history_complete": self.history_complete,
                "history": [dict(r) for r in self.history]}

    def digest(self) -> str:
        return h(self.object())


def parse_bundle(raw: str) -> SourceBundle:
    """Parse the caller-supplied JSON; any defect is a hard refusal."""
    if type(raw) is not str or not raw:
        raise Refuse("evidence source bundle is missing")
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        raise Refuse("evidence source bundle is unreadable") from None
    if type(obj) is not dict:
        raise Refuse("evidence source bundle has an unreviewed shape")
    keys = set(SourceBundle.__dataclass_fields__)
    if set(obj) != keys:
        raise Refuse("evidence source bundle has missing or invented fields")
    b = SourceBundle(**obj)
    if b.schema != SCHEMA:
        raise Refuse("unreviewed evidence source schema")
    if (b.repository, b.repository_id) != (REPOSITORY, REPOSITORY_ID):
        raise Refuse("evidence source is bound to another repository")
    for v, label in ((b.build_id, "build_id"),
                     (b.confirmation_run_id, "confirmation_run_id")):
        _dec(v, label)
    if b.build_attempt != "1" or not DEC.fullmatch(b.confirmation_attempt):
        raise Refuse("evidence source has an unreviewed attempt")
    if type(b.source_sha) is not str or not HEX40.fullmatch(b.source_sha) \
            or type(b.tree_sha) is not str or not HEX40.fullmatch(b.tree_sha):
        raise Refuse("evidence source has no full source/tree sha")
    for v, label in ((b.preview_digest, "preview_digest"),
                     (b.evidence_digest, "evidence_digest"),
                     (b.receipt_digest, "receipt_digest"),
                     (b.attestation_digest, "attestation_digest")):
        _digest(v, label)
    if type(b.actor) is not dict or set(b.actor) != {"login", "id", "type"} \
            or (b.actor["login"], str(b.actor["id"]), b.actor["type"]) != OWNER:
        raise Refuse("evidence source actor is not the fixed owner")
    if type(b.time_source) is not str or not b.time_source \
            or type(b.observed_at) is not str or not UTC.fullmatch(b.observed_at):
        raise Refuse("evidence source has no reliable time source")
    if b.reads_complete is not True or b.history_complete is not True:
        raise Refuse("evidence source reads or history are incomplete")
    if type(b.history) not in (list, tuple):
        raise Refuse("evidence source history is not a record set")
    b = SourceBundle(**{**b.__dict__, "history": tuple(b.history)})
    for row in b.history:
        if type(row) is not dict or set(row) != HISTORY_ROW_KEYS:
            raise Refuse("history row has an unreviewed shape")
        for k in HISTORY_ROW_KEYS:
            if type(row[k]) is not str or not row[k]:
                raise Refuse("history row has an empty field")
        if not UTC.fullmatch(row["approved_at"]):
            raise Refuse("history row has no reliable UTC")
        _digest(row["preview_digest"], "history.preview_digest")
        _digest(row["attestation_digest"], "history.attestation_digest")
    if b.digest() != b.attestation_digest:
        raise Refuse("evidence source attestation digest differs from its content")
    return b


def cross_check(bundle: SourceBundle, *, preview, event: dict,
                sealed_preview: str, sealed_note: str) -> tuple:
    """Verifier-side independent cross-check. No form input is trusted.

    `preview` is independently sealed by form_entry.build_preview_for in the
    verifier's own process (real owner_batch/Receipt/fr.draft_plan/
    seal_ordered_batch evidence). `event` comes from GitHub context.
    """
    if preview.preview_digest != sealed_preview or preview.note != sealed_note:
        raise Refuse("sealed preview differs from the workflow job output")
    # Identity and scope: the caller's bundle must name THIS build and THIS
    # confirmation, not a stale or invented one.
    if (bundle.build_id, bundle.build_attempt) != (preview.build_id,
                                                   preview.build_attempt):
        raise Refuse("evidence source is for another build")
    if (bundle.confirmation_run_id, bundle.confirmation_attempt) != (
            event["run_id"], event["run_attempt"]):
        raise Refuse("evidence source is for another confirmation run")
    # Integrity: the bundle's digests must equal the independently sealed ones.
    for a, b_, label in ((bundle.preview_digest, preview.preview_digest, "preview"),
                         (bundle.evidence_digest, preview.evidence_digest, "evidence"),
                         (bundle.receipt_digest, preview.receipt_digest, "receipt")):
        if a != b_:
            raise Refuse("evidence source " + label + " digest differs")
    if (bundle.source_sha, bundle.tree_sha) != (preview.source_sha,
                                                preview.tree_sha):
        raise Refuse("evidence source sha differs")
    if bundle.attestation_digest in (bundle.preview_digest, bundle.evidence_digest,
                                    preview.preview_digest, sealed_preview):
        raise Refuse("evidence source attestation was self-computed")
    # Time: the event UTC must not predate the caller's observation.
    if event["approved_at"] < bundle.observed_at:
        raise Refuse("confirmation predates the evidence source observation")
    # Structured history: each row must be bound to THIS build's preview; an
    # unknown/foreign attestation is a refusal, not an empty default.
    for row in bundle.history:
        if row["preview_digest"] != preview.preview_digest:
            raise Refuse("history row is not bound to this build's preview")
    return bundle.history


GATE_HISTORY_KEYS = frozenset({"confirmation_id", "approved_at", "run_id",
                               "run_attempt", "preview_digest"})


def to_gate_history(bundle: SourceBundle, *, preview) -> tuple:
    """Map FULL-SOURCE evidence to the gate's five-field history rows.

    This is the ONLY place the proof fields are dropped, and it runs AFTER
    parse_bundle and cross_check have verified identity, scope, integrity,
    time source and completeness. The gate needs exactly five keys; the
    evidence layer keeps `attestation_digest` (and all other proof) intact.
    No check is relaxed: every row must still be bound to THIS preview.
    """
    if type(bundle) is not SourceBundle:
        raise Refuse("evidence source bundle was not independently parsed")
    rows = []
    for row in bundle.history:
        if set(row) != HISTORY_ROW_KEYS or row["preview_digest"] != preview.preview_digest:
            raise Refuse("history row is not a verified source record")
        rows.append({k: row[k] for k in GATE_HISTORY_KEYS})
    return tuple(rows)
