#!/usr/bin/env python3
"""Pure, offline per-round approval judgement (#26 §3).

ONE necessary condition only.  No socket, CLI entry, callback, sender,
credential, network, file access, candidate-code loading or second writer.
Python 3.11+ standard library only.  Default OFF; no enable switch.

Compared with r2 the protocol is SPLIT by real occurrence time, not another
layer of duplicate protocol:

  EarlyChallenge   frozen by draft-preflight while that job is still running.
                   Contains ONLY facts knowable then: R/J/B, E, policy/load
                   digests, the preflight's own job/check IDs, nonce, start
                   and short expiry, prior history and prior ledger head.
                   It NEVER contains review job/check IDs or its own future
                   completion time.  H(early) is sealed into early evidence.
  PendingEvidence  recorded after preflight completed/success; MAY have no
                   review IDs.  Frozen too: never rewritten later.
  Commitments      publisher pre-sealed intent A / S / O and the short note
                   (pc26-v3), bound only to early + pending, never to facts
                   that appear after human approval.
  ReviewProof      immutable APPENDED evidence produced when review actually
                   runs: the real review job/check IDs, the new approval row
                   digest, identity and the approved note digest.
  LiveFacts        caller/publisher independently verified facts for this
                   round; frozen before later observations, never rewritten.
  GithubReturns    GET responses before/after the approval gate.

`verify_approval` raises `Refuse` on any doubt; a returned ApprovalVerdict is
ONE digest-bound necessary condition for a later, separately reviewed state
machine.  Re-verification never grants a second execution: the atomic
one-time lease stays in `requires`.  No verdict authorises a write or claims
a release may be published.

GitHub facts never used as evidence: GET approvals is per RUN with only
state/comment/environments/user documented; no attempt, job, approval time,
unique approval ID or bypass marker.  `current_user_can_approve` describes
only the querier.  `bypass_actors`, `can_admins_bypass` and branch-policy
`type` are not promised to actions:read; independent admin evidence is
required instead.  Cloud behaviour (comment round-trip, field availability,
environment gate re-evaluation, real job/check assignment) is NOT proven here.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

SCHEMA = "pc26-v5"
NOTE_PREFIX = "pc26-v5"
DEC_RE = re.compile(r"^(0|[1-9][0-9]*)$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
UTC_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
TOKEN_RE = re.compile(r"^[0-9A-Za-z._:-]+$")
TARGET_RE = re.compile(r"^(NEW|FILL:(0|[1-9][0-9]*))$")
ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
ZERO = "0" * 64
MAX_TTL_SECONDS = 3600
REQUIRED_RULE_TYPES = ("creation", "update", "deletion")
TAG_REF_PREFIX = "refs/tags/"
PHASES = ("review", "writer")
# The ONLY fields allowed to differ between the first review verdict and the
# writer verdict are phase-specific.  verified_at differs by construction and
# is checked as a TIME RELATION, never by equality.
ALLOWED_STAGE_DIFF = frozenset({
    "phase", "observation_digest", "review_output_digest", "verdict_digest",
    "verified_at"})

REQUIRES = (
    "write-attempt-once-lease",
    "review-verified-output-gate",
    "writer-rebuild-A-from-live-view",
    "immediate-pre-POST-recheck",
)

# ---------------------------------------------------------------------------
# Documented response shapes / reviewed commitment key sets
# ---------------------------------------------------------------------------
_APPROVAL_KEYS = frozenset({"state", "comment", "environments", "user"})
_APPROVAL_ENV_KEYS = frozenset({"id", "name", "node_id", "url", "html_url",
                                "created_at", "updated_at"})
_USER_KEYS = frozenset({"login", "id", "node_id", "avatar_url", "gravatar_id",
                        "url", "html_url", "followers_url", "following_url",
                        "gists_url", "starred_url", "subscriptions_url",
                        "organizations_url", "repos_url", "events_url",
                        "received_events_url", "type", "site_admin",
                        "user_view_type"})
_ENVIRONMENT_KEYS = frozenset({"id", "node_id", "name", "url", "html_url",
                               "created_at", "updated_at", "protection_rules",
                               "deployment_branch_policy"})
_DEPLOY_POLICY_KEYS = frozenset({"protected_branches", "custom_branch_policies"})
_PROTECTION_KEYS = frozenset({"id", "node_id", "type", "reviewers",
                              "prevent_self_review", "wait_timer"})
_REVIEWER_ROW_KEYS = frozenset({"type", "reviewer"})
_BRANCH_POLICY_KEYS = frozenset({"id", "node_id", "name", "type"})
_RULESET_KEYS = frozenset({"id", "name", "node_id", "target", "enforcement",
                           "conditions", "rules", "source", "source_type",
                           "created_at", "updated_at", "current_user_can_bypass"})
_RUN_KEYS = frozenset({"id", "name", "node_id", "head_branch", "head_sha",
                       "path", "display_title", "run_number", "event", "status",
                       "conclusion", "workflow_id", "url", "html_url",
                       "created_at", "updated_at", "actor", "triggering_actor",
                       "run_attempt", "run_started_at", "repository",
                       "head_repository", "referenced_workflows"})
_REPO_KEYS = frozenset({"id", "full_name", "name", "node_id", "url", "html_url"})
_JOB_KEYS = frozenset({"id", "run_id", "run_attempt", "name", "status",
                       "conclusion", "started_at", "completed_at",
                       "check_run_url", "head_sha", "workflow_name", "html_url",
                       "url", "node_id"})
_PENDING_KEYS = frozenset({"environment", "wait_timer",
                           "wait_timer_started_at", "current_user_can_approve",
                           "reviewers"})
_PENDING_ENV_KEYS = frozenset({"id", "name", "node_id", "url", "html_url"})

# Raw-response nullable keys (documented REST nulls), never commitment nulls.
_NULLABLE = frozenset({
    "conclusion", "completed_at", "started_at", "wait_timer_started_at",
    "node_id", "url", "html_url", "created_at", "updated_at",
    "deployment_branch_policy", "prevent_self_review", "reviewers",
    "wait_timer", "type", "bypass_actors",
})

_HIDDEN_KEYS = frozenset({"source", "policy_version", "verified_at",
                          "can_admins_bypass", "bypass_actors",
                          "prevent_self_review", "tag_policy_type",
                          "tag_policy_name", "environment_id",
                          "challenge_digest", "ruleset_digest", "digest"})
_EARLY_EVIDENCE_KEYS = frozenset({
    "source", "run_id", "attempt", "preflight_job_id", "preflight_check_id",
    "first_receipt_digest", "prior_history_digest", "load_manifest_digest",
    "policy_digest", "observed_at"})
_PENDING_EVIDENCE_KEYS = frozenset({
    "source", "challenge_digest", "snapshot_digest", "observed_at",
    "publisher_checked", "review_job_id", "review_check_id"})
_FACTS_EVIDENCE_KEYS = frozenset({
    "source", "policy_digest", "challenge_digest", "hidden_settings_digest",
    "pending_digest", "writer_commit", "inventory_id",
    "first_receipt_digest", "publisher_receipt", "ruleset_digest",
    "stage_digest", "payload_digest", "snapshot_digest",
    "operations_digest", "verified_at"})
_PUBLISHER_EVIDENCE_KEYS = frozenset({
    "source", "policy_digest", "challenge_digest", "pending_digest",
    "prior_history_digest", "hidden_settings_digest", "prev",
    "stage_digest", "payload_digest", "verified_at"})
_PUBLISHER_RECEIPT_KEYS = frozenset({
    "source", "policy_digest", "challenge_digest", "early_evidence",
    "stage_digest", "payload_digest", "snapshot_digest",
    "operations_digest", "observed_at"})
_GITHUB_EVIDENCE_KEYS = frozenset({
    "source", "api_version", "run_id", "attempt", "before_history_digest",
    "observed_at", "pages_complete", "phase"})
_REVIEW_PROOF_KEYS = frozenset({
    "kind", "schema", "source", "challenge_digest", "pending_digest",
    "intent_digest", "note_digest", "approval_digest", "run_id", "attempt",
    "environment_id", "preflight_job_id", "preflight_check_id",
    "review_job_id", "review_check_id", "reviewer", "observed_at",
    "review_result_digest"})
_STAGE_PROOF_KEYS = frozenset({
    "kind", "stage", "phase", "observed_at", "evidence_digest",
    "challenge_digest"})
_OBS_EVIDENCE_KEYS = frozenset({
    "source", "run_id", "attempt", "phase", "stage", "observed_at",
    "job_context_digest", "previous_digest", "challenge_digest",
    "review_result_digest", "review_output_digest"})
_FROZEN_BASELINE_KEYS = frozenset({
    "source", "run_id", "attempt", "b", "policy_digest",
    "challenge_digest", "producer_job_set"})
_REVIEW_OUTPUT_ANCHOR_KEYS = frozenset({
    "source", "run_id", "attempt", "phase", "env_key",
    "review_output_digest", "review_job_id", "review_check_id",
    "observed_at", "publisher_sealed"})

_SNAPSHOT_KEYS = frozenset({"releases", "assets", "draft"})
_OP_KEYS = frozenset({"order", "release-id", "name", "sha256", "size"})
_CREATE_BODY_KEYS = frozenset({"tag_name", "name", "body", "draft",
                               "prerelease", "target_commitish"})
_RELEASE_ROW_KEYS = frozenset({"id", "draft", "tag_name", "name"})
_ASSET_ROW_KEYS = frozenset({"id", "name", "state", "size", "sha256", "uploader"})
_INTENT_KEYS = frozenset({
    "schema", "policy-digest", "writer-commit", "load-manifest-digest",
    "first-receipt-digest", "inventory-id", "snapshot-digest",
    "operations-digest", "challenge-digest", "pending-digest",
    "prior-history-digest", "hidden-settings-digest", "prev", "evidence",
    "repository", "repository-id", "workflow-path", "workflow-id",
    "run-id", "attempt", "b", "environment-id", "preflight-job-id",
    "preflight-check-id", "nonce", "started-at", "expires-at", "actor",
    "triggering-actor", "reviewer", "target", "op", "stage-digest",
    "payload-digest", "early-evidence"})


class Refuse(Exception):
    """A check failed: stop, keep existing state, write nothing."""


# ---------------------------------------------------------------------------
# Canonical objects: exact keys, bool/int/str only, sorted keys, compact,
# no duplicate keys, no float/None/implicit conversion.
# ---------------------------------------------------------------------------
def _canonical_value(value, where: str):
    if type(value) in (bool, int, str):
        return value
    if type(value) in (list, tuple):
        return [_canonical_value(v, where) for v in value]
    if type(value) is dict:
        for k in value:
            if type(k) is not str:
                raise Refuse(f"{where}: canonical key is not a string")
        return {k: _canonical_value(v, where) for k, v in value.items()}
    raise Refuse(f"{where}: disallowed canonical type {type(value).__name__}")


def canonical_bytes(value) -> bytes:
    try:
        return json.dumps(_canonical_value(value, "canonical"),
                          sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError) as exc:
        raise Refuse("canonical object is not encodable") from exc


def canonical_hash(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def parse_canonical(raw):
    if type(raw) not in (bytes, str):
        raise Refuse("canonical blob must be bytes or str")

    def pairs(p):
        out = {}
        for k, v in p:
            if k in out:
                raise Refuse("duplicate canonical key")
            out[k] = v
        return out

    def bad_float(s):
        raise Refuse("canonical float is not allowed")

    def bad_constant(s):
        raise Refuse("canonical NaN/Infinity is not allowed")

    try:
        text = raw.decode("utf-8") if type(raw) is bytes else raw
        obj = json.loads(text, object_pairs_hook=pairs, parse_float=bad_float,
                         parse_constant=bad_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Refuse("malformed canonical JSON") from exc
    return _canonical_value(obj, "canonical")


# ---------------------------------------------------------------------------
# Strict primitives
# ---------------------------------------------------------------------------
def _str(v, name: str) -> str:
    if type(v) is not str or not v:
        raise Refuse(f"{name}: expected a non-empty string")
    return v


def _dec(v, name: str) -> str:
    if type(v) is not str or not DEC_RE.fullmatch(v):
        raise Refuse(f"{name}: expected a canonical decimal ID string")
    return v


def _hex(v, name: str, digits: int) -> str:
    rx = HEX64_RE if digits == 64 else HEX40_RE
    if type(v) is not str or not rx.fullmatch(v):
        raise Refuse(f"{name}: expected {digits} lowercase hex digits")
    return v


def _digest(v, name: str) -> str:
    v = _hex(v, name, 64)
    if v == ZERO:
        raise Refuse(f"{name}: an all-zero digest is not evidence")
    return v


def _utc(v, name: str) -> datetime:
    if type(v) is not str or not UTC_RE.fullmatch(v):
        raise Refuse(f"{name}: expected fixed-format UTC YYYYMMDDTHHMMSSZ")
    try:
        d = datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise Refuse(f"{name}: invalid UTC instant") from exc
    if d.strftime("%Y%m%dT%H%M%SZ") != v:
        raise Refuse(f"{name}: UTC instant is not canonical")
    return d


def _int_id(v, name: str) -> int:
    if type(v) is not int or v <= 0:
        raise Refuse(f"{name}: expected a positive integer GitHub ID")
    return v


def _exact(obj, keys, name: str) -> dict:
    if type(obj) is not dict or set(obj) != set(keys):
        raise Refuse(f"{name}: exact canonical key set required")
    canonical_bytes(obj)
    return obj


def _project(obj, required, name: str, *, allow_none=(), optional=()) -> dict:
    """Reviewed extraction layer for a GitHub REST response.

    Only reviewed security-relevant keys are extracted; display keys and
    documented nulls in unselected keys are ignored and never used as
    evidence.  `None` is allowed ONLY for `allow_none` keys (raw REST
    nulls); a commitment object never permits null.
    """
    if type(obj) is not dict:
        raise Refuse(f"{name}: expected a response object")
    missing = set(required) - set(obj)
    if missing:
        raise Refuse(f"{name}: missing required field {sorted(missing)[0]!r}")
    out = {}
    for k in required:
        v = obj[k]
        if v is None and k in allow_none:
            out[k] = None
        elif v is None:
            raise Refuse(f"{name}.{k}: null is not evidence")
        else:
            out[k] = v
    for k in optional:
        if k in obj:
            v = obj[k]
            if v is None and k not in allow_none:
                raise Refuse(f"{name}.{k}: null is not evidence")
            out[k] = v
    return out


def _identity(obj, expected, name: str) -> dict:
    """Documented user object; reject bot/user type masquerade."""
    _project(obj, ("login", "id", "type"), name)
    _int_id(obj["id"], name + ".id")
    _str(obj["login"], name + ".login")
    if obj["type"] not in ("User", "Bot", "Organization"):
        raise Refuse(f"{name}: unknown user type")
    if obj["type"] == "User" and obj["login"].endswith("[bot]"):
        raise Refuse(f"{name}: bot login masquerades as a User")
    if expected is not None and (str(obj["id"]) != expected["id"]
                                 or obj["login"] != expected["login"]
                                 or obj["type"] != expected["type"]):
        raise Refuse(f"{name}: official identity differs from the policy")
    return obj


def _policy_ident(obj, name: str) -> dict:
    _exact(obj, ("login", "id", "type"), name)
    _str(obj["login"], name + ".login")
    _dec(obj["id"], name + ".id")
    if obj["id"] == "0" or obj["type"] != "User":
        raise Refuse(f"{name}: policy identity must be a User")
    if obj["login"].endswith("[bot]"):
        raise Refuse(f"{name}: bot login masquerades as a User")
    return obj


# ---------------------------------------------------------------------------
# The trust slots (early facts are never mixed with post-approval facts)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Policy:
    """Reviewed static policy P; NOT an event input, NOT an enable switch."""
    kind: str
    schema: str
    policy_version: str
    repository: str
    repository_id: str
    workflow_path: str
    workflow_id: str
    event: str
    tag: str
    writer_commit: str
    load_manifest: tuple
    actor: dict
    triggering_actor: dict
    reviewer: dict
    draft_author: dict
    release_title: str
    create_body_digest: str
    upstream_prerelease: bool
    environment_name: str
    environment_id: str
    reviewer_rule_id: str
    tag_policy_id: str
    tag_pattern: str
    ruleset_id: str
    ruleset_target: str
    ruleset_digest: str
    shared_pin: str
    enabled_since: str
    excluded_history: tuple
    production_attempt: str
    forbid_self_review: bool
    require_no_admin_bypass: bool
    max_ttl_seconds: int
    max_note_chars: int
    preflight_job_name: str
    review_job_name: str


@dataclass(frozen=True)
class EarlyChallenge:
    """Frozen by draft-preflight WHILE it runs.  No future IDs, no own result."""
    kind: str
    schema: str
    run_id: str
    attempt: str
    b: str
    environment_id: str
    environment_name: str
    preflight_job_id: str
    preflight_check_id: str
    nonce: str
    started_at: str
    expires_at: str
    prior_history: tuple
    prior_history_digest: str
    first_receipt_digest: str
    preceding_ledger_head: str
    independent_evidence: str
    evidence_package: dict
    stage_digest: str


@dataclass(frozen=True)
class PendingEvidence:
    """Waiting-time snapshot AFTER preflight success; may lack review IDs."""
    kind: str
    snapshot: tuple
    snapshot_digest: str
    observed_at: str
    evidence_digest: str
    evidence_package: dict
    page_complete: bool
    publisher_checked: bool
    review_job_id: str
    review_check_id: str


@dataclass(frozen=True)
class Commitments:
    """Publisher's pre-sealed A / S / O and the pc26-v3 short note."""
    kind: str
    schema: str
    target: str
    op: str
    policy_digest: str
    first_receipt_digest: str
    snapshot: dict
    snapshot_digest: str
    operations: tuple
    operations_digest: str
    prev: str
    evidence: str
    evidence_package: dict
    intent: dict
    intent_digest: str
    note: str
    challenge_digest: str
    pending_digest: str
    prior_history_digest: str
    hidden_settings_digest: str
    writer_commit: str
    load_manifest_digest: str
    inventory_id: str
    create_body: dict
    payload_digest: str
    stage_digest: str
    early_evidence: str


