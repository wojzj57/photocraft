#!/usr/bin/env python3
"""T0/T1 shared ORIGINALS contract aligned with the delivered reader (r6).

NO network, NO credentials, NO writes, NO execution of downloaded content.

The in-repo author's FREEZEN reader is `form_source.read_batch(...).object()`
(`form-source/r3/REPORT.md` §3/§5). This consumer-side module declares the
ONE structured directory that the formal entries may consume:

  originals.json : a `BatchOriginal.object()` dict
                   (create_fields{6}, assets[29 with order/name/bytes/sha256,
                    SHA256SUMS.txt last], groups{12->26}, handles_verified,
                    build_id/build_attempt/version/source_sha/tree_sha,
                    history, history_complete, history_unavailable)
  history.json   : the SAME `history` record set (6-key rows)

Only ARCHIVED VERIFIED ORIGINALS may generate the preview or be compared:
`expected_assets` is NOT the received list; `assets` comes from
`ga.build_handles`/`canonical_fingerprints` verification.
`history_complete=False` means the history is UNVERIFIED (the real
`form_source.read_batch` shape), never a trusted empty set: the checklist
may be DISPLAYED read-only, but `run_form.py` refuses the confirmation.

`load_originals()` refuses missing/unreadable/incomplete/inconsistent data,
so a preview without verified originals cannot display a usable code.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

DEC = re.compile(r"^(0|[1-9][0-9]*)$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
UTC = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
REPOSITORY = "wojzj57/photocraft"
REPOSITORY_ID = "1416703228"
CREATE_KEYS = frozenset({"tag_name", "target_commitish", "name", "body",
                         "draft", "prerelease"})
ASSET_KEYS = frozenset({"order", "name", "bytes", "sha256"})
BATCH_KEYS = frozenset({
    "build_id", "build_attempt", "version", "source_sha", "tree_sha",
    "create_fields", "assets", "groups", "handles_verified", "history",
    "history_complete", "history_unavailable"})
HISTORY_ROW_KEYS = frozenset({"confirmation_id", "approved_at", "run_id",
                              "run_attempt", "preview_digest",
                              "attestation_digest"})


from form_check import Refuse  # single reviewed exception type


def _dec(v, label):
    if type(v) is not str or not DEC.fullmatch(v):
        raise Refuse(label + " is not a decimal")
    return v


def _sha(v, label):
    if type(v) is not str or not HEX40.fullmatch(v):
        raise Refuse(label + " is not a full sha")
    return v


def load_originals(d: Path) -> dict:
    """Read the reviewed caller's BatchOriginal; hard refuse on any defect."""
    if not d.is_dir():
        raise Refuse("reviewed originals directory is missing")
    src, hist = d / "originals.json", d / "history.json"
    for p in (src, hist):
        if p.is_symlink() or not p.is_file():
            raise Refuse("reviewed caller produced no verified originals")
    try:
        obj = json.loads(src.read_text(encoding="utf-8"))
        rows = json.loads(hist.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise Refuse("reviewed originals are unreadable") from None
    if type(obj) is not dict or set(obj) != BATCH_KEYS:
        raise Refuse("originals have missing or invented fields")
    _dec(obj["build_id"], "build_id")
    if obj["build_attempt"] != "1":
        raise Refuse("original build attempt is not 1")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", str(obj["version"])):
        raise Refuse("originals version is not plain SemVer")
    _sha(obj["source_sha"], "source_sha"); _sha(obj["tree_sha"], "tree_sha")
    # Only ARCHIVED VERIFIED ORIGINALS: handles_verified must be True and
    # assets must be the 29 real AssetHandle-derived rows, not expected names.
    if obj["handles_verified"] is not True:
        raise Refuse("originals are not archived verified handles")
    if type(obj["create_fields"]) is not dict \
            or set(obj["create_fields"]) != CREATE_KEYS:
        raise Refuse("originals create_fields are not the six reviewed keys")
    if obj["create_fields"]["draft"] is not True \
            or obj["create_fields"]["target_commitish"] != obj["source_sha"] \
            or obj["create_fields"]["tag_name"] != "v" + obj["version"]:
        raise Refuse("originals create_fields are not this exact draft")
    if type(obj["assets"]) is not list or len(obj["assets"]) != 29:
        raise Refuse("originals do not carry the complete 29-row received list")
    names = []
    for i, r in enumerate(obj["assets"]):
        if type(r) is not dict or set(r) != ASSET_KEYS:
            raise Refuse("asset row has an unreviewed shape")
        if type(r["order"]) is not int or r["order"] != i \
                or type(r["bytes"]) is not int or r["bytes"] <= 0 \
                or not HEX64.fullmatch(str(r["sha256"])):
            raise Refuse("asset row is not a verified handle")
        names.append(r["name"])
    if len(set(names)) != 29 or names[-1] != "SHA256SUMS.txt":
        raise Refuse("assets are not the ordered 29 with sums last")
    if type(obj["groups"]) is not dict or len(obj["groups"]) != 12 \
            or sum(len(v) for v in obj["groups"].values()) != 26:
        raise Refuse("groups are not the 12-group/26-file matrix")
    # The REAL read_batch reports history_complete=False (READ_ENDPOINTS has
    # no consumed-confirmation history GET producer). Accept that ONLY as an
    # explicitly UNVERIFIED history for the READ-ONLY checklist: the form
    # entry must still refuse any history-dependent approval. Never turn an
    # unverified history into an "empty" or trusted one.
    if obj["history_complete"] is False:
        if type(obj["history_unavailable"]) is not str \
                or not obj["history_unavailable"]:
            raise Refuse("unverified history has no explicit reason")
        if obj["history"] not in ([], ()) or rows not in ([], ()):
            raise Refuse("unverified history is not an empty UNVERIFIED set")
        return obj
    if obj["history_complete"] is not True or obj["history_unavailable"] is not False:
        raise Refuse("originals history availability is unreviewed")
    if type(obj["history"]) is not list or type(rows) is not list \
            or [dict(r) for r in obj["history"]] != rows:
        raise Refuse("history record set differs from the originals")
    for r in rows:
        if type(r) is not dict or set(r) != HISTORY_ROW_KEYS:
            raise Refuse("history row has an unreviewed shape")
        for k in HISTORY_ROW_KEYS:
            if type(r[k]) is not str or not r[k]:
                raise Refuse("history row has an empty field")
        if not UTC.fullmatch(r["approved_at"]):
            raise Refuse("history row has no reliable UTC")
    return obj
