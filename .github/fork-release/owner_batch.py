#!/usr/bin/env python3
"""Offline owner-approval / first-batch state machine (#26, offline ONLY).

This module is a LOCAL SIMULATION, not production release logic and not a
workflow.  It has no socket, no CLI entry, no credential, no sender, no
``urllib``, no file access and no import of a downloaded archive.  It builds
on the existing reviewed pieces instead of redefining them:

* ``approval.verify_approval`` remains the ONE approval judgement.  Its
  ``scope`` is still ``necessary-condition-only`` and its ``REQUIRES`` are
  consumed here by an explicit, atomic, one-time per-attempt lease; this
  module never weakens that contract or replaces its test double.
* ``fork_release.expected_asset_names(V)`` is the ONLY source of the reviewed
  29-name matrix; ``sums_from_fingerprints`` produces the 29th asset from
  already verified fingerprints; ``marker(s)`` is the unique draft flag.
* ``github_api.WriteAuthorization`` and ``WriteTransport`` are NOT modified.
  The writer below is an isolated local simulated ledger; a passing offline
  rehearsal is never a claim about real GitHub, Actions, permissions,
  environments, credentials, 201 responses, durability or publication.

The user's decision for #26: GitHub Actions creates the draft and uploads the
attachments, the fixed original owner approves by hand, and the owner may both
initiate and approve.  The FIRST attempt approves ONCE for one explicit create
request plus the whole ordered 29-asset batch.  A retry/recovery is a NEW
attempt and needs a NEW human approval.  This module implements only the
offline development and verification of that flow; choosing it authorises no
real write.

Boundary of the decision: "the fixed owner may self-approve" is a specific
identity rule, NOT a general self-review switch.  ``record_human_approval``
requires the actor to equal the independently frozen ``OwnerPolicy.owner``;
another account, a bot, or an event-supplied identity never passes.

Pure judgement helper (replayable, no side effects):
    ``verify_owner_decision(preview, approval, ..., stage=...)`` returns one
    ``ApprovalVerdict``-shaped necessary condition by delegating to
    ``approval.verify_approval`` with the caller's real trust slots.  Callers
    must still supply the independently verified early/pending/facts/GitHub
    slots; nothing is invented here.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

import approval as ap
import fork_release as fr

SCHEMA = "pc26-owner-batch-v1"
ZERO = "0" * 64


class Refuse(Exception):
    """Fail closed: no simulated write is allowed after this."""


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
    if type(p) is not OwnerPolicy or p.kind != "pc26-owner-batch-policy-v1" \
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
    """The exact ordered 29 reviewed asset names, global sums last.

    No second matrix is invented; Lite ZIP, its sidecar and SHA256SUMS.txt
    come from ``fr.expected_asset_names`` / ``fr.SHA256SUMS_NAME``.
    """
    fr._check_version(version)
    names = tuple(fr.expected_asset_names(version))
    if len(names) != 29 or len(set(names)) != 29 \
            or fr.SHA256SUMS_NAME not in names:
        raise Refuse("reviewed asset matrix is not the exact 29-name set")
    # The reviewed upload order is the same one `fr.draft_plan` uses:
    # strict ASCII name order with the globally computed sums LAST.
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
                "source_digest": self.source_digest}

    def digest(self) -> str:
        return h(self.object())

    def display(self) -> str:
        """Plain-text preview: everything bound before the manual approval."""
        lines = [
            "pc26-owner-batch offline approval preview (LOCAL SIMULATION)",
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


def build_preview(policy: OwnerPolicy, *, attempt: str, order: tuple,
                  rows: tuple, source_digest: str) -> ApprovalPreview:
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
    cb = _exact(policy.create_body, ap._CREATE_BODY_KEYS, "create_body")
    canon(cb)
    # An all-zero head could not be an independently sealed first-source record.
    if source_digest == ZERO:
        raise Refuse("no independently sealed frozen first-source record")
    _digest(source_digest, "source_digest")
    hs = frozen_source_digest(policy, source_digest)
    # The short note binds the round, the owner and every preview digest.  It
    # is deterministic offline text, NOT a real environment-review comment.
    note = " ".join((SCHEMA, policy.owner.login, policy.run_id, attempt,
                     policy.inventory_id, hp, h(cb), hm, hb, source_digest, hs))
    for t in note.split(" "):
        if type(t) is not str or not ap.TOKEN_RE.fullmatch(t):
            raise Refuse("preview note has an unsafe token")
    return ApprovalPreview(
        kind="pc26-owner-batch-preview-v1", schema=SCHEMA, policy_digest=hp,
        owner=policy.identity(), repository=policy.repository,
        repository_id=policy.repository_id, version=policy.version,
        tag=policy.tag, source_sha=policy.source_sha, tree_sha=policy.tree_sha,
        run_id=policy.run_id, attempt=attempt,
        inventory_id=policy.inventory_id, create_request=dict(cb),
        create_request_digest=h(cb), manifest=order, manifest_digest=hm,
        batch=rows, batch_digest=hb, source_digest=source_digest, note=note)


def frozen_source_digest(policy: OwnerPolicy, source_digest: str = "") -> str:
    """Recompute the frozen first-source record digest for a drift check.

    The sealed record is H(policy identity fields, previous head).  A caller
    that already holds the sealed digest passes it in; equality proves the
    frozen upstream source and tag read-back did not drift.  The default empty
    head is the FIRST sealed record for an attempt with no prior history.
    """
    return h({"source": "pc26-owner-batch-frozen-source-v1",
              "repository": policy.repository,
              "repository_id": policy.repository_id, "version": policy.version,
              "tag": policy.tag, "source_sha": policy.source_sha,
              "tree_sha": policy.tree_sha, "run_id": policy.run_id,
              "inventory_id": policy.inventory_id,
              "previous_head": source_digest})


# ---------------------------------------------------------------------------
# The human approval and the per-attempt atomic lease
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
        kind="pc26-owner-batch-approval-v1", schema=SCHEMA,
        owner=policy.identity(), run_id=preview.run_id,
        attempt=preview.attempt, preview_digest=preview.digest(),
        note_digest=h(note), approved_at=now,
        initiator={"login": initiator["login"], "id": str(initiator["id"]),
                   "type": initiator["type"]})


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
        return None
    verdict = ap.verify_approval(**dict(trust))
    if verdict.scope != "necessary-condition-only" \
            or tuple(verdict.requires) != ap.REQUIRES \
            or verdict.run_id != batch_approval.run_id \
            or verdict.attempt != batch_approval.attempt:
        raise Refuse("pure approval verdict does not bind this round")
    return verdict


@dataclass(frozen=True)
class IndependentAnchor:
    """Caller-sealed anchor from the FIRST real successful review verdict.

    It is an EXTERNAL trust input, never recomputed from this simulation's own
    fields: ``seal_independent_anchor`` requires a real `ApprovalVerdict`.
    A self-consistent anchor invented by the writer is refused.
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
        source="trusted-caller-first-review-anchor-v1",
        run_id=verdict.run_id, attempt=verdict.attempt, phase=verdict.phase,
        verdict_digest=verdict.verdict_digest, scope=verdict.scope)