@dataclass(frozen=True)
class ReviewProof:
    """Immutable APPENDED evidence from the running/approved review."""
    kind: str
    schema: str
    source: str
    challenge_digest: str
    pending_digest: str
    intent_digest: str
    note_digest: str
    approval_digest: str
    run_id: str
    attempt: str
    environment_id: str
    preflight_job_id: str
    preflight_check_id: str
    review_job_id: str
    review_check_id: str
    reviewer: dict
    observed_at: str
    review_result_digest: str


@dataclass(frozen=True)
class LiveFacts:
    """Caller/publisher independently verified facts, not GitHub guesses."""
    kind: str
    policy_digest: str
    policy_version: str
    challenge_digest: str
    pending_digest: str
    prior_history_digest: str
    hidden_settings_digest: str
    evidence_digest: str
    evidence_package: dict
    hidden_settings: dict
    writer_commit: str
    load_manifest_digest: str
    inventory_id: str
    first_receipt_digest: str
    preceding_ledger_head: str
    confirmed_release_id: str
    head_sha: str
    carriers_expire_at: str
    preflight_check_id: str
    frozen_baseline_digest: str     # B=1 independently reviewed job set
    ruleset_digest: str
    snapshot_digest: str
    operations_digest: str
    payload_digest: str
    stage_digest: str
    publisher_receipt: dict
    early_evidence: str
    verified_at: str


@dataclass(frozen=True)
class StageObservation:
    """Independent later observation of live job rows; never an early fact.

    Has its own observed_at, phase/stage, R/J, source, role/check ids, the
    current trusted_context_digest, and a binding to the previous stage's
    digest.  Appended per phase; never written back into LiveFacts.
    """
    kind: str
    schema: str
    source: str
    run_id: str
    attempt: str
    phase: str
    stage: str
    observed_at: str
    job_context_digest: str
    previous_digest: str
    challenge_digest: str
    review_result_digest: str
    control_jobs: tuple              # exact reviewed control-job roles
    producer_job_set: tuple          # separately reviewed B=1 baseline names
    pending_observed_at: str
    review_output: dict             # writer-only: immutable first review verdict
    review_output_anchor: object    # empty at the review phase; writer gets
                                    # the trusted caller's sealed anchor dict
    evidence_package: dict
    observation_digest: str


@dataclass(frozen=True)
class GithubReturns:
    """GitHub GET responses before/after the approval gate."""
    kind: str
    before: tuple
    after: tuple
    environment: dict
    branch_policies: tuple
    branch_policies_complete: bool
    ruleset: dict
    run: dict
    jobs: tuple
    observed_at: str
    evidence_digest: str
    evidence_package: dict
    phase: str
    observation: dict               # StageObservation for THIS phase
    review_proof: dict              # immutable late appendix, external input


@dataclass(frozen=True)
class ApprovalVerdict:
    """ONE digest-bound necessary condition for the later state machine."""
    kind: str
    scope: str
    schema: str
    run_id: str
    attempt: str
    b: str
    environment_id: str
    preflight_job_id: str
    preflight_check_id: str
    review_job_id: str
    review_check_id: str
    nonce: str
    started_at: str
    expires_at: str
    verified_at: str
    target: str
    op: str
    policy_digest: str
    first_receipt_digest: str
    snapshot_digest: str
    operations_digest: str
    intent_digest: str
    prior_history_digest: str
    approval_digest: str
    early_evidence: str
    review_proof_digest: str
    note: str
    note_bytes: int
    requires: tuple
    phase: str
    stage_digest: str
    observation_digest: str
    review_output_digest: str
    verdict_digest: str


# ---------------------------------------------------------------------------
# Canonical P / early challenge / intent A / short note / stage proofs
# ---------------------------------------------------------------------------
def policy_object(p: Policy) -> dict:
    return {
        "kind": p.kind, "schema": p.schema, "policy_version": p.policy_version,
        "repository": p.repository, "repository_id": p.repository_id,
        "workflow_path": p.workflow_path, "workflow_id": p.workflow_id,
        "event": p.event, "tag": p.tag, "writer_commit": p.writer_commit,
        "load_manifest": [dict(x) for x in p.load_manifest],
        "actor": dict(p.actor), "triggering_actor": dict(p.triggering_actor),
        "reviewer": dict(p.reviewer), "draft_author": dict(p.draft_author),
        "release_title": p.release_title,
        "create_body_digest": p.create_body_digest,
        "upstream_prerelease": p.upstream_prerelease,
        "environment_name": p.environment_name,
        "environment_id": p.environment_id,
        "reviewer_rule_id": p.reviewer_rule_id, "tag_policy_id": p.tag_policy_id,
        "tag_pattern": p.tag_pattern, "ruleset_id": p.ruleset_id,
        "ruleset_target": p.ruleset_target, "ruleset_digest": p.ruleset_digest,
        "shared_pin": p.shared_pin, "enabled_since": p.enabled_since,
        "excluded_history": list(p.excluded_history),
        "production_attempt": p.production_attempt,
        "forbid_self_review": p.forbid_self_review,
        "require_no_admin_bypass": p.require_no_admin_bypass,
        "max_ttl_seconds": p.max_ttl_seconds, "max_note_chars": p.max_note_chars,
        "preflight_job_name": p.preflight_job_name,
        "review_job_name": p.review_job_name,
    }


def early_object(c: EarlyChallenge) -> dict:
    """The frozen early commitment; no review IDs and no own completion."""
    return {
        "kind": c.kind, "schema": c.schema, "run_id": c.run_id,
        "attempt": c.attempt, "b": c.b, "environment_id": c.environment_id,
        "environment_name": c.environment_name,
        "preflight_job_id": c.preflight_job_id,
        "preflight_check_id": c.preflight_check_id,
        "nonce": c.nonce, "started_at": c.started_at, "expires_at": c.expires_at,
        "prior_history": list(c.prior_history),
        "prior_history_digest": c.prior_history_digest,
        "first_receipt_digest": c.first_receipt_digest,
        "preceding_ledger_head": c.preceding_ledger_head,
        "independent_evidence": c.independent_evidence,
    }


def challenge_digest(c: EarlyChallenge) -> str:
    return canonical_hash({**early_object(c),
                           "prior_history": list(c.prior_history)})


