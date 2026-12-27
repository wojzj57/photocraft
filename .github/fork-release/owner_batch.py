#!/usr/bin/env python3
"""Offline owner-approval / first-batch approval-to-write integration (#26).

Version ``pc26-owner-batch-v2``.  OFFLINE ONLY; no real write is authorised.
The ONE modifying-request path is the existing reviewed chain:

    rehearse_api.rehearsal(fixture=..., approval_gate=..., observer=...,
                           with_offline_authorization=True, store=...)
      -> fr.draft_plan / fr.apply_draft_plan(dry_run=False)
      -> ga.WriteTransport / ga.WriteAuthorization.check_authorization
      -> ga.Client.build/_send/json_call
      -> offline_simulator.Fixture.sender -> _api/_create/_upload

``run_attempt`` delegates to that chain.  The old ``SimulatedLedger`` and the
in-memory ``AttemptLedger`` are kept ONLY as historical read-only regression
fixtures; they are never an execution path in v2.  No socket, CLI, credential
or real sender is constructed by this module; the rehearsal's own
``urllib_sender`` guard and the simulator's own write gate stay in force.

The #26 decision: GitHub Actions creates the draft and uploads the
attachments, the fixed original owner approves by hand, and the owner may both
initiate and approve.  The FIRST attempt approves ONCE for one explicit create
request plus the whole ordered 29-asset batch.  A retry/recovery is a NEW
attempt and needs a NEW human approval.  This module develops and verifies
that flow offline; choosing it authorises no real write.

The independent caller holds, BEFORE any write: the frozen first-source record
(``fr.FrozenUpstream`` + receipt/plan digests), the exact intent and ordered
29 payload from ``fr.draft_plan``, and the FIRST successful review judgement
(``approval.ApprovalVerdict``) plus its ``IndependentAnchor``.  The writer
re-verifies and compares them at the real approval gate; it CANNOT rebuild a
trusted anchor from inputs that are still awaiting verification.  A missing or
replaced anchor, a changed source or manifest, or a first step that did not
succeed all stop the FIRST modifying request.

One-time consumption is guaranteed by an ``ExternalAttemptStore`` shared by
independent executor instances (exclusive file creation, ``os.open(..., O_CREAT
| O_EXCL)``), implementing the reviewed ``ga.AttemptStore`` contract.  A fresh
object with a new empty dict cannot reset it.  Local exclusive creation is
proven offline; cloud durable exclusion is NOT proven.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import approval as ap
import fork_release as fr
import github_api as ga
import offline_simulator as sim
import receipt as rc
import rehearse_api as ra

SCHEMA = "pc26-owner-batch-v2"
OLD_SCHEMA = "pc26-owner-batch-v1"
ZERO = "0" * 64


class Refuse(Exception):
    """Fail closed: no modifying request is allowed after this."""


# ---------------------------------------------------------------------------
# Canonical helpers (same strict canonical shape as approval.py)
# ---------------------------------------------------------------------------
def canon(value) -> bytes:
    return ap.canonical_bytes(value)


def h(value) -> str:
    return ap.canonical_hash(value)


def _dec(v, name: str) -> str:
    return ap._dec(v, name)


def _digest(v, name: str) -> str:
    return ap._digest(v, name)


def _utc(v, name: str) -> datetime:
    return ap._utc(v, name)


def _hex(v, name: str, digits: int) -> str:
    return ap._hex(v, name, digits)


def _identity(obj, expected, name: str):
    return ap._identity(obj, expected, name)


def _exact(obj, keys, name: str):
    return ap._exact(obj, keys, name)


# ---------------------------------------------------------------------------
# Independently frozen owner identity and reviewed static policy
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class OwnerIdentity:
    """The ONE fixed human owner; never selected by an event input."""
    login: str
    id: str
    type: str

    def as_mapping(self) -> dict:
        return {"login": self.login, "id": self.id, "type": self.type}


@dataclass(frozen=True)
class OwnerPolicy:
    """Offline reviewed static configuration.  No enabled/test/dry_run field."""
    kind: str
    schema: str
    owner: OwnerIdentity
    repository: str
    repository_id: str
    version: str
    tag: str
    source_sha: str
    tree_sha: str
    run_id: str
    inventory_id: str
    manifest_digest: str              # H(ordered 29-name matrix)
    create_body: dict                 # the exact reviewed create request
    minimum_permissions: tuple        # declared, not granted here
    publish: int

    def identity(self) -> dict:
        return {"login": self.owner.login, "id": self.owner.id,
                "type": self.owner.type}

    def object(self) -> dict:
        return {"kind": self.kind, "schema": self.schema,
                "owner": self.owner.as_mapping(),
                "repository": self.repository,
                "repository_id": self.repository_id,
                "version": self.version, "tag": self.tag,
                "source_sha": self.source_sha, "tree_sha": self.tree_sha,
                "run_id": self.run_id, "inventory_id": self.inventory_id,
                "manifest_digest": self.manifest_digest,
                "create_body": dict(self.create_body),
                "minimum_permissions": list(self.minimum_permissions),
                "publish": self.publish}

    def digest(self) -> str:
        return h(self.object())


def check_owner_policy(p: OwnerPolicy) -> str:
    """Fail closed on a malformed or unreviewable static policy."""
    if type(p) is not OwnerPolicy or p.kind != "pc26-owner-batch-policy-v2" \
            or p.schema != SCHEMA:
        raise Refuse("unreviewed owner-batch policy object")
    if type(p.owner) is not OwnerIdentity or p.owner.type != "User":
        raise Refuse("owner must be one fixed official User identity")
    ap._str(p.owner.login, "owner.login")
    _dec(p.owner.id, "owner.id")
    ap._str(p.repository, "repository")
    _dec(p.repository_id, "repository_id")
    fr._check_version(p.version)
    if p.tag != "v" + p.version:
        raise Refuse("tag does not match the frozen version")
    _hex(p.source_sha, "source_sha", 40)
    _hex(p.tree_sha, "tree_sha", 40)
    _dec(p.run_id, "run_id")
    _dec(p.inventory_id, "inventory_id")
    _digest(p.manifest_digest, "manifest_digest")
    _exact(p.create_body, ap._CREATE_BODY_KEYS, "create_body")
    cb = p.create_body
    if cb["tag_name"] != p.tag or cb["draft"] is not True \
            or cb["target_commitish"] != p.source_sha \
            or type(cb["body"]) is not str or type(cb["prerelease"]) is not bool \
            or type(cb["name"]) is not str:
        raise Refuse("create body differs from the frozen release identity")
    if type(p.minimum_permissions) is not tuple or not p.minimum_permissions \
            or any(type(x) is not str or not x for x in p.minimum_permissions):
        raise Refuse("no reviewed minimum permission declaration")
    if p.publish != 0:
        raise Refuse("publication is out of scope")
    return p.digest()


# ---------------------------------------------------------------------------
# The real reviewed 29-name matrix, built from fork_release only
# ---------------------------------------------------------------------------
def reviewed_manifest(version: str) -> tuple:
    """The exact ordered 29 reviewed asset names, global sums last."""
    fr._check_version(version)
    names = tuple(fr.expected_asset_names(version))
    if len(names) != 29 or len(set(names)) != 29 \
            or fr.SHA256SUMS_NAME not in names:
        raise Refuse("reviewed asset matrix is not the exact 29-name set")
    order = tuple(sorted(set(names) - {fr.SHA256SUMS_NAME})
                  + [fr.SHA256SUMS_NAME])
    if tuple(sorted(names)) != tuple(sorted(order)) or order[-1] != fr.SHA256SUMS_NAME:
        raise Refuse("reviewed asset matrix order is inconsistent")
    if not any("lite" in n for n in names):
        raise Refuse("Lite is missing from the reviewed matrix")
    for n in names:
        if not fr.SAFE_NAME_RE.fullmatch(n):
            raise Refuse("reviewed asset matrix has an illegal name")
    return order


def manifest_digest(order: tuple) -> str:
    return h(list(order))


def batch_fingerprints(order: tuple, contents: dict) -> tuple:
    """Ordered (name, size, sha256) rows from ALREADY verified local bytes.

    ``contents`` is a synthetic offline byte map for the 28 hashed files only;
    the 29th is recomputed from those fingerprints by the reviewed helper.
    No downloaded or executed content is ever involved.
    """
    if type(order) is not tuple or len(order) != 29 or type(contents) is not dict:
        raise Refuse("batch is not the ordered 29-name matrix")
    hashes = {}
    rows = []
    for i, name in enumerate(order[:-1]):
        if name not in contents or type(contents[name]) not in (bytes, bytearray):
            raise Refuse("missing or non-bytes offline asset content")
        blob = bytes(contents[name])
        if not blob:
            raise Refuse("zero-byte offline asset content")
        sha = hashlib.sha256(blob).hexdigest()
        hashes[name] = sha
        rows.append({"order": i, "name": name, "size": len(blob),
                     "sha256": sha})
    if set(hashes) != set(order[:-1]):
        raise Refuse("offline content does not cover the 28 hashed files")
    sums = fr.sums_from_fingerprints(hashes)
    rows.append({"order": 28, "name": fr.SHA256SUMS_NAME,
                 "size": len(sums), "sha256": hashlib.sha256(sums).hexdigest()})
    return tuple(rows)


def batch_digest(rows: tuple) -> str:
    if type(rows) is not tuple or len(rows) != 29:
        raise Refuse("batch digest needs exactly 29 ordered rows")
    for i, row in enumerate(rows):
        _exact(row, ("order", "name", "size", "sha256"), f"batch[{i}]")
        if type(row["order"]) is not int or row["order"] != i \
                or type(row["size"]) is not int or row["size"] <= 0:
            raise Refuse("batch row has a wrong order or size")
        _digest(row["sha256"], f"batch[{i}].sha256")
    return h([dict(x) for x in rows])


# ---------------------------------------------------------------------------
# Approval preview: what the human sees and binds BEFORE approving
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ApprovalPreview:
    """Immutable display + digest binding shown before the human approval."""
    kind: str
    schema: str
    policy_digest: str
    owner: dict
    repository: str
    repository_id: str
    version: str
    tag: str
    source_sha: str
    tree_sha: str
    run_id: str
    attempt: str
    inventory_id: str
    create_request: dict
    create_request_digest: str
    manifest: tuple                  # complete ordered 29 names
    manifest_digest: str
    batch: tuple                     # complete ordered 29 rows with sizes/sha
    batch_digest: str
    source_digest: str
    note: str                        # deterministic short binding note

    def object(self) -> dict:
        return {"kind": self.kind, "schema": self.schema,
                "policy_digest": self.policy_digest, "owner": dict(self.owner),
                "repository": self.repository,
                "repository_id": self.repository_id, "version": self.version,
                "tag": self.tag, "source_sha": self.source_sha,
                "tree_sha": self.tree_sha, "run_id": self.run_id,
                "attempt": self.attempt, "inventory_id": self.inventory_id,
                "create_request_digest": self.create_request_digest,
                "manifest_digest": self.manifest_digest,
                "batch_digest": self.batch_digest,
                "source_digest": self.source_digest,
                "batch": [dict(x) for x in self.batch]}

    def digest(self) -> str:
        return h(self.object())

    def display(self) -> str:
        """Plain-text preview: everything bound before the manual approval."""
        lines = [
            "pc26-owner-batch-v2 offline approval preview (LOCAL SIMULATION)",
            "owner=%s id=%s type=%s" % (self.owner["login"], self.owner["id"],
                                        self.owner["type"]),
            "repository=%s id=%s version=%s tag=%s" % (
                self.repository, self.repository_id, self.version, self.tag),
            "source=%s tree=%s run=%s attempt=%s inventory=%s" % (
                self.source_sha, self.tree_sha, self.run_id, self.attempt,
                self.inventory_id),
            "H(policy)=%s" % self.policy_digest,
            "H(create-request)=%s" % self.create_request_digest,
            "H(source)=%s" % self.source_digest,
            "H(manifest)=%s" % self.manifest_digest,
            "H(batch)=%s" % self.batch_digest,
            "create request: tag_name=%s name=%s draft=%s prerelease=%s "
            "target_commitish=%s body-bytes=%d" % (
                self.create_request["tag_name"], self.create_request["name"],
                self.create_request["draft"], self.create_request["prerelease"],
                self.create_request["target_commitish"],
                len(self.create_request["body"].encode("utf-8"))),
            "ordered 29 items (Lite included, SHA256SUMS.txt last):",
        ]
        lines += ["  %02d %s size=%d sha256=%s" % (
            row["order"], row["name"], row["size"], row["sha256"])
            for row in self.batch]
        lines += ["H(preview)=%s" % self.digest(), "note=%s" % self.note]
        return "\n".join(lines)


def build_create_payload(frozen_upstream, source, plan: dict) -> dict:
    """The COMPLETE create POST payload, from the reviewed pure constructions.

    Uses the SAME ``ga._body`` and ``fr.frozen_upstream_mapping`` that
    ``ga.WriteTransport._create`` uses, with the unique ``body-flag`` taken
    from the REAL ``fr.draft_plan`` create intent.  ``name`` follows the
    product's ``upstream.name or source.tag`` fallback (a legal empty name
    falls back to the tag).  No draft ID is pre-made, and no test double or
    local display string stands in for any field.
    """
    if type(frozen_upstream) is not fr.FrozenUpstream:
        raise Refuse("no independently sealed frozen upstream record")
    if type(plan) is not dict or plan.get("outcome") != "create" \
            or not plan.get("writes") or plan["writes"][0]["kind"] != "create-draft":
        raise Refuse("cannot seal a create payload without a real create plan")
    intent = plan["writes"][0]
    flag = intent.get("body-flag")
    if type(flag) is not str or flag.count(fr.MARKER_PREFIX) != 1:
        raise Refuse("create intent has no unique draft marker")
    upstream = fr.frozen_upstream_mapping(frozen_upstream)
    body = ga._body(source, upstream, flag)
    return {"tag_name": source.tag,
            "target_commitish": source.source_sha,
            "draft": True, "prerelease": source.prerelease,
            "name": upstream.get("name") or source.tag,
            "body": body}


def create_payload_digest(payload: dict) -> str:
    """Canonical digest of the FULL create payload (all six real fields)."""
    _exact(payload, ap._CREATE_BODY_KEYS, "create_payload")
    canon(payload)
    return h(payload)


def build_preview(policy: OwnerPolicy, *, attempt: str, order: tuple,
                  rows: tuple, source_digest: str,
                  create_payload: dict | None = None) -> ApprovalPreview:
    """Bind repository/version/source/run/attempt, create request, full 29."""
    hp = check_owner_policy(policy)
    _dec(attempt, "attempt")
    if int(attempt) < 1 or int(attempt) > 20:
        raise Refuse("attempt is outside the bounded offline range")
    if tuple(order) != reviewed_manifest(policy.version):
        raise Refuse("preview manifest is not the reviewed 29-name matrix")
    hm = manifest_digest(order)
    if hm != policy.manifest_digest:
        raise Refuse("manifest digest differs from the frozen policy")
    hb = batch_digest(rows)
    if tuple(x["name"] for x in rows) != order:
        raise Refuse("batch rows are not in the reviewed order")
    if create_payload is None:
        raise Refuse("no independently sealed full create payload")
    cb = _exact(create_payload, ap._CREATE_BODY_KEYS, "create_payload")
    canon(cb)
    if source_digest == ZERO:
        raise Refuse("no independently sealed frozen first-source record")
    _digest(source_digest, "source_digest")
    hs = frozen_source_digest(policy, source_digest)
    note = " ".join((SCHEMA, policy.owner.login, policy.run_id, attempt,
                     policy.inventory_id, hp, h(cb), hm, hb, source_digest, hs))
    for t in note.split(" "):
        if type(t) is not str or not ap.TOKEN_RE.fullmatch(t):
            raise Refuse("preview note has an unsafe token")
    return ApprovalPreview(
        kind="pc26-owner-batch-preview-v2", schema=SCHEMA, policy_digest=hp,
        owner=policy.identity(), repository=policy.repository,
        repository_id=policy.repository_id, version=policy.version,
        tag=policy.tag, source_sha=policy.source_sha, tree_sha=policy.tree_sha,
        run_id=policy.run_id, attempt=attempt,
        inventory_id=policy.inventory_id, create_request=dict(cb),
        create_request_digest=h(cb), manifest=order, manifest_digest=hm,
        batch=rows, batch_digest=hb, source_digest=source_digest, note=note)


def frozen_source_digest(policy: OwnerPolicy, source_digest: str = "") -> str:
    """Recompute the frozen first-source record digest for a drift check.

    This is a CONSISTENCY CHECK on an externally sealed head, NOT the source
    of that head.  The independent caller supplies ``source_digest`` from the
    frozen upstream / receipt / plan evidence; the writer cannot invent it.
    """
    return h({"source": "pc26-owner-batch-frozen-source-v2",
              "repository": policy.repository,
              "repository_id": policy.repository_id, "version": policy.version,
              "tag": policy.tag, "source_sha": policy.source_sha,
              "tree_sha": policy.tree_sha, "run_id": policy.run_id,
              "inventory_id": policy.inventory_id,
              "previous_head": source_digest})


# ---------------------------------------------------------------------------
# The human approval and the independent first-verdict anchor
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class BatchApproval:
    """ONE manual approval by the fixed owner for ONE attempt."""
    kind: str
    schema: str
    owner: dict
    run_id: str
    attempt: str
    preview_digest: str
    note_digest: str
    approved_at: str
    initiator: dict                  # who STARTED the attempt (may be owner)

    def object(self) -> dict:
        return {"kind": self.kind, "schema": self.schema,
                "owner": dict(self.owner), "run_id": self.run_id,
                "attempt": self.attempt,
                "preview_digest": self.preview_digest,
                "note_digest": self.note_digest,
                "approved_at": self.approved_at,
                "initiator": dict(self.initiator)}

    def digest(self) -> str:
        return h(self.object())


def record_human_approval(preview: ApprovalPreview, *, actor: dict,
                          initiator: dict, note: str, now: str,
                          policy: OwnerPolicy) -> BatchApproval:
    """Record an ACTUAL approval, separate from the initiation behaviour.

    ``initiator`` is recorded as an observed fact and is NOT the authority.
    The fixed owner may initiate and approve (the #26 decision), but a general
    ``self_review=True`` switch for someone else does not exist here.
    """
    if type(preview) is not ApprovalPreview:
        raise Refuse("no immutable approval preview was supplied")
    hp = check_owner_policy(policy)
    if preview.policy_digest != hp or preview.owner != policy.identity():
        raise Refuse("approval preview is bound to another policy or owner")
    _identity(actor, policy.owner.as_mapping(), "actual approval actor")
    if type(initiator) is not dict:
        raise Refuse("initiator is not an observed official identity")
    _identity(initiator, None, "initiator")
    if type(note) is not str or note != preview.note:
        raise Refuse("approval note does not equal the previewed short note")
    _utc(now, "approved_at")
    if type(actor) is not dict or actor["type"] != "User" \
            or actor["login"] != policy.owner.login \
            or str(actor["id"]) != policy.owner.id:
        raise Refuse("only the independently fixed owner may approve")
    return BatchApproval(
        kind="pc26-owner-batch-approval-v2", schema=SCHEMA,
        owner=policy.identity(), run_id=preview.run_id,
        attempt=preview.attempt, preview_digest=preview.digest(),
        note_digest=h(note), approved_at=now,
        initiator={"login": initiator["login"], "id": str(initiator["id"]),
                   "type": initiator["type"]})


@dataclass(frozen=True)
class IndependentAnchor:
    """Caller-sealed anchor from the FIRST real successful review verdict.

    It is an EXTERNAL trust input, never recomputed from this simulation's own
    fields.  A self-consistent anchor invented by the writer is refused.
    """
    source: str
    run_id: str
    attempt: str
    phase: str
    verdict_digest: str
    scope: str

    def digest(self) -> str:
        return h({"source": self.source, "run_id": self.run_id,
                  "attempt": self.attempt, "phase": self.phase,
                  "verdict_digest": self.verdict_digest,
                  "scope": self.scope})


def seal_independent_anchor(verdict) -> IndependentAnchor:
    """Seal ONE anchor from the actual first review judgement output."""
    if type(verdict) is not ap.ApprovalVerdict \
            or verdict.scope != "necessary-condition-only" \
            or tuple(verdict.requires) != ap.REQUIRES \
            or verdict.phase != "review":
        raise Refuse("no first successful review verdict to seal")
    _dec(verdict.run_id, "anchor.run_id")
    _dec(verdict.attempt, "anchor.attempt")
    _digest(verdict.verdict_digest, "anchor.verdict_digest")
    return IndependentAnchor(
        source="trusted-caller-first-review-anchor-v2",
        run_id=verdict.run_id, attempt=verdict.attempt, phase=verdict.phase,
        verdict_digest=verdict.verdict_digest, scope=verdict.scope)


def verify_owner_decision(*, policy: OwnerPolicy, batch_approval: BatchApproval,
                          preview: ApprovalPreview, trust) -> object:
    """Consume the existing pure approval judgement as a necessary condition.

    ``trust`` is the caller's independently verified trust-slot mapping for
    ``approval.verify_approval``.  Nothing is fabricated here; a replayable
    pure judgement never consumes the lease or performs a write.
    """
    hp = check_owner_policy(policy)
    if hp != preview.policy_digest \
            or batch_approval.preview_digest != preview.digest() \
            or batch_approval.note_digest != h(preview.note):
        raise Refuse("owner approval does not match the previewed round")
    if dict(batch_approval.owner) != policy.owner.as_mapping():
        raise Refuse("owner approval is bound to another identity")
    if trust is None:
        raise Refuse("no independently verified approval trust slots")
    verdict = ap.verify_approval(**dict(trust))
    if verdict.scope != "necessary-condition-only" \
            or tuple(verdict.requires) != ap.REQUIRES:
        raise Refuse("pure approval verdict does not bind this round")
    return verdict


def check_rerun_order(approvals: dict, new: BatchApproval,
                      leases: ExternalAttemptStore) -> None:
    """Real UTC order: one NEW approval AFTER settled earlier attempts.

    Restores the reviewed v1 precondition against the v2 EXTERNAL shared
    attempt record: every earlier attempt must have reached a settled lease
    state before a new attempt may be approved.  ``leases`` is a real
    ``ExternalAttemptStore`` (or a compatible object with ``state``), never a
    fresh in-memory dict, so a new executor instance cannot reset it.
    """
    _utc(new.approved_at, "new approval time")
    for attempt, old in approvals.items():
        if attempt == new.attempt:
            raise Refuse("one attempt cannot get a second approval")
        if _utc(new.approved_at, "new approval time") <= _utc(
                old.approved_at, "earlier approval time"):
            raise Refuse("new approval predates an earlier attempt's approval")
        state = leases.state(old.run_id, attempt)
        # A lost create response leaves the lease deliberately UNRESOLVED so
        # a later approval cannot blindly recreate; that is not "unsettled"
        # in the timing sense.  The shared create intent blocks the POST.
        if state not in ("settled",) and not (
                state == "approved" and leases.unresolved_create(old.run_id)):
            raise Refuse("an earlier attempt has not settled")


# ---------------------------------------------------------------------------
# v2: external, cross-instance, atomic one-time attempt record
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExternalAttemptStore(ga.AttemptStore):
    """`ga.AttemptStore` contract backed by EXCLUSIVE file creation.

    One ``<R>/<J>.json`` record per attempt, shared by all executor instances
    that are given the same directory.  ``os.open(..., O_CREAT | O_EXCL)`` is
    the local atomic exclusion primitive; no in-memory dict can grant a lease.
    ``persistent=True`` lets the same store gate ``ga.WriteTransport._create``
    directly, so the trusted writer and this approval gate share ONE record.

    LOCAL PROOF ONLY: this is a temporary offline directory, not cloud durable
    storage.  Cross-host/process-cloud exclusion remains unverified.
    """
    root: Path = Path("unused")
    persistent: bool = True
    lease_dir: str = "owner-leases"
    # Set ONLY by OwnerBatchFlow from the caller's current approval; the
    # immutable production batch B is never used as J.
    current_authorization_attempt: str = ""

    @property
    def lease_root(self) -> Path:
        return self.root / self.lease_dir

    def _path(self, record: dict) -> Path:
        """One lease per (production run R, AUTHORIZATION attempt J).

        ``ga.WriteTransport._create`` calls confirm() with the reviewed
        ``_attempt_record`` whose "B" is the IMMUTABLE production batch (=1),
        NOT this round's authorization attempt J.  The owner gate's J is
        carried separately by ``current_authorization_attempt``; a fresh
        executor sets it from the caller's approval, never from B.  A J=2
        approval can therefore never claim the B=1 lease, and vice versa.
        """
        run = _dec(str(record.get("R", "")), "lease.R")
        raw = record.get("attempt")
        if raw in (None, ""):
            raw = record.get("J")
        if raw in (None, ""):
            raw = self.current_authorization_attempt
        if raw in (None, ""):
            raise Refuse("lease.attempt: no authorization attempt was bound")
        attempt = _dec(str(raw), "lease.attempt")
        self.lease_root.mkdir(parents=True, exist_ok=True)
        return self.lease_root / (run + "-" + attempt + ".json")

    def confirm(self, record: dict) -> dict:
        """The reviewed `AttemptStore.confirm`: persist ONE create attempt.

        ``ga.WriteTransport._create`` calls this with its exact
        ``_attempt_record(s, marker)`` dict.  If this flow has NOT sealed the
        owner approval for this attempt, exclusive claim fails and NO create
        POST is sent.  The approval digest is bound into the same record.
        """
        claim = self.read(record)
        if claim is None or not claim.get("approval-digest") \
                or claim.get("state") not in ("approved", "settled"):
            raise ga.ApiRefuse("create attempt has no sealed owner approval lease")
        # The writer's _attempt_record must belong to the SAME (R, J) as the
        # sealed approval lease; B is the immutable production batch and is
        # deliberately NOT compared to J.
        if str(claim.get("R", "")) != str(record.get("R", "")) \
                or str(claim.get("attempt", "")) != \
                str(self.current_authorization_attempt):
            raise ga.ApiRefuse("create attempt lease is for another attempt")
        # A08: the create intent is SHARED across every J of this production
        # batch.  Once a create POST was sent with an unknown result, no
        # later approved attempt may send another create; only a proven,
        # confirmed draft ID may continue with uploads.
        if claim.get("create-attempted") is True:
            raise ga.ApiRefuse("unresolved create intent: never resend create")
        for other in self.lease_root.glob("*.json"):
            rec = json.loads(other.read_text(encoding="utf-8"))
            if rec.get("R") == str(record.get("R", "")) \
                    and rec.get("create-attempted") is True:
                raise ga.ApiRefuse("unresolved create intent: never resend create")
        cur = dict(claim, **{"create-attempted": True})
        tmp = self._path(claim).with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._path(claim))
        return {**record, "create-attempted": True}

    def complete(self, record: dict, result: dict) -> None:
        """Mark the exclusive lease settled; never delete it."""
        p = self._path(record)
        cur = self.read(record)
        if cur is None:
            raise Refuse("cannot complete an unclaimed attempt")
        cur["state"] = "settled"
        cur["result"] = {"draft-id": str(result.get("draft-id", "")),
                         "status": result.get("status", "")}
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)

    # -- owner-approval lease (atomic) -------------------------------------
    def claim(self, run_id: str, attempt: str, approval_digest: str,
              preview_digest: str, anchor_digest: str,
              batch_digest: str = "") -> dict:
        """ATOMIC one-time consumption; only ONE instance can win."""
        _dec(run_id, "run_id")
        _dec(attempt, "attempt")
        _digest(approval_digest, "approval_digest")
        _digest(preview_digest, "preview_digest")
        _digest(anchor_digest, "anchor_digest")
        rec = {"R": run_id, "attempt": attempt,
               "approval-digest": approval_digest,
               "preview-digest": preview_digest,
               "anchor-digest": anchor_digest,
               "batch-digest": batch_digest or "", "state": "approved",
               "result": None}
        p = self._path(rec)
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise Refuse("one-time approval lease already consumed externally")
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(rec, fp, sort_keys=True)
            fp.flush()
            os.fsync(fp.fileno())
        return rec

    def read(self, record: dict) -> dict | None:
        p = self._path(record)
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def state(self, run_id: str, attempt: str) -> str:
        return (self.read({"R": run_id, "attempt": attempt}) or {}).get(
            "state", "new")

    def unresolved_create(self, run_id: str) -> bool:
        """A create POST was sent with an unknown result in ANY attempt J."""
        for p in self.lease_root.glob("*.json"):
            rec = json.loads(p.read_text(encoding="utf-8"))
            if rec.get("R") == str(run_id) \
                    and rec.get("create-attempted") is True:
                return True
        return False

    def bind_authorization_attempt(self, attempt: str) -> None:
        """Bind THIS round's J for confirm(), never the immutable batch B."""
        object.__setattr__(self, "current_authorization_attempt",
                           _dec(attempt, "authorization attempt"))

    def settle_read_error(self, run_id: str, attempt: str,
                          report: dict) -> None:
        """A chain that stopped on a READ error before the gate is settled.

        The rehearsal report proves zero modifying requests; a NEW approval
        may then start the next J.  This NEVER applies to an unknown create
        result (a POST was sent), which keeps its unresolved create intent.
        """
        if report.get("modifying-requests") or report.get(
                "offline-modifying-requests") or not report.get("read-errors"):
            raise Refuse("cannot settle an attempt without a real read error")
        body = {"R": run_id, "attempt": attempt,
                "approval-digest": "", "preview-digest": "",
                "anchor-digest": "", "batch-digest": "",
                "state": "settled", "result": {"status": "read-error-zero-write"},
                "create-attempted": False}
        p = self._path(body)
        if p.is_file():
            return
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(body, fp, sort_keys=True)
            fp.flush()
            os.fsync(fp.fileno())


# ---------------------------------------------------------------------------
# Historical v1 read-only regression fixtures (NOT an execution path)
# ---------------------------------------------------------------------------
@dataclass
class AttemptLedger:
    """v1 in-memory lease, retained ONLY for historical behaviour tests."""
    states: dict = field(default_factory=dict)

    def key(self, run_id: str, attempt: str) -> str:
        return run_id + "/" + attempt

    def consume(self, run_id: str, attempt: str) -> str:
        k = self.key(run_id, attempt)
        if self.states.get(k, "new") != "new":
            raise Refuse("this attempt's one-time lease was already consumed")
        self.states[k] = "in-progress"
        return k

    def finish(self, run_id: str, attempt: str, outcome: str) -> None:
        k = self.key(run_id, attempt)
        if self.states.get(k) != "in-progress":
            raise Refuse("cannot finish an unconsumed attempt")
        self.states[k] = outcome


@dataclass
class SimulatedLedger:
    """v1 local ledger, retained ONLY for historical behaviour tests."""
    releases: list = field(default_factory=list)
    assets: list = field(default_factory=list)
    next_id: int = 90000000001
    create_unknown: bool = False
    fail_at: str = ""
    owner_policy: object = None
    writes: list = field(default_factory=list)

    def create(self, request: dict) -> dict:
        if self.releases:
            raise Refuse("a draft already exists: never recreate")
        did = str(self.next_id)
        self.next_id += 1
        row = {"id": did, "tag_name": request["tag_name"], "draft": True,
               "prerelease": request["prerelease"], "name": request["name"],
               "body": request["body"],
               "target_commitish": request["target_commitish"],
               "author": {"login": fr.DRAFT_AUTHOR, "id": fr.DRAFT_AUTHOR_ID,
                          "type": fr.DRAFT_AUTHOR_TYPE},
               "repository": self.owner_policy.repository}
        self.releases.append(row)
        self.writes.append({"kind": "create-draft", "release-id": did})
        if self.create_unknown:
            raise Refuse("create result unknown: response lost or 502; stop")
        return dict(row)

    def read_back(self, did: str) -> dict:
        rows = [r for r in self.releases if str(r["id"]) == str(did)]
        if len(rows) != 1:
            raise Refuse("read-back: draft is absent or ambiguous")
        return dict(rows[0])

    def asset_rows(self, did: str) -> list:
        return [dict(a) for a in self.assets
                if str(a.get("release-id")) == str(did)]

    def upload(self, did: str, row: dict, contents: dict) -> dict:
        _dec(did, "release-id")
        name = row["name"]
        own = self.asset_rows(did)
        if any(a["name"] == name for a in own):
            raise Refuse("asset already present: no overwrite")
        if name not in contents or type(contents[name]) not in (bytes, bytearray):
            raise Refuse("no offline bytes for the approved asset")
        blob = bytes(contents[name])
        sha = hashlib.sha256(blob).hexdigest()
        if sha != row["sha256"] or len(blob) != row["size"]:
            raise Refuse("uploaded bytes differ from the approved fingerprint")
        aid = str(self.next_id)
        self.next_id += 1
        a = {"id": aid, "name": name, "size": len(blob),
             "digest": "sha256:" + sha, "state": "uploaded",
             "release-id": str(did), "uploader": fr.DRAFT_AUTHOR}
        self.assets.append(a)
        self.writes.append({"kind": "upload", "name": name,
                            "release-id": str(did), "asset-id": aid,
                            "size": a["size"], "digest": a["digest"]})
        if name == self.fail_at:
            raise Refuse("upload result unknown: simulated partial failure")
        back = [x for x in self.asset_rows(did) if x["id"] == aid]
        if len(back) != 1 or back[0]["name"] != name \
                or back[0]["digest"] != "sha256:" + sha \
                or back[0]["size"] != len(blob) \
                or back[0]["state"] != "uploaded" \
                or back[0]["uploader"] != fr.DRAFT_AUTHOR:
            raise Refuse("upload read-back differs from the response")
        return dict(back[0])


@dataclass(frozen=True)
class AttemptResult:
    outcome: str
    attempt: str
    writes: tuple                    # real CallLog modifying requests
    journal: tuple
    reason: str
    draft_id: str
    preview_digest: str
    report: dict

    def object(self) -> dict:
        return {"outcome": self.outcome, "attempt": self.attempt,
                "writes": [dict(x) for x in self.writes],
                "journal": list(self.journal), "reason": self.reason,
                "draft_id": self.draft_id,
                "preview_digest": self.preview_digest,
                "report": self.report}


# ---------------------------------------------------------------------------
# v2 end-to-end offline integration
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CallerEvidence:
    """Independent caller's ALREADY reviewed inputs; never rebuilt by writer.

    ``batch_digest`` seals the COMPLETE ordered 29-row payload (name, size and
    sha256 of each asset, global sums last) computed by the caller from the
    real ``fr.build_inventory`` result, BEFORE any approval.  It is the
    binding between what the owner saw and what the real chain may POST.
    """
    frozen_upstream: fr.FrozenUpstream
    receipt_digest: str
    plan_digest: str
    batch_digest: str
    batch_rows: tuple
    create_payload: dict
    create_payload_digest: str
    anchor: IndependentAnchor
    first_verdict: object            # real approval.ApprovalVerdict
    trust_slots: dict                # real ap.verify_approval trust slots
    source_digest: str               # sealed first-source head
    note: str                        # pc26-v5 approval short note

    def digest(self) -> str:
        return h({"source": "pc26-owner-batch-caller-evidence-v3",
                  "frozen_upstream": self.frozen_upstream.as_mapping(),
                  "receipt_digest": self.receipt_digest,
                  "plan_digest": self.plan_digest,
                  "batch_digest": self.batch_digest,
                  "create_payload_digest": self.create_payload_digest,
                  "anchor_digest": self.anchor.digest(),
                  "first_verdict_digest": self.first_verdict.verdict_digest,
                  "source_digest": self.source_digest,
                  "note": self.note})


def seal_ordered_batch(expected: dict, order: tuple) -> tuple:
    """The caller's FULL ordered 29-row payload from REAL reviewed bytes.

    ``expected`` is the ``fr.build_inventory`` asset byte map; ``order`` is
    the reviewed upload order.  No synthetic constant byte map is used, and
    no input awaiting verification is re-sealed by the writer.
    """
    if type(expected) is not dict or set(expected) != set(order) \
            or len(order) != 29 or order[-1] != fr.SHA256SUMS_NAME:
        raise Refuse("cannot seal a batch that is not the exact ordered 29")
    rows = []
    for i, name in enumerate(order):
        blob = expected[name]
        if type(blob) not in (bytes, bytearray) or not blob:
            raise Refuse("cannot seal a non-bytes or empty asset")
        sha = hashlib.sha256(blob).hexdigest()
        rows.append({"order": i, "name": name, "size": len(blob),
                     "sha256": sha})
    return tuple(rows)


def build_caller_evidence(*, frozen_upstream, receipt, plan, batch,
                          first_verdict, trust_slots, source_digest,
                          note, source) -> CallerEvidence:
    """Seal the independent caller's reviewed evidence ONCE, by value."""
    if type(frozen_upstream) is not fr.FrozenUpstream:
        raise Refuse("no independently sealed frozen upstream record")
    if type(receipt) is not rc.Receipt or type(plan) is not dict:
        raise Refuse("no reviewed receipt or real draft plan")
    if type(first_verdict) is not ap.ApprovalVerdict \
            or first_verdict.phase != "review" \
            or first_verdict.scope != "necessary-condition-only":
        raise Refuse("no first successful review judgement original")
    if type(trust_slots) is not dict or not trust_slots \
            or type(note) is not str or not note.startswith(ap.NOTE_PREFIX):
        raise Refuse("no independently verified approval trust slots or note")
    _digest(source_digest, "source_digest")
    hb = batch_digest(batch)
    # The sealed rows MUST equal the reviewed receipt's 29 fingerprints.
    fps = tuple(dict(x) for x in sorted(receipt.fingerprints,
                                        key=lambda x: x["name"]))
    if fps != tuple({"name": r["name"], "bytes": r["size"],
                     "sha256": r["sha256"]} for r in sorted(
                         batch, key=lambda x: x["name"])):
        raise Refuse("sealed batch does not match the reviewed receipt")
    anchor = seal_independent_anchor(first_verdict)
    if trust_slots.get("now") is None:
        raise Refuse("trust slots have no reliable UTC")
    # Seal the FULL create payload BEFORE approval, built from the reviewed
    # frozen upstream and this batch's real plan via the product's own
    # ga._body / marker construction.  No post-approval resealing.
    payload = build_create_payload_from_evidence(
        frozen_upstream, source, plan)
    hp = create_payload_digest(payload)
    return CallerEvidence(
        frozen_upstream=frozen_upstream,
        receipt_digest=h({"fingerprints": [dict(x) for x in receipt.fingerprints],
                          "plan": receipt.plan_sha256,
                          "sums": receipt.sums_sha256,
                          "parity": receipt.parity_sha256,
                          "inventory": receipt.inventory_id,
                          "outer": receipt.inventory_outer_sha256}),
        plan_digest=h({k: ("" if v is None else v)
                       for k, v in plan.items()
                       if k not in ("writes", "conflicts")}),
        batch_digest=hb, batch_rows=tuple(dict(x) for x in batch),
        create_payload=payload, create_payload_digest=hp,
        anchor=anchor, first_verdict=first_verdict,
        trust_slots=dict(trust_slots), source_digest=source_digest, note=note)


def build_create_payload_from_evidence(frozen_upstream, source,
                                      plan: dict) -> dict:
    """Caller-side seal: the reviewed pure create payload builder.

    The six fields come from ``source``, ``frozen_upstream`` and the REAL
    ``plan``'s unique marker (``fr.marker(source)`` equivalent supplied by
    ``fr.draft_plan`` as ``body-flag``), so the caller can seal it before any
    approval exists.  When an already-confirmed draft makes the real plan a
    ``partial``/``complete`` fill, the product's ``fr.marker(source)`` is the
    same immutable create intent; use it rather than refusing a legal
    no-create state.  The gate re-verifies against the REAL supplied evidence.
    """
    if plan.get("outcome") == "create":
        return build_create_payload(frozen_upstream, source, plan)
    # Same reviewed construction, with the product's own frozen-plan marker
    # for a state where no create is needed.  No invented ID or new policy.
    synthetic = {"outcome": "create", "writes": [
        {"kind": "create-draft", "body-flag": fr.marker(source)}]}
    return build_create_payload(frozen_upstream, source, synthetic)


class OwnerBatchFlow:
    """v2: the approval gate of the ONE real offline execution chain."""

    def __init__(self, policy: OwnerPolicy, store: ExternalAttemptStore,
                 *, evidence: CallerEvidence, fixture: sim.Fixture,
                 order: tuple, rows: tuple, trust_note: str,
                 minimum_permissions: tuple = ("contents: write (draft only)",
                                               "actions: read")):
        self.policy = policy
        check_owner_policy(policy)
        if type(store) is not ExternalAttemptStore or not store.persistent:
            raise Refuse("an external shared attempt store is required")
        if type(evidence) is not CallerEvidence \
                or type(evidence.anchor) is not IndependentAnchor:
            raise Refuse("no independent caller evidence with a sealed anchor")
        if type(fixture) is not sim.Fixture:
            raise Refuse("no real offline simulator fixture")
        if tuple(minimum_permissions) != policy.minimum_permissions:
            raise Refuse("offline permission declaration differs from policy")
        self.store = store
        self.evidence = evidence          # immutable external inputs
        self.fixture = fixture
        self.order = tuple(order)
        # The approval preview shows the CALLER-SEALED real 29-row payload,
        # never a synthetic constant byte map rebuilt from local fields.
        self.rows = tuple(dict(x) for x in evidence.batch_rows)
        self.trust_note = trust_note
        self.source_anchor = frozen_source_digest(policy, evidence.source_digest)
        # The first review judgement's round is the caller's independent
        # anchor round, NOT the simulator's production run R.  Their IDs are
        # deliberately distinct; both are bound into the approval preview.
        self.preview_round_run_id = evidence.first_verdict.run_id
        self.recheck_count = 0
        self.gate_calls = 0
        self.verify_approval_calls = 0
        self.approvals = {}
        self.previews = {}
        self.journal = []
        self.observer_calls = []
        self.reports = {}

    # -- preview / initiation / one manual approval ------------------------
    def preview(self, attempt: str) -> ApprovalPreview:
        # The owner sees the CALLER-SEALED real create payload, not a policy
        # display copy; H(create) binds exactly what the chain may POST.
        return build_preview(self.policy, attempt=attempt, order=self.order,
                             rows=self.rows,
                             source_digest=self.evidence.source_digest,
                             create_payload=self.evidence.create_payload)

    def initiate(self, attempt: str, *, initiator: dict) -> ApprovalPreview:
        """START an attempt (an observed behaviour, NOT an approval)."""
        _identity(initiator, None, "initiator")
        pv = self.preview(attempt)
        self.previews[pv.attempt] = pv
        self.journal.append(("initiated", pv.attempt, pv.digest()))
        return pv

    def approve(self, preview: ApprovalPreview, *, actor: dict,
                initiator: dict, note: str, now: str) -> BatchApproval:
        a = record_human_approval(preview, actor=actor, initiator=initiator,
                                  note=note, now=now, policy=self.policy)
        if self.approvals:
            check_rerun_order(self.approvals, a, self.store)
        if a.attempt in self.approvals:
            raise Refuse("this attempt already has one human approval")
        if preview.digest() != self.previews.get(a.attempt, preview).digest():
            raise Refuse("approval preview is not the initiated preview")
        self.approvals[a.attempt] = a
        self.journal.append(("approved", a.attempt, a.digest()))
        return a

    # -- writer re-verification against the caller's sealed evidence -------
    def recheck(self, *, preview: ApprovalPreview, approval: BatchApproval,
                attempt: str, plan: dict, receipt, frozen_upstream, view,
                dry, source, expected) -> None:
        """Every write depends on this: source, intent, anchor, first verdict."""
        self.recheck_count += 1
        if self.preview(attempt).digest() != preview.digest() \
                or preview.digest() != approval.preview_digest:
            raise Refuse("approval is not bound to this attempt's preview")
        if frozen_source_digest(self.policy, self.evidence.source_digest) \
                != self.source_anchor:
            raise Refuse("frozen first-source record drifted")
        if type(frozen_upstream) is not fr.FrozenUpstream \
                or frozen_upstream.as_mapping() != \
                self.evidence.frozen_upstream.as_mapping():
            raise Refuse("frozen upstream record differs from the caller's")
        if type(receipt) is not rc.Receipt or h({
                "fingerprints": [dict(x) for x in receipt.fingerprints],
                "plan": receipt.plan_sha256, "sums": receipt.sums_sha256,
                "parity": receipt.parity_sha256,
                "inventory": receipt.inventory_id,
                "outer": receipt.inventory_outer_sha256}) \
                != self.evidence.receipt_digest:
            raise Refuse("receipt / 29 fingerprints differ from the caller's")
        # The caller sealed the FIRST create plan (1 create + 29 uploads).
        # A later attempt's real plan is a "partial" of exactly the missing
        # assets of the SAME confirmed draft; it is compared to the caller's
        # fingerprints and receipt below, not to the first-plan digest.
        if plan["outcome"] != "create":
            if plan["outcome"] not in ("partial", "complete") \
                    or plan["draft-id"] != str(
                        self.fixture.trusted_record.get("draft-id", "")) \
                    or any(w["kind"] != "upload" for w in plan["writes"]):
                raise Refuse("real draft plan is not a fill of the confirmed draft")
        elif h({k: ("" if v is None else v)
                for k, v in plan.items()
                if k not in ("writes", "conflicts")}) != self.evidence.plan_digest:
            raise Refuse("real draft plan differs from the caller's intent")
        if tuple(x["name"] for x in self.rows) != self.order \
                or manifest_digest(self.order) != preview.manifest_digest:
            raise Refuse("ordered 29-name manifest changed")
        if batch_digest(self.rows) != preview.batch_digest:
            raise Refuse("approved batch rows changed")
        if approval.owner != self.policy.identity() \
                or approval.run_id != self.policy.run_id \
                or approval.attempt != attempt:
            raise Refuse("approval owner or round differs from the fixed identity")
        # The anchor is EXTERNAL: never recomputed from the inputs awaiting
        # verification, never replaced by a writer-side value.
        anchor = self.evidence.anchor
        if anchor.source != "trusted-caller-first-review-anchor-v2" \
                or anchor.scope != "necessary-condition-only" \
                or anchor.phase != "review" \
                or anchor.run_id != self.preview_round_run_id \
                or anchor.run_id != self.evidence.first_verdict.run_id \
                or anchor.attempt != self.evidence.first_verdict.attempt:
            raise Refuse("independent anchor is missing, replaced or from another round")
        # A replaced verdict_digest is diagnosed separately so a self-computed
        # anchor cannot be confused with a round mismatch.
        if anchor.digest() == preview.digest() or \
                anchor.verdict_digest in (
                    preview.digest(), preview.policy_digest,
                    preview.batch_digest, preview.manifest_digest,
                    preview.create_request_digest, preview.source_digest,
                    approval.digest()):
            raise Refuse("independent anchor was self-computed")
        if anchor.verdict_digest != self.evidence.first_verdict.verdict_digest:
            raise Refuse("independent anchor replaces the caller's first judgement")
        # The reviewed pure judgement is CONSUMED, not merely called.
        self.verify_approval_calls += 1
        verdict = verify_owner_decision(
            policy=self.policy, batch_approval=approval, preview=preview,
            trust=self.evidence.trust_slots)
        if verdict.verdict_digest != anchor.verdict_digest \
                and verdict.review_output_digest != anchor.verdict_digest:
            raise Refuse("writer verdict differs from the caller's first judgement")
        if verdict.attempt != self.evidence.first_verdict.attempt:
            raise Refuse("pure approval verdict does not bind this round")
        # pc26-v5 note / history consistency with the SAME batch.
        if verdict.note != self.trust_note or self.trust_note != self.evidence.note:
            raise Refuse("approval note differs from the reviewed short note")
        # The real plan's first intent is the SINGLE create request; its 29
        # uploads are the approved ordered batch.  No draft ID is pre-known.
        if plan["outcome"] not in ("create", "partial", "complete"):
            raise Refuse("real draft plan has an unexpected outcome")
        if plan["outcome"] == "create" and plan["draft-id"] not in (None, ""):
            raise Refuse("create plan already names a draft ID")
        if view.read_errors or dry.get("dry_run") is not True \
                or dry.get("executed") or kw_read_errors(plan):
            raise Refuse("a read error or dry-run write stopped the chain")
        if source.source_sha != self.policy.source_sha \
                or source.tag != self.policy.tag \
                or source.run_id != self.policy.run_id \
                or source.version != self.policy.version:
            raise Refuse("real source differs from the approved identity")
        if set(expected) != set(self.order):
            raise Refuse("real expected bytes differ from the approved 29 names")
        # The REAL payload about to be POSTed must equal what the owner saw
        # and approved: caller-sealed rows, the preview, the approval note,
        # and the real receipt/plan all bind the SAME ordered 29 bytes.
        if batch_digest(self.rows) != self.evidence.batch_digest \
                or self.evidence.batch_digest != preview.batch_digest:
            raise Refuse("sealed batch differs from the approved payload")
        if self.evidence.batch_digest not in preview.note:
            raise Refuse("approval note does not bind the sealed batch")
        real_rows = seal_ordered_batch(expected, self.order)
        if batch_digest(real_rows) != self.evidence.batch_digest:
            raise Refuse("real payload bytes differ from the approved batch")
        # Each real write intent's fingerprint must be one of the approved
        # rows, in the approved order, with the same size and sha256.
        want = {r["name"]: r for r in self.rows}
        for w in plan["writes"]:
            if w["kind"] == "upload":
                r = want.get(w["name"])
                if r is None or w["sha256"] != r["sha256"] \
                        or w["bytes"] != r["size"]:
                    raise Refuse("write intent is not in the approved batch")
        # The FULL create payload the chain is about to POST must be
        # canonically equal to what the owner approved, to the caller's
        # sealed payload and to the real plan's create intent.  Recompute it
        # from the REAL supplied frozen upstream / source / plan so a change
        # after approval (even with the preview unchanged) is refused BEFORE
        # the first POST.  Legal empty-name fallback stays the product's rule.
        sealed = self.evidence.create_payload
        if create_payload_digest(sealed) != self.evidence.create_payload_digest \
                or create_payload_digest(preview.create_request) != \
                preview.create_request_digest:
            raise Refuse("approved create payload digest changed")
        if canon(sealed) != canon(preview.create_request) \
                or canon(sealed) != canon(self.evidence.create_payload):
            raise Refuse("approved create request differs from the sealed payload")
        if plan["outcome"] == "create":
            intent = plan["writes"][0]
            rebuilt = build_create_payload(frozen_upstream, source, plan)
            if canon(rebuilt) != canon(sealed):
                raise Refuse("real create request differs from the approved payload")
            for key, want_value in (
                    ("tag_name", intent.get("tag")),
                    ("target_commitish", intent.get("target_commitish")),
                    ("draft", intent.get("draft")),
                    ("prerelease", intent.get("prerelease"))):
                if sealed[key] != want_value or rebuilt[key] != want_value:
                    raise Refuse("create intent differs from the approved payload")
            if intent.get("draft") is not True \
                    or sealed["draft"] is not True or rebuilt["draft"] is not True:
                raise Refuse("create intent is not an unpublished draft")
            if intent.get("body-flag") not in sealed["body"] \
                    or sealed["body"].count(fr.MARKER_PREFIX) != 1 \
                    or source.source_sha not in sealed["body"]:
                raise Refuse("approved body lost the unique marker or source")
        # The independent approval original binds the preview that carries
        # this create payload; no resealing and no relaxed pc26-v5 check.
        if approval.preview_digest != preview.digest():
            raise Refuse("approval original does not bind this create payload")

    # -- the ONE approval gate, called by rehearse_api with REAL inputs ----
    def _approval_gate(self, **kw):
        self.gate_calls += 1
        attempt = self.current_attempt
        pv = self.preview(attempt)
        a = self.approvals.get(attempt)
        try:
            if a is None:
                raise Refuse("no human approval for this attempt: zero writes")
            if a.attempt != attempt:
                raise Refuse("an old approval is reused for this attempt")
            # A08: no blind recreate after a lost create response, even with
            # a new approval and a temporarily empty release list.  Only a
            # confirmed draft may continue (uploads only).
            if self.store.unresolved_create(self.policy.run_id) \
                    and kw["plan"]["outcome"] == "create":
                raise Refuse("unresolved create intent: never resend create")
            self.recheck(preview=pv, approval=a, attempt=attempt, **kw)
            # ATOMIC external consumption: one approval, one attempt, once.
            claim = self.store.claim(self.policy.run_id, attempt,
                                     a.digest(), pv.digest(),
                                     self.evidence.anchor.digest(),
                                     self.evidence.batch_digest)
            self.journal.append(("lease-consumed", attempt, claim["state"]))
            self.journal.append(("verified", attempt,
                                 self.evidence.first_verdict.verdict_digest))
        except (Refuse, ap.Refuse, fr.Refuse, ga.ApiRefuse) as e:
            self.journal.append(("gate-stopped", attempt, str(e)))
            return {"allowed": False, "reason": str(e),
                    "approval-count": len(self.approvals),
                    "verify-approval-calls": self.verify_approval_calls}
        return {"allowed": True, "attempt": attempt,
                "approval-digest": a.digest(),
                "anchor-digest": self.evidence.anchor.digest(),
                "approval-count": len(self.approvals),
                "verify-approval-calls": self.verify_approval_calls}

    def _observer(self, **kw):
        calls = tuple(kw["calls"])
        self.observer_calls.append(calls)
        self.journal.append(("call-log", self.current_attempt, len(calls)))

    # -- the SINGLE real execution path -----------------------------------
    def run_attempt(self, attempt: str, *, approval: BatchApproval | None = None,
                    preview: ApprovalPreview | None = None,
                    with_offline_authorization: bool = True, fail=None) -> AttemptResult:
        """Delegate to rehearse_api -> draft_plan -> apply_draft_plan ->
        ga.WriteTransport -> offline_simulator.Fixture.sender.

        No local simulated writer is used.  The outer ``approval_gate`` result
        is consumed by ``rehearse_api`` before the first modifying request.
        """
        _dec(attempt, "attempt")
        self.current_attempt = attempt
        # Bind THIS authorization attempt J for the shared lease's confirm()
        # path; ga._attempt_record's B is the immutable production batch and
        # must never be used as J.
        self.store.bind_authorization_attempt(attempt)
        pv = preview or self.previews.get(attempt) or self.preview(attempt)
        if approval is not None:
            if attempt in self.approvals:
                raise Refuse("an approval was already recorded for this attempt")
            self.approvals[attempt] = approval
        before = len(self.fixture.log.calls)
        gate = {"allowed": None}
        result = lambda outcome, reason, did="", report=None: AttemptResult(
            outcome=outcome, attempt=attempt,
            writes=tuple(dict(x) for x in self.fixture.log.calls[before:]
                         if x["method"] != "GET"),
            journal=tuple(self.journal), reason=reason, draft_id=did,
            preview_digest=pv.digest(),
            report=report or {})
        try:
            def gate_hook(**kw):
                gate["allowed"] = self._approval_gate(**kw)
                return gate["allowed"]

            report = ra.rehearsal(
                fixture=self.fixture, store=self.store,
                fail=dict(self.fixture.fail, **(fail or {})),
                with_offline_authorization=with_offline_authorization,
                approval_gate=gate_hook, observer=self._observer)
            self.reports[attempt] = report
            g = gate["allowed"]
            # A read error or conflict that stopped the chain BEFORE the gate
            # (and hence before ANY POST) is a SETTLED attempt with a proven
            # zero-create outcome: a later J may be newly approved.
            if g is None and not f_modifying_delta(self.fixture.log.calls,
                                                   before):
                self.store.settle_read_error(self.policy.run_id, attempt,
                                             report)
                self.journal.append(("settled-no-write", attempt,
                                     "read error / conflict before the gate"))
            if not g or not g.get("allowed"):
                return result("stopped",
                              "approval gate refused: " + str(
                                  (g or {}).get("reason", "no gate result")),
                              str(report.get("confirmed-draft-id") or ""),
                              report)
            did = str(report.get("confirmed-draft-id") or "")
            # The ACTUAL 201 ID was read back by ga.WriteTransport._create;
            # the same ID then owns the 29 ordered uploads.
            if report.get("offline-write-outcome") != "complete" \
                    or report.get("final-assets") != 29 \
                    or report.get("final-draft-id") != did:
                return result("stopped", "real chain did not complete the same draft",
                              did, report)
            self.journal.append(("complete", attempt, did))
            return result("complete", "verified approval -> 1 create + 29 uploads",
                          did, report)
        except (Refuse, ap.Refuse, fr.Refuse, ga.ApiRefuse,
                sim.OfflineRefuse, OSError) as e:
            self.journal.append(("stopped", attempt, str(e)))
            return result("stopped", str(e),
                          str(getattr(self.fixture, "trusted_record", {})
                              .get("draft-id") or ""), {})


def f_modifying_delta(calls: list, before: int) -> list:
    """Real CallLog modifying requests added since ``before``."""
    return [c for c in calls[before:] if c["method"] != "GET"]


def kw_read_errors(plan: dict) -> bool:
    """A real plan's conflict from a read error is never treated as absence."""
    return plan["outcome"] == "conflict" and any(
        "read error" in str(c) for c in plan["conflicts"])


def _author_ok(author) -> bool:
    return fr._author_ok(author)