def check_rerun_order(approvals: dict, new: BatchApproval,
                      leases: AttemptLedger) -> None:
    """Real UTC order: one NEW approval AFTER settled earlier attempts."""
    _utc(new.approved_at, "new approval time")
    for attempt, old in approvals.items():
        if attempt == new.attempt:
            raise Refuse("one attempt cannot get a second approval")
        if _utc(new.approved_at, "new approval time") <= _utc(
                old.approved_at, "earlier approval time"):
            raise Refuse("new approval predates an earlier attempt's approval")
        state = leases.states.get(leases.key(new.run_id, attempt))
        if state not in ("complete", "stopped"):
            raise Refuse("an earlier attempt has not settled")


@dataclass
class AttemptLedger:
    """LOCAL SIMULATED ledger: one atomic one-time lease per attempt.

    This is not durable production storage and claims no cross-process
    guarantee.  ``consume`` atomically changes ``new`` to ``in-progress``
    under one call; every later call refuses.
    """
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


# ---------------------------------------------------------------------------
# Isolated offline simulated writer (NO real transport, sender or credential)
# ---------------------------------------------------------------------------
@dataclass
class SimulatedLedger:
    """In-memory local stand-in for the external draft state.

    ``create_unknown=True`` simulates a lost/502 create response: the POST
    reached the local ledger but its result was not observed.  The flow must
    stop and must never resend create.  ``fail_at`` makes one named upload
    fail to produce a partial-batch state for a later, newly approved attempt.
    """
    releases: list = field(default_factory=list)
    assets: list = field(default_factory=list)
    next_id: int = 90000000001
    create_unknown: bool = False
    fail_at: str = ""
    owner_policy: object = None
    writes: list = field(default_factory=list)

    def create(self, request: dict) -> dict:
        """One POST /releases equivalent; returns the ACTUAL assigned ID."""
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
        """One POST /assets equivalent with an immediate local read-back."""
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
    writes: tuple
    journal: tuple
    reason: str
    draft_id: str
    preview_digest: str

    def object(self) -> dict:
        return {"outcome": self.outcome, "attempt": self.attempt,
                "writes": [dict(x) for x in self.writes],
                "journal": list(self.journal), "reason": self.reason,
                "draft_id": self.draft_id,
                "preview_digest": self.preview_digest}