def build_intent(p: Policy, f: LiveFacts, c: EarlyChallenge,
                 m: Commitments) -> dict:
    def ident(d):
        return {"login": d["login"], "id": d["id"], "type": d["type"]}
    return {
        "schema": SCHEMA, "policy-digest": m.policy_digest,
        "writer-commit": p.writer_commit,
        "load-manifest-digest": f.load_manifest_digest,
        "first-receipt-digest": m.first_receipt_digest,
        "inventory-id": f.inventory_id,
        "snapshot-digest": m.snapshot_digest,
        "operations-digest": m.operations_digest,
        "challenge-digest": m.challenge_digest,
        "pending-digest": m.pending_digest,
        "prior-history-digest": m.prior_history_digest,
        "hidden-settings-digest": m.hidden_settings_digest,
        "prev": m.prev, "evidence": m.evidence,
        "repository": p.repository, "repository-id": p.repository_id,
        "workflow-path": p.workflow_path, "workflow-id": p.workflow_id,
        "run-id": c.run_id, "attempt": c.attempt, "b": c.b,
        "environment-id": p.environment_id,
        "preflight-job-id": c.preflight_job_id,
        "preflight-check-id": c.preflight_check_id,
        "nonce": c.nonce, "started-at": c.started_at,
        "expires-at": c.expires_at,
        "actor": ident(p.actor), "triggering-actor": ident(p.triggering_actor),
        "reviewer": ident(p.reviewer),
        "target": m.target, "op": m.op,
        "stage-digest": m.stage_digest, "payload-digest": m.payload_digest,
        "early-evidence": m.early_evidence,
    }


def build_note(p: Policy, f: LiveFacts, c: EarlyChallenge,
               m: Commitments) -> str:
    """pc26-v3 short note: 17 single-space ASCII tokens.

    Uses only preflight-available facts: R/J, E, the preflight check ID,
    nonce, expiry, inventory ID, target, op, H(P), H(C), H(S), H(O), prev,
    evidence and H(A).  NO review job/check ID (not knowable at preflight).
    """
    tokens = [
        NOTE_PREFIX, c.run_id, c.attempt, p.environment_id,
        c.preflight_check_id, c.nonce, c.expires_at, f.inventory_id,
        m.target, m.op, m.policy_digest, m.first_receipt_digest,
        m.snapshot_digest, m.operations_digest, m.prev, m.evidence,
        m.intent_digest,
    ]
    for t in tokens:
        if type(t) is not str or not TOKEN_RE.fullmatch(t):
            raise Refuse("short note has a token with an unsafe format")
    note = " ".join(tokens)
    if b"\n" in note.encode("utf-8") or len(note.encode("utf-8")) > p.max_note_chars:
        raise Refuse("short note is not a bounded single-line commitment")
    return note


def stage_proof(phase: str, observed_at: str, evidence_digest: str,
                challenge_digest_value: str, *, stage: str) -> dict:
    return {"kind": "pc26-stage-proof-v5", "stage": stage, "phase": phase,
            "observed_at": observed_at, "evidence_digest": evidence_digest,
            "challenge_digest": challenge_digest_value}


def build_stage_digest(c: EarlyChallenge, pending: PendingEvidence) -> str:
    """H(preflight stage proof, pending stage proof), in observed order.

    Only these two EARLY stages enter the frozen stage digest; the review
    stage is an immutable APPENDIX (ReviewProof), never a rewrite.
    """
    hc = challenge_digest(c)
    a = stage_proof("preflight", c.evidence_package["observed_at"],
                    c.independent_evidence, hc, stage="challenge-built")
    b = stage_proof("pending", pending.observed_at, pending.evidence_digest,
                    hc, stage="pending-recorded")
    return canonical_hash([a, b])


def publisher_receipt(policy: Policy, c: EarlyChallenge,
                      pending: PendingEvidence, m: Commitments,
                      facts: LiveFacts) -> dict:
    """Reconstructible publisher receipt; contains no self-digest."""
    return _exact({
        "source": "publisher-challenge-receipt-v5",
        "policy_digest": canonical_hash(policy_object(policy)),
        "challenge_digest": challenge_digest(c),
        "early_evidence": c.independent_evidence,
        "stage_digest": build_stage_digest(c, pending),
        "payload_digest": m.payload_digest,
        "snapshot_digest": m.snapshot_digest,
        "operations_digest": m.operations_digest,
        "observed_at": facts.verified_at,
    }, _PUBLISHER_RECEIPT_KEYS, "publisher_receipt")


def payload_digest_of(m: Commitments, p: Policy, f: LiveFacts,
                      c: EarlyChallenge) -> str:
    if m.target == "NEW":
        body = _exact(m.create_body, _CREATE_BODY_KEYS, "create_body")
        if body["tag_name"] != p.tag or body["name"] != p.release_title \
                or body["draft"] is not True \
                or body["prerelease"] is not p.upstream_prerelease \
                or body["target_commitish"] != f.head_sha \
                or type(body["body"]) is not str:
            raise Refuse("create body differs from the reviewed release payload")
        return canonical_hash(body)
    rows = [_exact(row, _ASSET_ROW_KEYS, f"assets[{i}]")
            for i, row in enumerate(m.snapshot["assets"])]
    return canonical_hash(rows)


# ---------------------------------------------------------------------------
# Approval records: strict documented shape, canonical multiset
# ---------------------------------------------------------------------------
def canon_record(rec, name: str) -> dict:
    """One GET approvals row; reject invented fields and type confusion."""
    if type(rec) is not dict or set(rec) != _APPROVAL_KEYS:
        raise Refuse(f"{name}: approvals row has wrong or invented keys")
    if type(rec["state"]) is not str or rec["state"] not in ("approved", "rejected"):
        raise Refuse(f"{name}: unknown or undocumented approval state")
    if type(rec["comment"]) is not str:
        raise Refuse(f"{name}: comment is not a string")
    if type(rec["environments"]) is not list or not rec["environments"]:
        raise Refuse(f"{name}: no environment in the approvals row")
    envs = []
    for i, e in enumerate(rec["environments"]):
        # A6: project the documented approvals-environment shape and drop
        # nullable DISPLAY keys before canonical hashing.  Identity and veto
        # fields (id/name/state/comment/user) are never dropped.
        p = _project(e, ("id", "name"), f"{name}.environments[{i}]",
                     allow_none=_NULLABLE,
                     optional=tuple(_APPROVAL_ENV_KEYS - {"id", "name"}))
        _int_id(p["id"], f"{name}.environments[{i}].id")
        _str(p["name"], f"{name}.environments[{i}].name")
        body = {k: v for k, v in p.items() if v is not None}
        envs.append(body)
    _identity(rec["user"], None, name + ".user")
    return {"state": rec["state"], "comment": rec["comment"],
            "environments": envs,
            "user": {k: v for k, v in rec["user"].items()
                     if k in ("login", "id", "type")}}


def approval_records(records, name: str) -> list:
    if type(records) not in (tuple, list):
        raise Refuse(f"{name}: approvals history must be a list")
    out = [canon_record(r, f"{name}[{i}]") for i, r in enumerate(records)]
    for r in out:
        canonical_bytes(r)
    return out


# ---------------------------------------------------------------------------
# Slot checks
# ---------------------------------------------------------------------------
def _check_policy(p: Policy) -> str:
    if p.kind != "pc26-reviewed-policy-v1" or p.schema != SCHEMA:
        raise Refuse("unreviewed policy object")
    _str(p.policy_version, "policy_version")
    _str(p.repository, "repository")
    _dec(p.repository_id, "repository_id")
    _str(p.workflow_path, "workflow_path")
    _dec(p.workflow_id, "workflow_id")
    if p.event != "workflow_dispatch":
        raise Refuse("only a tagged workflow_dispatch is in scope")
    _str(p.tag, "tag")
    _hex(p.writer_commit, "writer_commit", 40)
    _hex(p.shared_pin, "shared_pin", 40)
    if type(p.load_manifest) is not tuple or not p.load_manifest:
        raise Refuse("no reviewed load manifest for W")
    for i, row in enumerate(p.load_manifest):
        _exact(row, ("path", "sha256"), f"load_manifest[{i}]")
        _str(row["path"], f"load_manifest[{i}].path")
        _digest(row["sha256"], f"load_manifest[{i}].sha256")
    for name, obj in (("actor", p.actor), ("triggering_actor", p.triggering_actor),
                      ("reviewer", p.reviewer)):
        _policy_ident(obj, name)
    if p.reviewer["id"] in (p.actor["id"], p.triggering_actor["id"]) \
            or p.reviewer["login"] in (p.actor["login"], p.triggering_actor["login"]):
        raise Refuse("self-review / operator conflict: reviewed policy is inconsistent")
    if type(p.draft_author) is not dict \
            or set(p.draft_author) != {"login", "id", "type"} \
            or p.draft_author["type"] != "Bot":
        raise Refuse("draft author must be the reviewed Bot identity")
    if type(p.upstream_prerelease) is not bool:
        raise Refuse("upstream prerelease must be an independently read boolean")
    _str(p.release_title, "release_title")
    _str(p.environment_name, "environment_name")
    _dec(p.environment_id, "environment_id")
    for name in ("reviewer_rule_id", "tag_policy_id", "ruleset_id"):
        _dec(getattr(p, name), name)
    if p.ruleset_target != "tag":
        raise Refuse("reviewed ruleset target must be tag")
    _str(p.tag_pattern, "tag_pattern")
    _utc(p.enabled_since, "enabled_since")
    if type(p.excluded_history) is not tuple:
        raise Refuse("excluded_history must be a tuple")
    if p.production_attempt != "1":
        raise Refuse("production attempt B must be 1")
    if p.forbid_self_review is not True or p.require_no_admin_bypass is not True:
        raise Refuse("policy must forbid self-review and admin bypass")
    if type(p.max_ttl_seconds) is not int or not 0 < p.max_ttl_seconds <= MAX_TTL_SECONDS:
        raise Refuse("reviewed TTL is not a short positive bound")
    if type(p.max_note_chars) is not int or not 0 < p.max_note_chars <= 4096:
        raise Refuse("no reviewed short-note length bound")
    _str(p.preflight_job_name, "preflight_job_name")
    _str(p.review_job_name, "review_job_name")
    _digest(p.ruleset_digest, "policy.ruleset_digest")
    _digest(p.create_body_digest, "policy.create_body_digest")
    return canonical_hash(policy_object(p))


def _check_early(c: EarlyChallenge, p: Policy, hpolicy: str):
    if c.kind != "pc26-early-challenge-v5" or c.schema != SCHEMA:
        raise Refuse("unreviewed early challenge object")
    _dec(c.run_id, "run_id")
    _dec(c.attempt, "attempt")
    if c.b != "1" or c.b != p.production_attempt:
        raise Refuse("challenge is not bound to B=1")
    if not 1 <= int(c.attempt) <= 20:
        raise Refuse("attempt J is out of the bounded range")
    _dec(c.environment_id, "environment_id")
    if c.environment_id != p.environment_id or c.environment_name != p.environment_name:
        raise Refuse("challenge environment differs from the reviewed E")
    for name in ("preflight_job_id", "preflight_check_id"):
        _dec(getattr(c, name), name)
    _hex(c.nonce, "nonce", 64)
    if c.nonce == ZERO or len(set(c.nonce)) < 8:
        raise Refuse("nonce is not a fresh 256-bit random value")
    start, expiry = _utc(c.started_at, "started_at"), _utc(c.expires_at, "expires_at")
    ttl = (expiry - start).total_seconds()
    if ttl <= 0 or ttl > p.max_ttl_seconds:
        raise Refuse("challenge window is empty or longer than the reviewed TTL")
    _digest(c.prior_history_digest, "prior_history_digest")
    _digest(c.first_receipt_digest, "first_receipt_digest")
    _digest(c.independent_evidence, "independent_evidence")
    if c.preceding_ledger_head != ZERO:
        _digest(c.preceding_ledger_head, "preceding_ledger_head")
    prior = approval_records(c.prior_history, "challenge.prior_history")
    if canonical_hash(prior) != c.prior_history_digest:
        raise Refuse("preflight history does not match its digest")
    hc = canonical_hash({**early_object(c), "prior_history": prior})
    ev = _exact(c.evidence_package, _EARLY_EVIDENCE_KEYS,
                "challenge.evidence_package")
    if ev["source"] != "preflight-independent-v5" or ev["run_id"] != c.run_id \
            or ev["attempt"] != c.attempt \
            or ev["preflight_job_id"] != c.preflight_job_id \
            or ev["preflight_check_id"] != c.preflight_check_id \
            or ev["first_receipt_digest"] != c.first_receipt_digest \
            or ev["prior_history_digest"] != c.prior_history_digest \
            or ev["policy_digest"] != hpolicy \
            or ev["load_manifest_digest"] != canonical_hash(
                [dict(x) for x in p.load_manifest]):
        raise Refuse("preflight evidence is bound to another round, policy or job")
    if not start <= _utc(ev["observed_at"], "preflight evidence.observed_at") < expiry:
        raise Refuse("preflight evidence is stale")
    if c.independent_evidence != canonical_hash(ev):
        raise Refuse("preflight evidence digest does not match its package")
    # The early commitment must not contain any post-approval field.
    forbidden = {"review_job_id", "review_check_id", "completed_at",
                 "approval", "attempt_number", "job_id"}
    if forbidden & set(early_object(c)) or forbidden & set(ev):
        raise Refuse("early evidence foresees future review facts")
    return hc, prior, start, expiry


