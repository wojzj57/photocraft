#!/usr/bin/env python3
"""Sealed preview and form shapes for the independent Actions form (#26).

NO network, NO credentials, NO repository write, NO execution of downloaded
content. The preview is an independently sealed, read-only object produced
from the reviewed owner_batch/Receipt/fr.draft_plan evidence by form_entry.py;
the form never rebuilds its own trust root. Display is plain text only.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

SCHEMA = "pc26-lite-form-v2"
PREVIEW_SCHEMA = "pc26-lite-form-preview-v2"
OWNER = ("wojzj57", "44139210", "User")
REPO, REPO_ID = "wojzj57/photocraft", "1416703228"
DEC = re.compile(r"^(0|[1-9][0-9]*)$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
UTC = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
CREATE_KEYS = frozenset({"tag_name", "name", "body", "draft", "prerelease",
                         "target_commitish"})


class Refuse(Exception):
    pass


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
class Preview:
    """Independently sealed, read-only preview (before any confirmation).

    BUILD identity (build_id/build_attempt/source_sha/tree_sha) is separate
    from any future confirmation run. The form does NOT need to know a future
    run id or time. `rows` is the COMPLETE ordered 29 (order/name/size/sha256)
    from seal_ordered_batch; `create` is the six reviewed create fields.
    """
    schema: str
    repository: str
    repository_id: str
    version: str
    tag: str
    build_id: str                 # the reviewed production build run (R)
    build_attempt: str            # the build's attempt (B=1)
    source_sha: str               # F
    tree_sha: str                 # Y
    inventory_id: str
    source_digest: str            # sealed FrozenUpstream/Receipt head
    evidence_digest: str          # CallerEvidence.digest()
    receipt_digest: str
    plan_digest: str
    policy_digest: str
    create: dict
    create_digest: str            # h(create): six reviewed fields
    rows: tuple
    manifest_digest: str
    batch_digest: str
    preview_digest: str
    note: str                     # pc26-v5 short binding note

    def object(self) -> dict:
        return {"schema": self.schema, "repository": self.repository,
                "repository_id": self.repository_id, "version": self.version,
                "tag": self.tag, "build_id": self.build_id,
                "build_attempt": self.build_attempt,
                "source_sha": self.source_sha, "tree_sha": self.tree_sha,
                "inventory_id": self.inventory_id,
                "source_digest": self.source_digest,
                "evidence_digest": self.evidence_digest,
                "receipt_digest": self.receipt_digest,
                "plan_digest": self.plan_digest,
                "policy_digest": self.policy_digest,
                "create_digest": self.create_digest,
                "manifest_digest": self.manifest_digest,
                "batch_digest": self.batch_digest,
                "rows": [dict(r) for r in self.rows]}

    def digest(self) -> str:
        return h(self.object())

    def note_digest(self) -> str:
        return h(self.note)


def seal_preview(*, version, tag, build_id, build_attempt, source_sha, tree_sha,
                 inventory_id, source_digest, evidence_digest, receipt_digest,
                 plan_digest, policy_digest, create, rows, note) -> Preview:
    """Seal a preview from REAL reviewed inputs (owner_batch evidence).

    Nothing is invented here: the caller supplies FrozenUpstream/Receipt/
    CallerEvidence/fr.draft_plan/seal_ordered_batch derived values. This is
    the ONLY place a Preview may be created; the form cannot rebuild it.
    """
    if type(version) is not str or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise Refuse("version is not plain SemVer")
    if tag != "v" + version:
        raise Refuse("tag does not match the version")
    for v, label in ((build_id, "build_id"), (build_attempt, "build_attempt"),
                     (inventory_id, "inventory_id")):
        _dec(v, label)
    if type(source_sha) is not str or not HEX40.fullmatch(source_sha) \
            or type(tree_sha) is not str or not HEX40.fullmatch(tree_sha):
        raise Refuse("source or tree is not a full sha")
    for v, label in ((source_digest, "source_digest"),
                     (evidence_digest, "evidence_digest"),
                     (receipt_digest, "receipt_digest"),
                     (plan_digest, "plan_digest"),
                     (policy_digest, "policy_digest")):
        _digest(v, label)
    if type(create) is not dict or set(create) != CREATE_KEYS:
        raise Refuse("create request has unreviewed keys")
    if create["draft"] is not True or create["tag_name"] != tag \
            or create["target_commitish"] != source_sha:
        raise Refuse("create request is not this exact draft")
    if type(rows) is not tuple or len(rows) != 29:
        raise Refuse("preview must carry exactly 29 rows")
    order = []
    for i, r in enumerate(rows):
        if type(r) is not dict or set(r) != {"order", "name", "size", "sha256"}:
            raise Refuse("row has an unreviewed shape")
        if type(r["order"]) is not int or r["order"] != i \
                or type(r["size"]) is not int or r["size"] <= 0:
            raise Refuse("row order or size is wrong")
        _digest(r["sha256"], "row.sha256")
        order.append(r["name"])
    if len(set(order)) != 29 or order[-1] != "SHA256SUMS.txt":
        raise Refuse("manifest is not the complete ordered 29")
    if type(note) is not str or not note:
        raise Refuse("no short binding note")
    p = Preview(schema=PREVIEW_SCHEMA, repository=REPO, repository_id=REPO_ID,
                version=version, tag=tag, build_id=build_id,
                build_attempt=build_attempt, source_sha=source_sha,
                tree_sha=tree_sha, inventory_id=inventory_id,
                source_digest=source_digest, evidence_digest=evidence_digest,
                receipt_digest=receipt_digest, plan_digest=plan_digest,
                policy_digest=policy_digest, create=dict(create),
                create_digest=h(create), rows=rows,
                manifest_digest=h(list(order)),
                batch_digest=h([dict(r) for r in rows]),
                preview_digest="", note=note)
    return Preview(**{**p.__dict__, "preview_digest": p.digest()})


@dataclass(frozen=True)
class FormSubmission:
    """Only what the human typed; identity/time/history come from the EVENT."""
    schema: str
    preview_digest: str
    note: str
    confirm_phrase: str
    confirmation_id: str
    known_draft_id: str = ""
    known_missing: tuple = ()

    def object(self) -> dict:
        return {"schema": self.schema, "preview_digest": self.preview_digest,
                "note": self.note, "confirm_phrase": self.confirm_phrase,
                "confirmation_id": self.confirmation_id,
                "known_draft_id": self.known_draft_id,
                "known_missing": list(self.known_missing)}

    def digest(self) -> str:
        return h(self.object())


def display(preview: Preview) -> str:
    """Plain-text, read-only preview for the human (no writes)."""
    lines = [
        "pc26-lite-form-v2 read-only approval preview (NO RELEASE)",
        "owner=%s id=%s type=%s" % OWNER,
        "repository=%s id=%s version=%s tag=%s" % (
            preview.repository, preview.repository_id, preview.version, preview.tag),
        "build=%s attempt=%s source=%s tree=%s inventory=%s" % (
            preview.build_id, preview.build_attempt, preview.source_sha,
            preview.tree_sha, preview.inventory_id),
        "H(source)=%s" % preview.source_digest,
        "H(evidence)=%s" % preview.evidence_digest,
        "H(receipt)=%s" % preview.receipt_digest,
        "H(plan)=%s" % preview.plan_digest,
        "H(policy)=%s" % preview.policy_digest,
        "H(create)=%s" % preview.create_digest,
        "H(manifest)=%s" % preview.manifest_digest,
        "H(batch)=%s" % preview.batch_digest,
        "H(preview)=%s" % preview.preview_digest,
        "create: tag_name=%s draft=%s target_commitish=%s body-bytes=%d" % (
            preview.create["tag_name"], preview.create["draft"],
            preview.create["target_commitish"],
            len(preview.create["body"].encode("utf-8"))),
        "ordered 29 items (Lite included, SHA256SUMS.txt last):",
    ]
    lines += ["  %02d %s size=%d sha256=%s" % (
        r["order"], r["name"], r["size"], r["sha256"]) for r in preview.rows]
    lines += ["note=%s" % preview.note]
    return "\n".join(lines)