# ---------------------------------------------------------------------------
# End-to-end offline rehearsal
# ---------------------------------------------------------------------------
class OwnerBatchFlow:
    """One local simulated end-to-end flow, default OFF, zero real writes."""

    def __init__(self, policy: OwnerPolicy, ledger: SimulatedLedger,
                 *, contents: dict, source_digest: str,
                 minimum_permissions: tuple = ("contents: write (draft only)",
                                               "actions: read")):
        self.policy = policy
        check_owner_policy(policy)
        self.ledger = ledger
        ledger.owner_policy = policy
        if tuple(minimum_permissions) != policy.minimum_permissions:
            raise Refuse("offline permission declaration differs from policy")
        self.contents = dict(contents)
        self.source_digest = source_digest
        self.source_anchor = frozen_source_digest(policy, source_digest)
        self.recheck_count = 0
        self.independent_anchor = None
        self.leases = AttemptLedger()
        self.approvals = {}
        self.journal = []
        self.previews = {}
        self.order = reviewed_manifest(policy.version)
        self.rows = batch_fingerprints(self.order, self.contents)
        # The 29th asset's synthetic bytes must be available for the local
        # upload step; it is recomputed from the SAME verified fingerprints.
        self.contents[fr.SHA256SUMS_NAME] = fr.sums_from_fingerprints(
            {r["name"]: r["sha256"] for r in self.rows[:-1]})
        self.hashes = {r["name"]: r["sha256"] for r in self.rows}

    def preview(self, attempt: str) -> ApprovalPreview:
        return build_preview(self.policy, attempt=attempt, order=self.order,
                             rows=self.rows, source_digest=self.source_digest)

    def seal_anchor(self, verdict) -> IndependentAnchor:
        """The trusted caller seals ONE independent first-verdict anchor."""
        if self.independent_anchor is not None:
            raise Refuse("the independent anchor was already sealed")
        self.independent_anchor = seal_independent_anchor(verdict)
        self.journal.append(("independent-anchor-sealed", "",
                             self.independent_anchor.digest()))
        return self.independent_anchor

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
            check_rerun_order(self.approvals, a, self.leases)
        if a.attempt in self.approvals:
            raise Refuse("this attempt already has one human approval")
        if preview.digest() != self.previews.get(a.attempt, preview).digest():
            raise Refuse("approval preview is not the initiated preview")
        self.approvals[a.attempt] = a
        self.journal.append(("approved", a.attempt, a.digest()))
        return a

    # -- everything a write depends on, rechecked before EVERY POST ---------
    def recheck(self, *, preview: ApprovalPreview, approval: BatchApproval,
                attempt: str, did: str = "") -> None:
        self.recheck_count += 1
        if self.preview(attempt).digest() != preview.digest() \
                or preview.digest() != approval.preview_digest:
            raise Refuse("approval is not bound to this attempt's preview")
        # Recompute the frozen anchor from the SAME sealed head every round:
        # a changed head, F/Y, tag, repo, run or inventory is a source drift.
        # The anchor is sealed at flow construction; rechecks never rewrite it.
        if frozen_source_digest(self.policy, self.source_digest) != self.source_anchor:
            raise Refuse("frozen first-source record drifted")
        if self.policy.create_body["target_commitish"] != self.policy.source_sha:
            raise Refuse("create target moved away from the frozen F")
        if tuple(x["name"] for x in self.rows) != self.order \
                or manifest_digest(self.order) != preview.manifest_digest:
            raise Refuse("ordered 29-name manifest changed")
        if batch_digest(self.rows) != preview.batch_digest:
            raise Refuse("approved batch rows changed")
        if approval.owner != self.policy.identity() \
                or approval.run_id != self.policy.run_id:
            raise Refuse("approval owner or run differs from the fixed identity")
        rows = self.ledger.releases
        if len(rows) > 1:
            raise Refuse("more than one draft exists")
        if rows:
            r = rows[0]
            if str(r["id"]) != did or r["draft"] is not True \
                    or r["tag_name"] != self.policy.tag \
                    or r["target_commitish"] != self.policy.source_sha \
                    or r["repository"] != self.policy.repository \
                    or _author_ok(r["author"]) is False \
                    or self.policy.create_body["body"] not in r["body"]:
                raise Refuse("draft read-back differs from the approved request")
        elif did:
            raise Refuse("target draft ID was supplied before any create")
        own = self.ledger.asset_rows(did) if did else []
        for a in own:
            if a["name"] not in self.order or a["state"] != "uploaded" \
                    or a["digest"] != "sha256:" + self.hashes[a["name"]] \
                    or a["size"] != next(r["size"] for r in self.rows
                                         if r["name"] == a["name"]) \
                    or a["uploader"] != fr.DRAFT_AUTHOR:
                raise Refuse("existing asset is not an approved, owned byte set")
        if len({a["name"] for a in own}) != len(own):
            raise Refuse("duplicate asset name in the target draft")

    def _verify_draft(self, did: str, preview: ApprovalPreview) -> None:
        """201 -> GET by the ACTUAL ID; prove identity and ownership."""
        r = self.ledger.read_back(did)
        if _author_ok(r["author"]) is False \
                or r["draft"] is not True \
                or r["tag_name"] != self.policy.tag \
                or r["name"] != self.policy.create_body["name"] \
                or r["prerelease"] != self.policy.create_body["prerelease"] \
                or r["target_commitish"] != self.policy.source_sha \
                or r["repository"] != self.policy.repository \
                or self.policy.create_body["body"] not in r["body"] \
                or r["body"].count(fr.MARKER_PREFIX) != 1:
            raise Refuse("create read-back failed identity or marker check")
        self.journal.append(("readback-confirmed", preview.attempt, did))

    def run_attempt(self, attempt: str, *, approval: BatchApproval | None = None,
                    preview: ApprovalPreview | None = None) -> AttemptResult:
        """One attempt: zero writes on any doubt, atomic one-time lease."""
        _dec(attempt, "attempt")
        before = len(self.ledger.writes)
        pv = preview or self.previews.get(attempt) or self.preview(attempt)
        a = approval or self.approvals.get(attempt)
        result = lambda outcome, reason, did="": AttemptResult(
            outcome=outcome, attempt=attempt,
            writes=tuple(self.ledger.writes[before:]),
            journal=tuple(self.journal), reason=reason, draft_id=did,
            preview_digest=pv.digest())
        try:
            if a is None or type(a) is not BatchApproval:
                raise Refuse("no human approval for this attempt: zero writes")
            if a.attempt != attempt or a.preview_digest != pv.digest() \
                    or a.run_id != self.policy.run_id \
                    or a.owner != self.policy.identity():
                raise Refuse("an old approval is reused for this attempt")
            if pv.digest() != self.preview(attempt).digest():
                raise Refuse("changed manifest or target after approval")
            # The independent anchor is an EXTERNAL input: never recomputed
            # from this simulation's own fields, never replaced by a writer.
            if self.independent_anchor is not None:
                anchor = self.independent_anchor
                if anchor.source != "trusted-caller-first-review-anchor-v1" \
                        or anchor.scope != "necessary-condition-only" \
                        or anchor.phase != "review" \
                        or anchor.run_id != a.run_id \
                        or anchor.attempt != attempt:
                    raise Refuse("independent anchor is bound to another round")
                if anchor.digest() == pv.digest() or \
                        anchor.verdict_digest in (
                            pv.digest(), pv.policy_digest, pv.batch_digest,
                            pv.manifest_digest, pv.create_request_digest,
                            pv.source_digest, a.digest()):
                    raise Refuse("independent anchor was self-computed")
            # Existing, ALREADY CONFIRMED draft only.  Unknown create result
            # must stop; never resend create and never adopt a strange draft.
            rel = self.ledger.releases
            if len(rel) > 1:
                raise Refuse("multiple drafts: stop")
            did = str(rel[0]["id"]) if rel else ""
            if rel:
                self._verify_draft(did, pv)
                if any(x["name"] not in self.order for x in
                       self.ledger.asset_rows(did)):
                    raise Refuse("unknown asset on the confirmed draft")
            self.recheck(preview=pv, approval=a, attempt=attempt, did=did)
            # ATOMIC one-time consumption, immediately before the first POST.
            self.leases.consume(self.policy.run_id, attempt)
            self.journal.append(("lease-consumed", attempt, a.digest()))
            if not did:
                self.recheck(preview=pv, approval=a, attempt=attempt)
                self.ledger.create(dict(self.policy.create_body))
                # The ID comes from the ACTUAL 201 response, never pre-made.
                did = str(self.ledger.releases[0]["id"])
                self._verify_draft(did, pv)
            own = {x["name"] for x in self.ledger.asset_rows(did)}
            for row in self.rows:
                if row["name"] in own:
                    continue
                self.recheck(preview=pv, approval=a, attempt=attempt, did=did)
                self.ledger.upload(did, dict(row), self.contents)
                own.add(row["name"])
            self.recheck(preview=pv, approval=a, attempt=attempt, did=did)
            final = self.ledger.asset_rows(did)
            if {x["name"] for x in final} != set(self.order) or len(final) != 29:
                raise Refuse("final read-back is not the complete 29-asset draft")
            self.leases.finish(self.policy.run_id, attempt, "complete")
            self.journal.append(("complete", attempt, did))
            return result("complete", "one approval -> 1 create + 29 uploads", did)
        except Refuse as e:
            reason = str(e)
            did = str(self.ledger.releases[0]["id"]) if self.ledger.releases else ""
            self.journal.append(("stopped", attempt, reason))
            if self.leases.states.get(
                    self.leases.key(self.policy.run_id, attempt)) == "in-progress":
                self.leases.finish(self.policy.run_id, attempt, "stopped")
            return result("stopped", reason, did)


def _author_ok(author) -> bool:
    return fr._author_ok(author)