def _hidden_settings_digest(f: LiveFacts, p: Policy, hc: str,
                            start, expiry) -> str:
    h = _exact(f.hidden_settings, _HIDDEN_KEYS, "hidden_settings")
    if h["source"] != "publisher-admin-independent-v5" \
            or h["policy_version"] != p.policy_version \
            or h["environment_id"] != p.environment_id:
        raise Refuse("hidden-settings evidence is from another source or round")
    if h["can_admins_bypass"] is not False or h["bypass_actors"] != [] \
            or h["prevent_self_review"] is not True:
        raise Refuse("admin bypass or self-review is allowed by hidden settings")
    if h["tag_policy_type"] != "tag" or h["tag_policy_name"] != p.tag_pattern:
        raise Refuse("tag-only environment rule is not independently proven")
    if h["challenge_digest"] != hc:
        raise Refuse("hidden-settings evidence is bound to another challenge")
    _digest(h["ruleset_digest"], "hidden_settings.ruleset_digest")
    if not start <= _utc(h["verified_at"], "hidden_settings.verified_at") < expiry:
        raise Refuse("hidden-settings evidence is stale")
    _digest(h["digest"], "hidden_settings.digest")
    body = {k: v for k, v in h.items() if k != "digest"}
    if h["digest"] != canonical_hash(body):
        raise Refuse("hidden-settings digest does not match its evidence")
    return h["digest"]


def _check_facts(f: LiveFacts, p: Policy, hpolicy: str, hc: str,
                 prior: list, start, expiry, hhidden: str):
    """Original publisher facts: frozen at T_SIGN, no later job data."""
    if f.kind != "pc26-live-facts-v5":
        raise Refuse("unreviewed live-facts object")
    if f.policy_digest != hpolicy or f.policy_version != p.policy_version:
        raise Refuse("live facts are not bound to the reviewed policy")
    for name in ("challenge_digest", "pending_digest", "prior_history_digest",
                 "hidden_settings_digest", "evidence_digest",
                 "load_manifest_digest", "first_receipt_digest",
                 "frozen_baseline_digest", "ruleset_digest", "snapshot_digest",
                 "operations_digest", "payload_digest", "stage_digest",
                 "early_evidence"):
        _digest(getattr(f, name), name)
    if f.challenge_digest != hc:
        raise Refuse("live facts are bound to a different challenge")
    if f.prior_history_digest != canonical_hash(prior):
        raise Refuse("live facts are bound to a different approval history")
    if f.hidden_settings_digest != hhidden:
        raise Refuse("hidden-settings evidence digest mismatch")
    if f.writer_commit != p.writer_commit:
        raise Refuse("independently verified W differs from the policy")
    if f.load_manifest_digest != canonical_hash([dict(x) for x in p.load_manifest]):
        raise Refuse("independently verified load manifest differs from the policy")
    _dec(f.inventory_id, "inventory_id")
    if f.confirmed_release_id != "":
        _dec(f.confirmed_release_id, "confirmed_release_id")
    _hex(f.head_sha, "head_sha", 40)
    if _utc(f.carriers_expire_at, "carriers_expire_at") < expiry:
        raise Refuse("challenge outlives the earliest production carrier")
    _dec(f.preflight_check_id, "preflight_check_id")
    if f.preflight_check_id != p.preflight_job_name and \
            f.preflight_check_id == "":
        raise Refuse("no preflight check id in the publisher facts")
    if not start <= _utc(f.verified_at, "verified_at") < expiry:
        raise Refuse("live facts were not verified inside this round's window")
    if f.preceding_ledger_head != ZERO:
        _digest(f.preceding_ledger_head, "preceding_ledger_head")
    ev = _exact(f.evidence_package, _FACTS_EVIDENCE_KEYS,
                "facts.evidence_package")
    if ev["source"] != "publisher-live-facts-independent-v5" \
            or ev["policy_digest"] != hpolicy or ev["challenge_digest"] != hc \
            or ev["hidden_settings_digest"] != hhidden \
            or ev["pending_digest"] != f.pending_digest \
            or ev["writer_commit"] != p.writer_commit \
            or ev["inventory_id"] != f.inventory_id \
            or ev["first_receipt_digest"] != f.first_receipt_digest \
            or ev["publisher_receipt"] != canonical_hash(f.publisher_receipt) \
            or ev["ruleset_digest"] != f.ruleset_digest \
            or ev["stage_digest"] != f.stage_digest \
            or ev["payload_digest"] != f.payload_digest \
            or ev["snapshot_digest"] != f.snapshot_digest \
            or ev["operations_digest"] != f.operations_digest \
            or ev["verified_at"] != f.verified_at:
        raise Refuse("live-facts evidence is bound to another round")
    if f.evidence_digest != canonical_hash(ev):
        raise Refuse("live-facts evidence digest does not match its package")
    # The frozen B=1 producer job-set baseline digest is part of the ORIGINAL
    # publisher facts; the stage observation proves live rows against it later.


def normalize_ruleset(rs: dict, tag: str) -> dict:
    """Normalized reviewed ruleset view; exact tag scope, no glob engine."""
    if type(rs) is not dict:
        raise Refuse("ruleset: not a response object")
    rid = str(_int_id(rs.get("id"), "ruleset.id"))
    if rs.get("target") != "tag" or rs.get("enforcement") != "active":
        raise Refuse("ruleset target/enforcement is not tag/active")
    cond = rs.get("conditions")
    if type(cond) is not dict or set(cond) != {"ref_name"}:
        raise Refuse("ruleset conditions are not the reviewed tag scope")
    ref = cond["ref_name"]
    if type(ref) is not dict or set(ref) != {"include", "exclude"} \
            or type(ref["include"]) is not list or type(ref["exclude"]) is not list:
        raise Refuse("ruleset ref_name condition has an unsupported shape")
    if ref["include"] != [TAG_REF_PREFIX + tag] or ref["exclude"] != []:
        raise Refuse("ruleset does not apply exactly to the current tag")
    rules = rs.get("rules")
    if type(rules) is not list or not rules:
        raise Refuse("ruleset has no rules")
    types = []
    for rule in rules:
        if type(rule) is not dict or type(rule.get("type")) is not str:
            raise Refuse("ruleset rule has no exact type")
        types.append(rule["type"])
    if set(types) != set(REQUIRED_RULE_TYPES) or len(types) != len(REQUIRED_RULE_TYPES):
        raise Refuse("ruleset lacks effective creation/update/deletion limits")
    if "current_user_can_bypass" in rs and rs["current_user_can_bypass"] is True:
        raise Refuse("ruleset explicitly allows bypass for the current user")
    actors = rs.get("bypass_actors")
    if actors is not None and (type(actors) is not list or actors):
        raise Refuse("ruleset has bypass actors or a malformed bypass list")
    return {"id": rid, "target": "tag", "enforcement": "active",
            "tag": tag, "rules": sorted(types)}


def _check_environment(g: GithubReturns, p: Policy) -> str:
    e = _project(g.environment,
                 ("id", "name", "protection_rules", "deployment_branch_policy"),
                 "environment")
    if str(_int_id(e["id"], "environment.id")) != p.environment_id \
            or e["name"] != p.environment_name:
        raise Refuse("environment ID or name differs from the reviewed E")
    dp = _exact(e["deployment_branch_policy"], _DEPLOY_POLICY_KEYS,
                "deployment_branch_policy")
    if dp["protected_branches"] is not False or dp["custom_branch_policies"] is not True:
        raise Refuse("environment is not locked to custom tag policies")
    rules = e["protection_rules"]
    if type(rules) is not list or not rules:
        raise Refuse("environment has no protection rules")
    rr = []
    for i, row in enumerate(rules):
        _project(row, ("id", "type"), f"protection_rules[{i}]",
                 allow_none=_NULLABLE)
        _int_id(row["id"], f"protection_rules[{i}].id")
        rr.append(row)
    required = [r for r in rr if r["type"] == "required_reviewers"]
    if len(required) != 1 or str(required[0]["id"]) != p.reviewer_rule_id:
        raise Refuse("environment does not have the one reviewed reviewer rule")
    rule = required[0]
    if rule.get("prevent_self_review") is not True:
        raise Refuse("prevent_self_review is not visible and true")
    reviewers = rule.get("reviewers")
    if type(reviewers) is not list or len(reviewers) != 1:
        raise Refuse("required_reviewers is not a single designated User")
    row = _exact(reviewers[0], _REVIEWER_ROW_KEYS, "reviewers[0]")
    if row["type"] != "User":
        raise Refuse("required reviewer is not a User")
    _identity(row["reviewer"], p.reviewer, "reviewers[0].reviewer")
    # H17: the reviewed environment allows exactly the one required_reviewers
    # rule and at most a normal `branch_policy` rule with the reviewed tag
    # policy ID/name.  Any unknown, extra or security-affecting rule refuses.
    for r in rr:
        if r["type"] == "required_reviewers":
            continue
        if r["type"] == "branch_policy":
            if str(r.get("id")) != p.tag_policy_id \
                    or r.get("name") != p.tag_pattern:
                raise Refuse("extra environment branch_policy rule is unreviewed")
            continue
        if r["type"] == "wait_timer" and r.get("wait_timer") == 0:
            continue
        raise Refuse("extra environment protection rule is unreviewed or security-affecting")
    if len([r for r in rr if r["type"] == "branch_policy"]) > 1:
        raise Refuse("environment has multiple branch_policy rules")
    if type(g.branch_policies) not in (tuple, list) or not g.branch_policies \
            or g.branch_policies_complete is not True:
        raise Refuse("deployment branch policies are absent or not a complete page")
    if len(g.branch_policies) != 1:
        raise Refuse("environment allows more than the one reviewed tag policy")
    bp = g.branch_policies[0]
    _project(bp, ("id", "name"), "branch_policies[0]", allow_none=_NULLABLE)
    if str(_int_id(bp["id"], "branch_policies[0].id")) != p.tag_policy_id \
            or bp["name"] != p.tag_pattern:
        raise Refuse("tag policy ID or exact pattern differs from the policy")
    if "type" in bp and bp["type"] != "tag":
        raise Refuse("deployment branch policy is not a tag policy")
    rs = _project(g.ruleset,
                  ("id", "target", "enforcement", "conditions", "rules"),
                  "ruleset", allow_none=("created_at", "updated_at", "bypass_actors"),
                  optional=("name", "created_at", "updated_at", "bypass_actors",
                            "current_user_can_bypass"))
    if "bypass_actors" in g.ruleset and g.ruleset["bypass_actors"] is not None:
        raise Refuse("bypass_actors is not visible to an Actions-read token")
    view = normalize_ruleset(rs, p.tag)
    if view["id"] != p.ruleset_id:
        raise Refuse("ruleset ID differs from the reviewed version")
    if canonical_hash(view) != p.ruleset_digest:
        raise Refuse("visible ruleset is not the reviewed normalized rule version")
    return canonical_hash(view)


def _api_utc(v, name: str, current):
    if type(v) is not str or not v.endswith("Z"):
        raise Refuse(f"{name}: malformed REST UTC timestamp")
    try:
        d = datetime.fromisoformat(v[:-1] + "+00:00")
    except ValueError as exc:
        raise Refuse(f"{name}: malformed REST UTC timestamp") from exc
    if d > current:
        raise Refuse(f"{name}: timestamp is in the future")
    return d


def _job_state(status: str, conclusion, name: str) -> None:
    if status == "completed":
        if conclusion not in ("success", "failure", "cancelled", "skipped",
                              "timed_out", "action_required"):
            raise Refuse(f"{name}: completed job has no valid conclusion")
    elif conclusion is not None:
        raise Refuse(f"{name}: non-completed job has a conclusion")


def _check_run_and_jobs(g: GithubReturns, p: Policy, f: LiveFacts,
                        c: EarlyChallenge, phase: str, current,
                        review_id: str, review_check: str,
                        observation: StageObservation):
    r = _project(g.run,
                 ("id", "run_attempt", "actor", "triggering_actor", "status",
                  "workflow_id", "path", "head_sha", "head_branch",
                  "event", "repository", "head_repository", "referenced_workflows"),
                 "run", allow_none=("conclusion", "created_at", "updated_at",
                                    "run_started_at"),
                 optional=("conclusion", "created_at", "updated_at",
                           "run_started_at"))
    if str(_int_id(r["id"], "run.id")) != c.run_id:
        raise Refuse("run read-back is for another R")
    _int_id(r["run_attempt"], "run.run_attempt")
    if str(r["run_attempt"]) != c.attempt:
        raise Refuse("run attempt differs from this round's J")
    if str(_int_id(r["workflow_id"], "run.workflow_id")) != p.workflow_id \
            or r["path"] != p.workflow_path or r["event"] != p.event:
        raise Refuse("run workflow identity differs from the policy")
    if r["head_branch"] != p.tag or r["head_sha"] != f.head_sha:
        raise Refuse("run head does not match the independently verified F/tag")
    if r["status"] != "in_progress" or r.get("conclusion") is not None:
        raise Refuse("run is not an in-progress run without a conclusion")
    _identity(r["actor"], p.actor, "run.actor")
    _identity(r["triggering_actor"], p.triggering_actor, "run.triggering_actor")
    if str(r["actor"]["id"]) == str(r["triggering_actor"]["id"]) \
            and r["actor"]["login"] != p.actor["login"]:
        raise Refuse("run identities are confused")
    for name in ("repository", "head_repository"):
        repo = _project(r[name], ("id", "full_name"), "run." + name)
        if str(_int_id(repo["id"], "run." + name + ".id")) != p.repository_id \
                or repo["full_name"] != p.repository:
            raise Refuse(f"run.{name} is from the wrong repository")
    # This standalone judgement trusts its independently reviewed Policy.
    # Both stages must observe the same three tag-run roles for this J.
    rows = r["referenced_workflows"]
    credits = "storytold/craft-common-actions/.github/workflows/refresh-contributors.yml"
    expected = [{"path": credits + "@" + p.shared_pin, "sha": p.shared_pin}]
    for name in ("fork-platforms.yml", "lite.yml"):
        expected.append({"path": f"{p.repository}/.github/workflows/{name}@{f.head_sha}",
                         "sha": f.head_sha, "ref": TAG_REF_PREFIX + p.tag})
    if type(rows) is not list or len(rows) != len(expected) or any(
            row not in rows for row in expected):
        raise Refuse("run referenced workflows differ from the reviewed policy")
    for key in ("created_at", "updated_at", "run_started_at"):
        if key in r and r[key] is not None:
            _api_utc(r[key], "run." + key, current)
    if type(g.jobs) not in (tuple, list) or not g.jobs:
        raise Refuse("no attempt-jobs read-back")
    rows = []
    for i, j in enumerate(g.jobs):
        j = _project(j,
                     ("id", "run_id", "run_attempt", "name", "status",
                      "check_run_url"),
                     f"jobs[{i}]",
                     allow_none=("conclusion", "started_at", "completed_at"),
                     optional=("conclusion", "head_sha", "started_at",
                               "completed_at"))
        _int_id(j["id"], f"jobs[{i}].id")
        _int_id(j["run_attempt"], f"jobs[{i}].run_attempt")
        if type(j["run_id"]) is not int or str(j["run_id"]) != c.run_id \
                or str(j["run_attempt"]) != c.attempt:
            raise Refuse(f"jobs[{i}] belongs to another R/J")
        if j["status"] not in ("queued", "in_progress", "completed"):
            raise Refuse(f"jobs[{i}] has an unknown status")
        _job_state(j["status"], j.get("conclusion"), f"jobs[{i}]")
        if "head_sha" in j and j["head_sha"] != r["head_sha"]:
            raise Refuse(f"jobs[{i}] head_sha differs from the run")
        started = _api_utc(j["started_at"], f"jobs[{i}].started_at", current) \
            if j.get("started_at") else None
        completed = _api_utc(j["completed_at"], f"jobs[{i}].completed_at", current) \
            if j.get("completed_at") else None
        if started and completed and completed < started:
            raise Refuse(f"jobs[{i}]: completed_at precedes started_at")
        if j["status"] == "completed" and completed is None:
            raise Refuse(f"jobs[{i}]: completed job has no completion time")
        if j["status"] != "completed" and completed is not None:
            raise Refuse(f"jobs[{i}]: running job has a completion time")
        # A running review job produces the immutable appendix; an explicit
        # start later than that appendix is a contradiction in BOTH phases.
        # Same second is lawful; optional started_at stays optional.
        if started and j["name"] == p.review_job_name \
                and started > _utc(_ReviewProof(g.review_proof).observed_at,
                                    "review_proof.observed_at"):
            raise Refuse("review job started after the immutable review proof")
        rows.append(j)
    if len({str(x["id"]) for x in rows}) != len(rows) \
            or len({x["name"] for x in rows}) != len(rows):
        raise Refuse("job IDs or role names are duplicated")
    # P11: every non-control job must be bound by the separately reviewed
    # B=1 producer job set carried in this observation.  No filtering, no
    # arbitrary whitelist, no re-invented platform matrix.
    control = {p.preflight_job_name, p.review_job_name, "draft"}
    obs_control = [x[0] for x in observation.control_jobs]
    if len(obs_control) != len(set(obs_control)):
        raise Refuse("control role aliases are duplicated")
    present = {}
    for x in rows:
        if x["name"] not in control:
            if x["name"] not in observation.producer_job_set:
                raise Refuse("unknown or unreviewed production job in this attempt")
            present[x["name"]] = x
    for x in rows:
        if x["name"] in control and x["name"] not in obs_control:
            raise Refuse("control role is not bound by the stage observation")
    for role, job_id, check_id, job_name in (
            ("preflight", c.preflight_job_id, c.preflight_check_id,
             p.preflight_job_name),
            ("review", review_id, review_check, p.review_job_name)):
        found = [j for j in rows if str(j["id"]) == job_id]
        if len(found) != 1:
            raise Refuse(f"{role} job row is not unique")
        j = found[0]
        want = f"https://api.github.com/repos/{p.repository}/check-runs/{check_id}"
        if j["name"] != job_name or j["check_run_url"] != want:
            raise Refuse(f"{role} job name or check_run_url is not this round's context")
        _check_phase_job(phase, role, j)
    # Control-role ID/check/name must equal the exact reviewed observation rows.
    for row in observation.control_jobs:
        name, jid, cid, status, conclusion = row
        found = [j for j in rows if j["name"] == name]
        if len(found) != 1 or str(found[0]["id"]) != str(jid) \
                or found[0]["check_run_url"] != \
                f"https://api.github.com/repos/{p.repository}/check-runs/{cid}" \
                or (found[0]["status"], found[0].get("conclusion")) != \
                (status, conclusion):
            raise Refuse("control job row differs from the stage observation")
    # writer: exactly one in_progress draft, only after review completed.
    draft = [j for j in rows if j["name"] == "draft"]
    if phase == "writer":
        if len(draft) != 1 or (draft[0]["status"], draft[0].get("conclusion")) \
                != ("in_progress", None):
            raise Refuse("writer requires its own unique in_progress draft")
    elif draft:
        raise Refuse("writer job appears before the writer phase")
    # P9/P4: preflight completion must be strictly before pending observation,
    # and the early challenge must have been produced while preflight ran.
    pre = next(x for x in rows if str(x["id"]) == c.preflight_job_id)
    t_early = _utc(c.evidence_package["observed_at"], "challenge.observed_at")
    t_pending = _utc(pending_time(p, c, observation), "pending.observed_at")
    t_pre = _api_utc(pre.get("completed_at"),
                     "preflight.completed_at", current) \
        if pre.get("completed_at") else None
    if t_pre is None:
        raise Refuse("preflight completion time is missing")
    if not (t_early < t_pre < t_pending):
        raise Refuse("preflight completion / challenge / pending order is wrong")
    if f.preflight_check_id != c.preflight_check_id:
        raise Refuse("trusted job context check IDs differ from this round")
    return canonical_hash([str(x["id"]) for x in rows])


def pending_time(p, c, observation):
    return observation.pending_observed_at


def _check_phase_job(phase: str, role: str, j: dict) -> None:
    """Reviewed per-phase job contract for the two control roles."""
    state = (j["status"], j.get("conclusion"))
    if role == "preflight":
        if state != ("completed", "success"):
            raise Refuse("preflight job is not completed/success")
    elif phase == "review":
        if state != ("in_progress", None):
            raise Refuse("review job is not in its running state")
    else:  # writer
        if state != ("completed", "success"):
            raise Refuse("writer requires the same review completed/success")


def trusted_context_digest(c: EarlyChallenge, jobs) -> str:
    """Independent publisher proof of the real job/check context."""
    rows = [[str(j["id"]), j["name"], j["check_run_url"]] for j in jobs]
    return canonical_hash({
        "kind": "pc26-trusted-job-context-v5",
        "challenge_digest": challenge_digest(c),
        "preflight_check_id": c.preflight_check_id,
        "job_rows": rows,
    })


def _check_pending(s: PendingEvidence, p: Policy, hc: str, start, expiry):
    if s.kind != "pc26-pending-evidence-v5":
        raise Refuse("unreviewed pending-evidence object")
    if type(s.snapshot) not in (tuple, list) or len(s.snapshot) != 1 \
            or s.page_complete is not True or s.publisher_checked is not True:
        raise Refuse("no unique, complete, publisher-checked pending review")
    row = _project(s.snapshot[0],
                   ("environment", "current_user_can_approve", "reviewers"),
                   "pending[0]", allow_none=("wait_timer_started_at",),
                   optional=("wait_timer", "wait_timer_started_at"))
    if type(row["current_user_can_approve"]) is not bool:
        raise Refuse("current_user_can_approve is not a boolean")
    env = _project(row["environment"], ("id", "name"),
                   "pending[0].environment")
    if str(_int_id(env["id"], "pending.environment.id")) != p.environment_id \
            or env["name"] != p.environment_name:
        raise Refuse("pending deployment is for another environment")
    if type(row["reviewers"]) is not list or len(row["reviewers"]) != 1:
        raise Refuse("pending deployment does not have one designated reviewer role")
    rr = _exact(row["reviewers"][0], _REVIEWER_ROW_KEYS, "pending[0].reviewers[0]")
    if rr["type"] != "User":
        raise Refuse("pending reviewer role is not a User")
    _identity(rr["reviewer"], p.reviewer, "pending[0].reviewers[0].reviewer")
    if not start <= _utc(s.observed_at, "pending.observed_at") < expiry:
        raise Refuse("pending snapshot was not taken inside this round's window")
    canonical_bytes(list(s.snapshot))
    pending_digest = canonical_hash({
        "kind": "pc26-pending-snapshot-v5", "challenge_digest": hc,
        "snapshot": list(s.snapshot), "observed_at": s.observed_at,
        "page_complete": s.page_complete, "publisher_checked": s.publisher_checked})
    _digest(s.snapshot_digest, "pending.snapshot_digest")
    if s.snapshot_digest != pending_digest:
        raise Refuse("pending snapshot digest does not match the waiting-time view")
    _digest(s.evidence_digest, "pending.evidence_digest")
    # Both IDs may legitimately be absent at the pending stage.  If one is
    # present, both must be exact canonical decimal IDs and are checked later
    # against the appended review proof (never used to rewrite the snapshot).
    if (s.review_job_id == "") != (s.review_check_id == ""):
        raise Refuse("pending has only one of the two review IDs")
    if s.review_job_id != "":
        _dec(s.review_job_id, "pending.review_job_id")
        _dec(s.review_check_id, "pending.review_check_id")
    ev = _exact(s.evidence_package, _PENDING_EVIDENCE_KEYS,
                "pending.evidence_package")
    if ev["source"] != "publisher-pending-snapshot-v5" \
            or ev["challenge_digest"] != hc \
            or ev["snapshot_digest"] != pending_digest \
            or ev["observed_at"] != s.observed_at \
            or ev["review_job_id"] != s.review_job_id \
            or ev["review_check_id"] != s.review_check_id \
            or ev["publisher_checked"] is not True:
        raise Refuse("pending evidence is bound to another round or snapshot")
    if s.evidence_digest != canonical_hash(ev):
        raise Refuse("pending evidence digest does not match its package")
    return pending_digest


def _check_asset_rows(rows, d: str, p: Policy, name: str) -> None:
    """Reviewed asset-row semantics; not a rewrite of the 29-file inventory."""
    seen, lower, seen_ids = set(), set(), set()
    for i, row in enumerate(rows):
        # P2: asset IDs must be canonical decimal; integer and equal-value
        # string normalise to the same ID and are de-duplicated.
        canonical_id = _dec(str(row["id"]), f"{name}[{i}].id") \
            if type(row["id"]) is int else _dec(row["id"], f"{name}[{i}].id")
        if canonical_id == "0":
            raise Refuse(f"{name}[{i}]: zero asset ID is not a real ID")
        if canonical_id in seen_ids:
            raise Refuse(f"{name}: duplicate asset ID")
        seen_ids.add(canonical_id)
        if not ASSET_NAME_RE.fullmatch(row["name"]):
            raise Refuse(f"{name}[{i}]: illegal path or name")
        if row["name"] in seen or row["name"].lower() in lower:
            raise Refuse(f"{name}: duplicate or case-colliding asset name")
        seen.add(row["name"])
        lower.add(row["name"].lower())
        if row["state"] != "uploaded" or row["uploader"] != p.draft_author["login"]:
            raise Refuse(f"{name}[{i}]: wrong state or uploader")
        if type(row["size"]) is not int or row["size"] <= 0:
            raise Refuse(f"{name}[{i}]: bad size")
        _digest(row["sha256"], f"{name}[{i}].sha256")


def _check_commitments(m: Commitments, p: Policy, f: LiveFacts,
                       c: EarlyChallenge, pending: PendingEvidence,
                       hpolicy: str, hc: str, prior: list,
                       hhidden: str, hpending: str, hstage: str,
                       start, expiry, current):
    if m.kind != "pc26-publisher-commitments-v5" or m.schema != SCHEMA:
        raise Refuse("unreviewed publisher commitments object")
    if m.policy_digest != hpolicy or m.writer_commit != p.writer_commit \
            or m.load_manifest_digest != f.load_manifest_digest:
        raise Refuse("commitments are bound to another policy or W")
    for name in ("first_receipt_digest", "snapshot_digest", "operations_digest",
                 "intent_digest", "challenge_digest", "pending_digest",
                 "prior_history_digest", "hidden_settings_digest", "evidence",
                 "payload_digest", "stage_digest", "early_evidence"):
        _digest(getattr(m, name), name)
    if m.first_receipt_digest != c.first_receipt_digest \
            or m.first_receipt_digest != f.first_receipt_digest:
        raise Refuse("H(C) does not match the preflight and independent C summary")
    if m.challenge_digest != hc or m.pending_digest != hpending \
            or m.prior_history_digest != canonical_hash(prior) \
            or m.hidden_settings_digest != hhidden or m.stage_digest != hstage:
        raise Refuse("commitments are bound to another challenge/history/evidence")
    if m.early_evidence != c.independent_evidence:
        raise Refuse("early preflight bytes are not the externally frozen ones")
    if m.inventory_id != f.inventory_id:
        raise Refuse("inventory ID differs from the independently verified one")
    _dec(m.inventory_id, "commitments.inventory_id")
    if m.prev != f.preceding_ledger_head or m.prev != c.preceding_ledger_head:
        raise Refuse("prior ledger head differs from the sealed record")
    if m.prev != ZERO:
        _digest(m.prev, "prev")
    elif int(c.attempt) > 1:
        raise Refuse("a retry must bind the previous round's real ledger head")
    if not TARGET_RE.fullmatch(m.target):
        raise Refuse("target is neither NEW nor FILL with a concrete decimal D")
    is_new = m.target == "NEW"
    if m.op != ("create" if is_new else "upload"):
        raise Refuse("operation kind does not match the target")
    if (is_new and (m.prev != ZERO or int(c.attempt) != 1)) or \
            (not is_new and (m.prev == ZERO or int(c.attempt) < 2)):
        raise Refuse("NEW/FILL round does not match the prior record")

    _exact(m.snapshot, _SNAPSHOT_KEYS, "snapshot")
    if type(m.snapshot["releases"]) is not list or type(m.snapshot["assets"]) is not list:
        raise Refuse("snapshot S is not a canonical view")
    canonical_bytes(m.snapshot)
    if m.snapshot["draft"] is not True:
        raise Refuse("FILL target is not an unpublished draft")
    if m.snapshot_digest != canonical_hash(m.snapshot) \
            or m.snapshot_digest != f.snapshot_digest:
        raise Refuse("H(S) does not match the sealed and independently verified view")
    if type(m.operations) not in (tuple, list):
        raise Refuse("ordered operations O is malformed")
    if m.operations_digest != canonical_hash([dict(x) for x in m.operations]) \
            or m.operations_digest != f.operations_digest:
        raise Refuse("H(O) does not match the sealed ordered operations")
    hp = payload_digest_of(m, p, f, c)
    if m.payload_digest != hp or m.payload_digest != f.payload_digest \
            or (is_new and hp != p.create_body_digest):
        raise Refuse("create/existing payload differs from the approved digest")
    if is_new:
        if m.snapshot["releases"] or m.snapshot["assets"] or len(m.operations) != 0:
            raise Refuse("NEW must be create-only against an authoritative empty S")
        if f.confirmed_release_id != "":
            raise Refuse("NEW cannot name an existing D")
        if m.create_body["body"].count(p.tag) < 1:
            raise Refuse("create body is not bound to the reviewed tag")
    else:
        d = m.target.split(":", 1)[1]
        if d == "0" or f.confirmed_release_id != d:
            raise Refuse("FILL is not bound to the independently confirmed D")
        rel = _exact(m.snapshot["releases"][0], _RELEASE_ROW_KEYS, "releases[0]") \
            if len(m.snapshot["releases"]) == 1 and type(m.snapshot["releases"][0]) is dict \
            else None
        if rel is None or rel["id"] != d or rel["draft"] is not True \
                or rel["tag_name"] != p.tag or rel["name"] != p.release_title:
            raise Refuse("FILL snapshot does not name that one unpublished D")
        existing = [_exact(row, _ASSET_ROW_KEYS, f"assets[{i}]")
                    for i, row in enumerate(m.snapshot["assets"])]
        _check_asset_rows(existing, d, p, "existing assets")
        if m.create_body != {}:
            raise Refuse("FILL must not carry a create body")
        if not m.operations:
            raise Refuse("FILL has no ordered allowed uploads")
        names = [x["name"] for x in existing]
        for i, op in enumerate(m.operations):
            _exact(op, _OP_KEYS, f"operations[{i}]")
            if type(op["order"]) is not int or op["order"] != i:
                raise Refuse("operations are not in the sealed fixed order")
            if op["release-id"] != d:
                raise Refuse("an operation is bound to another release")
            _str(op["name"], f"operations[{i}].name")
            if not ASSET_NAME_RE.fullmatch(op["name"]):
                raise Refuse("an operation has an illegal asset path/name")
            _digest(op["sha256"], f"operations[{i}].sha256")
            if type(op["size"]) is not int or op["size"] <= 0:
                raise Refuse("an operation has no positive bounded size")
            names.append(op["name"])
        if len(set(names)) != len(names) \
                or len({x.lower() for x in names}) != len(names):
            raise Refuse("duplicate or case-colliding asset name")
        if existing and [x["name"] for x in existing] != \
                sorted(x["name"] for x in existing):
            raise Refuse("existing asset snapshot is not in the reviewed order")
    receipt = publisher_receipt(p, c, pending, m, f)
    if receipt != f.publisher_receipt \
            or receipt["stage_digest"] != hstage \
            or receipt["payload_digest"] != hp \
            or receipt["early_evidence"] != c.independent_evidence:
        raise Refuse("publisher challenge receipt is not reconstructible")
    ev = _exact(m.evidence_package, _PUBLISHER_EVIDENCE_KEYS,
                "commitments.evidence_package")
    if ev["source"] != "publisher-verification-package-v5" \
            or ev["policy_digest"] != hpolicy or ev["challenge_digest"] != hc \
            or ev["pending_digest"] != hpending \
            or ev["prior_history_digest"] != canonical_hash(prior) \
            or ev["hidden_settings_digest"] != hhidden or ev["prev"] != m.prev \
            or ev["stage_digest"] != hstage or ev["payload_digest"] != hp:
        raise Refuse("publisher verification package is bound to another round")
    if not start <= _utc(ev["verified_at"], "publisher evidence.verified_at") <= current:
        raise Refuse("publisher verification package is stale or in the future")
    if m.evidence != canonical_hash(ev):
        raise Refuse("publisher evidence digest does not match its package")
    intent = build_intent(p, f, c, m)
    _exact(m.intent, _INTENT_KEYS, "intent A")
    if canonical_bytes(m.intent) != canonical_bytes(intent):
        raise Refuse("sealed intent A differs from the rebuilt round intent")
    if m.intent_digest != canonical_hash(intent):
        raise Refuse("H(A) does not match the sealed intent")
    note = build_note(p, f, c, m)
    if m.note != note:
        raise Refuse("short note is not the deterministic commitment for this round")
    return note, intent, is_new


def _check_review_proof(rp: ReviewProof, c: EarlyChallenge,
                        pending: PendingEvidence, m: Commitments,
                        prior: list, new: dict, p: Policy,
                        hc: str, hpending: str, hstage: str,
                        start, expiry, current) -> str:
    """Immutable APPENDED review evidence; binds early + approval results.

    This is a LATE appendix, never part of the early originals: no early
    challenge, pending snapshot or publisher-fact field may require it.


    No field here may be derived from the writer's own new facts.  Its digest
    must be supplied by the caller (ReviewProof.review_result_digest), so the
    early frozen bytes are never self-certified by a later object.
    """
    if rp.kind != "pc26-review-proof-v5" or rp.schema != SCHEMA \
            or rp.source != "review-immutable-appendix-v5":
        raise Refuse("unreviewed review-proof object or source")
    _dec(rp.run_id, "review_proof.run_id")
    _dec(rp.attempt, "review_proof.attempt")
    _dec(rp.environment_id, "review_proof.environment_id")
    for name in ("preflight_job_id", "preflight_check_id",
                 "review_job_id", "review_check_id"):
        _dec(getattr(rp, name), "review_proof." + name)
    for name in ("challenge_digest", "pending_digest", "intent_digest",
                 "note_digest", "approval_digest", "review_result_digest"):
        _digest(getattr(rp, name), "review_proof." + name)
    if rp.run_id != c.run_id or rp.attempt != c.attempt \
            or rp.environment_id != p.environment_id \
            or rp.preflight_job_id != c.preflight_job_id \
            or rp.preflight_check_id != c.preflight_check_id \
            or rp.challenge_digest != hc or rp.pending_digest != hpending \
            or rp.intent_digest != m.intent_digest:
        raise Refuse("review proof is bound to another round or early commitment")
    _policy_ident(rp.reviewer, "review_proof.reviewer")
    if rp.reviewer != p.reviewer:
        raise Refuse("review proof reviewer differs from the reviewed policy")
    if rp.note_digest != canonical_hash(m.note) \
            or rp.approval_digest != canonical_hash(new):
        raise Refuse("review proof does not bind the approved note and new row")
    # If the pending snapshot already had both IDs, the appendix must agree.
    if pending.review_job_id != "" and (
            rp.review_job_id != pending.review_job_id
            or rp.review_check_id != pending.review_check_id):
        raise Refuse("review proof contradicts the frozen pending IDs")
    if not start <= _utc(rp.observed_at, "review_proof.observed_at") <= current:
        raise Refuse("review proof is stale or in the future")
    body = {k: getattr(rp, k) for k in _REVIEW_PROOF_KEYS
            if k != "review_result_digest"}
    body["stage_digest"] = hstage
    body["prior_history_digest"] = canonical_hash(prior)
    if canonical_hash(body) != rp.review_result_digest:
        raise Refuse("review result digest does not match the immutable appendix")
    return rp.review_result_digest


# ---------------------------------------------------------------------------
# The single public judgement
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Stage observation: a later, independently observed live-job proof
# ---------------------------------------------------------------------------

def dataclasses_replace_obs(obs: StageObservation, review_output,
                            review_output_anchor: dict) -> StageObservation:
    """Build the writer observation from the independent handoff entry.

    The original observation must ALREADY carry the reviewed evidence digest
    and a self-consistent observation_digest.  Nothing is overwritten, no old
    timestamp is re-signed, and a conflicting value refuses.  The independent
    entry params remain the only source of `review_output`/`anchor`; the
    current observation is never a trust anchor.
    """
    if type(review_output_anchor) is not dict:
        raise Refuse("review output anchor must be a reviewed sealed record")
    want = review_output_anchor.get("review_output_digest", "")
    ev = obs.evidence_package
    if type(ev) is not dict or ev.get("review_output_digest", "") != want \
            or want == "":
        raise Refuse("writer observation evidence digest conflicts with the external anchor")
    if obs.review_output or obs.review_output_anchor:
        raise Refuse("writer observation already carries a review output")
    fields = {k: getattr(obs, k) for k in obs.__dataclass_fields__}
    fields.update(review_output=review_output,
                  review_output_anchor=review_output_anchor)
    built = StageObservation(**fields)
    if obs.observation_digest != observation_digest(built):
        raise Refuse("stage observation digest does not match its body")
    return built


def _StageObservation(raw: dict):
    """Rebuild a StageObservation from its canonical public dict."""
    return StageObservation(**raw)


def _ReviewProof(raw: dict):
    return ReviewProof(**raw)


def observation_digest(obs: StageObservation) -> str:
    """H of the observation body; never includes its own digest."""
    body = {k: getattr(obs, k) for k in obs.__dataclass_fields__
            if k not in ("evidence_package", "observation_digest",
                         "review_output", "review_output_anchor")}
    # A None conclusion is a normal in-progress role; canonical objects forbid
    # null, so encode the exact state as a stable string.
    body["control_jobs"] = [
        [x[0], str(x[1]), str(x[2]), x[3],
         x[4] if x[4] is not None else "none"] for x in obs.control_jobs]
    # The writer-only handoff comes from the INDEPENDENT entry params and is
    # deliberately NOT part of the observation body: no double source.
    return canonical_hash(body)


def _check_stage_observation(obs: StageObservation, c: EarlyChallenge,
                             g: GithubReturns, f: LiveFacts,
                             pending: PendingEvidence, hpolicy: str,
                             hc: str, hstage: str, hruleset: str,
                             p: Policy, current):
    """Review the phase's own appended observation; never rewrite early facts."""
    _dec(obs.run_id, "observation.run_id")
    _dec(obs.attempt, "observation.attempt")
    for name in ("job_context_digest", "previous_digest",
                 "challenge_digest", "review_result_digest",
                 "observation_digest"):
        _digest(getattr(obs, name), name)
    if obs.kind != "pc26-stage-observation-v5" or obs.schema != SCHEMA \
            or obs.source != "phase-independent-live-observation-v5":
        raise Refuse("unreviewed stage observation object or source")
    if obs.run_id != c.run_id or obs.attempt != c.attempt \
            or obs.phase != g.phase or obs.challenge_digest != hc:
        raise Refuse("stage observation is bound to another round or phase")
    if obs.stage not in ("review", "writer"):
        raise Refuse("unknown stage")
    if obs.job_context_digest != trusted_context_digest(c, g.jobs):
        raise Refuse("stage observation job context differs from the live rows")
    if obs.previous_digest != hstage and obs.stage == "review":
        raise Refuse("review observation is not bound to the frozen stage digest")
    if obs.stage == "writer":
        _check_writer_handoff(obs, c, g, f, pending, p, hpolicy,
                              hc, hstage, current)
    elif obs.review_output or obs.review_output_anchor:
        raise Refuse("review phase must not carry a prior review output")
    if obs.observation_digest != observation_digest(obs):
        raise Refuse("stage observation digest does not match its body")
    ev = _exact(obs.evidence_package, _OBS_EVIDENCE_KEYS,
                "observation.evidence_package")
    if ev["source"] != "phase-independent-live-observation-v5" \
            or ev["run_id"] != c.run_id or ev["attempt"] != c.attempt \
            or ev["phase"] != g.phase or ev["stage"] != obs.stage \
            or ev["observed_at"] != obs.observed_at \
            or ev["job_context_digest"] != obs.job_context_digest \
            or ev["previous_digest"] != obs.previous_digest \
            or ev["challenge_digest"] != hc \
            or ev["review_result_digest"] != obs.review_result_digest \
            or ev["review_output_digest"] != expected_review_output_digest(obs):
        raise Refuse("stage observation evidence is bound to another view")
    # The producer job set must be the frozen B=1 baseline; its digest is in
    # the ORIGINAL publisher facts, not in a later object.
    base = canonical_hash({
        "kind": "pc26-frozen-b1-producer-set-v5",
        "policy_digest": hpolicy, "challenge_digest": hc,
        "ruleset_digest": hruleset, "producer_job_set": list(obs.producer_job_set),
    })
    if base != f.frozen_baseline_digest:
        raise Refuse("producer job set differs from the reviewed B=1 baseline")
    if obs.pending_observed_at != pending.observed_at:
        raise Refuse("stage observation pending time differs from the frozen snapshot")
    if _utc(obs.observed_at, "observation.observed_at") > current:
        raise Refuse("stage observation is in the future")


def _check_writer_handoff(obs: StageObservation, c: EarlyChallenge,
                          g: GithubReturns, f: LiveFacts,
                          pending: PendingEvidence, p: Policy,
                          hpolicy: str, hc: str, hstage: str, current):
    """Writer-only: depend on the FIRST real successful review verdict.

    `obs.review_output` is the immutable full original (or strictly parsed
    canonical bytes) of the first ApprovalVerdict returned by the review
    judgement.  `obs.review_output_anchor` is the success-output digest fixed
    independently by the trusted caller from the fixed review job's real
    successful output and its independently checked sealed record.  Neither
    may be recomputed inside writer, chosen from event/observation/candidate
    data, defaulted, or replaced by a re-run of review.
    """
    if not obs.review_output or not obs.review_output_anchor:
        raise Refuse("writer is missing the first successful review output")
    if type(obs.review_output_anchor) is not dict:
        raise Refuse("review output anchor must be a reviewed sealed record")
    anchor = _exact(obs.review_output_anchor, _REVIEW_OUTPUT_ANCHOR_KEYS,
                    "review_output_anchor")
    if anchor["source"] != "trusted-caller-review-output-anchor-v5" \
            or anchor["run_id"] != c.run_id or anchor["attempt"] != c.attempt \
            or anchor["phase"] != "review" \
            or anchor["env_key"] != f"r{c.run_id}-j{c.attempt}" \
            or anchor["publisher_sealed"] is not True:
        raise Refuse("review output anchor is not the trusted caller's sealed record")
    for name in ("review_job_id", "review_check_id"):
        _dec(anchor[name], "anchor." + name)
    _digest(anchor["review_output_digest"], "anchor.review_output_digest")
    t_anchor = _utc(anchor["observed_at"], "anchor.observed_at")
    # Real order: approval observation/proof and this round's approval have
    # happened, the first review judgement succeeded, THEN its output anchor
    # is fixed, THEN the writer observation and judgement.
    t_proof = _utc(g.review_proof["observed_at"], "proof.observed_at") \
        if "observed_at" in g.review_proof else None
    if t_proof is None or not (t_proof <= t_anchor):
        raise Refuse("review output anchor predates the review proof")
    t_obs = _utc(obs.observed_at, "observation.observed_at")
    if not (t_anchor <= t_obs <= current):
        raise Refuse("review output anchor is outside the review/writer order")
    # Parse the immutable full first verdict OR its strict canonical bytes.
    raw = obs.review_output
    if type(raw) is dict:
        vo = raw
    elif type(raw) in (bytes, str):
        vo = parse_canonical(raw)
        if type(vo) is not dict:
            raise Refuse("prior review output is not a canonical verdict object")
    else:
        raise Refuse("prior review output is not a verdict object or bytes")
    _exact(vo, set(ApprovalVerdict.__dataclass_fields__), "prior_review_output")
    if vo["kind"] != "pc26-approval-necessary-condition-v5" \
            or vo["schema"] != SCHEMA or vo["scope"] != "necessary-condition-only":
        raise Refuse("prior review output kind/schema/scope is not the reviewed verdict")
    if vo["phase"] != "review":
        raise Refuse("prior review output is not from the review phase")
    if vo["run_id"] != c.run_id or vo["attempt"] != c.attempt or vo["b"] != "1":
        raise Refuse("prior review output is for another R/J/B")
    if vo["environment_id"] != p.environment_id \
            or vo["policy_digest"] != hpolicy:
        raise Refuse("prior review output policy/environment differs")
    if vo["preflight_job_id"] != c.preflight_job_id \
            or vo["preflight_check_id"] != c.preflight_check_id:
        raise Refuse("prior review output preflight job/check differs")
    if vo["review_job_id"] != anchor["review_job_id"] \
            or vo["review_check_id"] != anchor["review_check_id"]:
        raise Refuse("prior review output job/check differs from the anchor")
    if vo["nonce"] != c.nonce or vo["started_at"] != c.started_at \
            or vo["expires_at"] != c.expires_at:
        raise Refuse("prior review output nonce/window differs from the early challenge")
    if vo["early_evidence"] != c.independent_evidence \
            or vo["prior_history_digest"] != c.prior_history_digest:
        raise Refuse("prior review output early evidence/history differs")
    if tuple(vo["requires"]) != REQUIRES:
        raise Refuse("prior review output requires differs")
    if vo["stage_digest"] != hstage:
        raise Refuse("prior review output stage differs from this chain")
    # The anchor names the EXACT first verdict; its own digest is verified.
    body = {k: v for k, v in vo.items() if k != "verdict_digest"}
    if canonical_hash(body) != vo["verdict_digest"]:
        raise Refuse("prior review output verdict_digest is not self-consistent")
    if vo["verdict_digest"] != anchor["review_output_digest"]:
        raise Refuse("prior review output differs from the trusted caller's anchor")
    if _utc(vo["verified_at"], "prior.verified_at") > t_anchor:
        raise Refuse("review output anchor predates the first review verdict")
    # The first judgement can only exist after the appendix it seals, and the
    # trusted anchor can only be fixed from that judgement's real output.
    # Same-second boundaries remain lawful (<= on both sides).
    if _utc(vo["verified_at"], "prior.verified_at") < t_proof:
        raise Refuse("first review verdict predates the review proof")
    # Concrete stable fields the pure function can recompute from THIS round.
    if vo["review_job_id"] != rp_job_id(g) \
            or vo["review_check_id"] != rp_check_id(g):
        raise Refuse("prior review output job/check differs from the live appendix")
    # For the ALREADY APPROVED same review job/check, the first judgement
    # cannot postdate that job's completion, and that job cannot finish after
    # the observation that bound its control-job state (with a later GET as a
    # separate upper bound).  Optional REST timestamps are used only when
    # explicitly present; an external independent seal is neither assumed
    # inside nor outside the job, so only event relations are required.
    t_vo = _utc(vo["verified_at"], "prior.verified_at")
    t_run_obs = _api_utc(g.observed_at, "github.observed_at", current)
    t_state_obs = _utc(obs.observed_at, "observation.observed_at")
    bound = min(t_state_obs, t_run_obs)
    for j in g.jobs:
        if type(j) is not dict or str(j.get("name")) != p.review_job_name:
            continue
        jid = str(j.get("id"))
        want = f"https://api.github.com/repos/{p.repository}/check-runs/" \
               f"{anchor['review_check_id']}"
        if jid != anchor["review_job_id"] or j.get("check_run_url") != want:
            continue
        started = _api_utc(j["started_at"], "review.started_at", current) \
            if j.get("started_at") else None
        completed = _api_utc(j["completed_at"], "review.completed_at", current) \
            if j.get("completed_at") else None
        if started and completed and completed < started:
            raise Refuse("review job completed_at precedes started_at")
        if completed is not None:
            if t_vo > completed:
                raise Refuse("first review verdict postdates the review job completion")
            if completed > t_run_obs:
                raise Refuse("review job completion postdates the writer run observation")
            if completed > t_state_obs:
                raise Refuse("review job completion postdates the observation that bound it")
        if started is not None:
            if started > t_vo:
                raise Refuse("review job started after the first review verdict")
            if started > t_anchor:
                raise Refuse("review job started after the review output anchor")
            if started > t_state_obs:
                raise Refuse("review job started after the observation that bound it")
        # The writer's own role can only start after the review role ended;
        # its explicit start cannot postdate the observation that saw it
        # running, and defaults to that bound when the optional field is absent.
        for w in g.jobs:
            if type(w) is dict and str(w.get("name")) == "draft":
                t_draft = _api_utc(w["started_at"], "draft.started_at", current) \
                    if w.get("started_at") else bound
                if completed is not None and t_draft < completed:
                    raise Refuse("writer role started before the review job completed")
                if t_draft < t_vo:
                    raise Refuse("writer role started before the first review verdict")
                if t_draft > t_state_obs:
                    raise Refuse("writer role started after the observation that bound it")
    # Note fields are also checked against this round's recomputed values in
    # _check_writer_output_consistency AFTER the full writer verification.
    if vo["note_bytes"] != vo_note_bytes(vo):
        raise Refuse("prior review output note byte length differs")
    if vo["review_output_digest"] != "":
        raise Refuse("first review verdict must not carry a review output digest")


def vo_note_bytes(vo: dict) -> int:
    return len(vo["note"].encode("utf-8"))


def rp_job_id(g: GithubReturns) -> str:
    return g.review_proof["review_job_id"]


def rp_check_id(g: GithubReturns) -> str:
    return g.review_proof["review_check_id"]


def vo_final(obs: StageObservation) -> dict:
    raw = obs.review_output
    if type(raw) is dict:
        return raw
    if type(raw) in (bytes, str):
        out = parse_canonical(raw)
        if type(out) is dict:
            return out
    raise Refuse("prior review output is not a verdict object or bytes")


def stable_verdict_bytes(v: dict) -> bytes:
    """Canonical bytes of the phase-INDEPENDENT verdict projection.

    Canonical bytes avoid bool==int and list/tuple type confusion: `true` and
    `1` serialise differently, and both list and tuple serialise as JSON
    arrays.  No field outside ALLOWED_STAGE_DIFF is silently excused.
    """
    return canonical_bytes({k: x for k, x in v.items()
                            if k not in ALLOWED_STAGE_DIFF})


def _check_writer_output_consistency(vo: dict, payload: dict, current) -> None:
    """Compare the FIRST verdict with the fully recomputed writer output."""
    if stable_verdict_bytes(vo) != stable_verdict_bytes(payload):
        a = {k: x for k, x in vo.items() if k not in ALLOWED_STAGE_DIFF}
        b = {k: x for k, x in payload.items() if k not in ALLOWED_STAGE_DIFF}
        bad = [k for k in a
               if canonical_bytes(a[k]) != canonical_bytes(b.get(k))]
        raise Refuse("writer output disagrees with the first review verdict on "
                     + (bad[0] if bad else "stable projection"))
    # Different stages have different verified_at; only their ORDER is required.
    if not _utc(vo["verified_at"], "prior.verified_at") < current:
        raise Refuse("first review verdict must precede the writer verdict")
    if vo["review_output_digest"] != "":
        raise Refuse("first review verdict must not carry a review output digest")


def expected_review_output_digest(obs: StageObservation) -> str:
    if obs.stage != "writer":
        return ""
    a = obs.review_output_anchor
    return a.get("review_output_digest", "") if type(a) is dict else ""


def prior_review_observation_digest(obs: StageObservation, c: EarlyChallenge,
                                    hstage: str) -> str:
    """H of the first review observation; cannot be recomputed by writer."""
    return canonical_hash({
        "kind": "pc26-first-review-observation-v5",
        "challenge_digest": challenge_digest(c),
        "stage_digest": hstage,
        "review_result_digest": obs.review_result_digest,
        "first_verdict_digest": expected_review_output_digest(obs),
    })


def verify_approval(*, policy: Policy, facts: LiveFacts,
                    challenge: EarlyChallenge, pending: PendingEvidence,
                    commitments: Commitments, github: GithubReturns,
                    now: str, review_output=None,
                    review_output_anchor=None) -> ApprovalVerdict:
    """Verify THIS round's new approval; raise `Refuse` on any doubt."""
    for name, obj, kind in (
            ("policy", policy, Policy), ("facts", facts, LiveFacts),
            ("challenge", challenge, EarlyChallenge),
            ("pending", pending, PendingEvidence),
            ("commitments", commitments, Commitments),
            ("github", github, GithubReturns)):
        if type(obj) is not kind:
            raise Refuse(f"{name}: wrong trust slot / object type")
    if github.kind != "pc26-github-returns-v5" or github.phase not in PHASES:
        raise Refuse("unreviewed GitHub-returns object or verdict phase")
    if type(github.observation) is not dict \
            or type(github.review_proof) is not dict:
        raise Refuse("no stage observation or review appendix was supplied")
    if github.phase == "review" and (review_output is not None
                                     or review_output_anchor is not None):
        raise Refuse("review phase must not carry a prior review output")
    obs = _StageObservation(github.observation)
    if github.phase == "writer":
        # Independent writer-only entry: the FIRST real successful review
        # verdict and the trusted caller's separately fixed success anchor.
        if review_output is None or review_output_anchor is None:
            raise Refuse("writer is missing the first successful review output")
        obs = dataclasses_replace_obs(obs, review_output, review_output_anchor)

    hpolicy = _check_policy(policy)
    current = _utc(now, "now")
    hc, prior, start, expiry = _check_early(challenge, policy, hpolicy)
    if not start <= current < expiry:
        raise Refuse("clock is outside this challenge's short window")
    rp = _ReviewProof(github.review_proof)
    t_early = _utc(challenge.evidence_package["observed_at"], "early.observed_at")
    t_pending = _utc(pending.observed_at, "pending.observed_at")
    t_facts = _utc(facts.verified_at, "facts.verified_at")
    t_receipt = _utc(facts.publisher_receipt["observed_at"], "receipt.observed_at")
    t_proof = _utc(rp.observed_at, "proof.observed_at")
    t_obs = _utc(obs.observed_at, "observation.observed_at")
    observed = _utc(github.observed_at, "github.observed_at")
    # Real order, including preflight completion strictly before pending.
    if not start <= t_early <= t_pending <= t_facts <= t_receipt <= t_proof \
            <= t_obs <= observed <= current:
        raise Refuse("stage evidence timestamps are reversed or in the future")
    hstage = build_stage_digest(challenge, pending)
    if hstage != challenge.stage_digest or hstage != facts.stage_digest \
            or hstage != commitments.stage_digest:
        raise Refuse("ordered stage proofs differ from the sealed stage digest")
    hhidden = _hidden_settings_digest(facts, policy, hc, start, expiry)
    hpending = _check_pending(pending, policy, hc, start, expiry)
    if facts.pending_digest != hpending:
        raise Refuse("live facts do not bind this waiting-time snapshot")
    if facts.early_evidence != challenge.independent_evidence:
        raise Refuse("live facts do not bind the frozen early preflight bytes")
    _check_facts(facts, policy, hpolicy, hc, prior, start, expiry, hhidden)
    hruleset = _check_environment(github, policy)
    if hruleset != policy.ruleset_digest or hruleset != facts.ruleset_digest:
        raise Refuse("visible ruleset view differs from the reviewed version")
    review_id, review_check = rp.review_job_id, rp.review_check_id
    if pending.review_job_id != "" and (
            review_id, review_check) != (
            pending.review_job_id, pending.review_check_id):
        raise Refuse("appended review IDs differ from the frozen pending IDs")
    _check_stage_observation(obs, challenge, github, facts, pending, hpolicy,
                             hc, hstage, hruleset, policy, current)
    _check_run_and_jobs(github, policy, facts, challenge, github.phase,
                        current, review_id, review_check, obs)
    note, intent, is_new = _check_commitments(
        commitments, policy, facts, challenge, pending, hpolicy, hc,
        prior, hhidden, hpending, hstage, start, expiry, current)
    _digest(github.evidence_digest, "github.evidence_digest")
    if expiry > _utc(facts.carriers_expire_at, "carriers_expire_at"):
        raise Refuse("challenge outlives the earliest production carrier")
    ev = {
        "early": challenge.independent_evidence,
        "hidden-settings": hhidden,
        "live-facts": facts.evidence_digest,
        "pending": pending.evidence_digest,
        "publisher": commitments.evidence,
        "github-history": github.evidence_digest,
        "review-appendix": rp.review_result_digest,
        "stage-observation": obs.observation_digest,
    }
    if len(set(ev.values())) != len(ev):
        raise Refuse("independent evidence digests were mixed or reused")
    before = approval_records(github.before, "github.before")
    evg = _exact(github.evidence_package, _GITHUB_EVIDENCE_KEYS,
                 "github.evidence_package")
    if evg["source"] != "actions-read-history-snapshot-v5" \
            or evg["api_version"] != "2022-11-28" or evg["run_id"] != challenge.run_id \
            or evg["attempt"] != challenge.attempt \
            or evg["before_history_digest"] != canonical_hash(before) \
            or evg["observed_at"] != github.observed_at \
            or evg["phase"] != github.phase or evg["pages_complete"] is not True:
        raise Refuse("GitHub history evidence is bound to another view")
    if evg["attempt"] != str(github.run["run_attempt"]):
        raise Refuse("GitHub history evidence names a different attempt")
    if github.evidence_digest != canonical_hash(evg):
        raise Refuse("GitHub history evidence digest does not match its package")
    if canonical_bytes(before) != canonical_bytes(prior):
        raise Refuse("before-history differs from the preflight history")
    after = approval_records(github.after, "github.after")
    cb = Counter(canonical_bytes(r) for r in before)
    ca = Counter(canonical_bytes(r) for r in after)
    for k, n in cb.items():
        if ca[k] < n:
            raise Refuse("approval history disappeared or was withdrawn")
    delta = ca - cb
    if sum(delta.values()) != 1:
        raise Refuse("approval history must add exactly one new record")
    key = next(iter(delta))
    new = next(r for r in after if canonical_bytes(r) == key)
    if new["state"] != "approved":
        raise Refuse("the new review is a rejection or an unknown state")
    if new["comment"] != note:
        raise Refuse("short comment is absent or not exactly this round's note")
    if len(new["environments"]) != 1:
        raise Refuse("new approval is not for exactly one environment")
    env = new["environments"][0]
    if str(env["id"]) != policy.environment_id or env["name"] != policy.environment_name:
        raise Refuse("new approval is for another environment")
    _identity(new["user"], policy.reviewer, "new approval official user")
    if canonical_bytes(intent) != canonical_bytes(build_intent(
            policy, facts, challenge, commitments)):
        raise Refuse("round intent changed after approval")
    hproof = _check_review_proof(rp, challenge, pending, commitments, prior,
                                 new, policy, hc, hpending, hstage,
                                 start, expiry, current)
    # The external ReviewProof is NOT the successful review judgement output.
    if obs.review_result_digest != hproof:
        raise Refuse("writer must depend on the prior independent review result")
    if github.phase == "writer":
        if obs.stage != "writer":
            raise Refuse("writer phase needs a writer stage observation")
        if obs.previous_digest != prior_review_observation_digest(
                obs, challenge, hstage):
            raise Refuse("writer stage is not bound to the first review verdict")
    if github.phase == "review" and obs.stage != "review":
        raise Refuse("review phase needs a review stage observation")

    v = ApprovalVerdict(
        kind="pc26-approval-necessary-condition-v5",
        scope="necessary-condition-only", schema=SCHEMA,
        run_id=challenge.run_id, attempt=challenge.attempt, b=challenge.b,
        environment_id=policy.environment_id,
        preflight_job_id=challenge.preflight_job_id,
        preflight_check_id=challenge.preflight_check_id,
        review_job_id=review_id, review_check_id=review_check,
        nonce=challenge.nonce, started_at=challenge.started_at,
        expires_at=challenge.expires_at, verified_at=now,
        target=commitments.target, op=commitments.op,
        policy_digest=hpolicy, first_receipt_digest=commitments.first_receipt_digest,
        snapshot_digest=commitments.snapshot_digest,
        operations_digest=commitments.operations_digest,
        intent_digest=commitments.intent_digest,
        prior_history_digest=challenge.prior_history_digest,
        approval_digest=canonical_hash(new),
        early_evidence=challenge.independent_evidence,
        review_proof_digest=hproof,
        note=note, note_bytes=len(note.encode("utf-8")), requires=REQUIRES,
        phase=github.phase, stage_digest=hstage,
        observation_digest=obs.observation_digest,
        review_output_digest=expected_review_output_digest(obs),
        verdict_digest="",
    )
    payload = {k: getattr(v, k) for k in v.__dataclass_fields__
               if k != "verdict_digest"}
    if github.phase == "writer":
        _check_writer_output_consistency(
            vo_final(obs), payload, current)
    return ApprovalVerdict(**{**payload,
                              "verdict_digest": canonical_hash(payload)})
