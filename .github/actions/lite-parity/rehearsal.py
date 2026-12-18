#!/usr/bin/env python3
"""Explicit, specialized PR-rehearsal identity and output contract.

This module is ONLY reachable through the action's `mode: pr-rehearsal`
input or `gate.py rehearsal`. It never relaxes `identity.parse_identity`:
production still requires the exact version tag and the `release-web` name.
The rehearsal derives its own artifact names, checks its own REST metadata and
writes only `rehearsal.json` with `releaseEligible: false`. The ZIP/consumer/
case verification algorithm stays in `entrypoint.py`, `parity.mjs`,
`zipio.py` and `report.py` — there is exactly one implementation.
"""

from __future__ import annotations

import hashlib

import identity

REHEARSAL_SCOPE = "pr-rehearsal"
REHEARSAL_FILE = "rehearsal.json"
HEAD_BRANCH = "wojzj57/photocraft-lite-rehearsal-pr-2"
EVENT_NAME = "pull_request"
REQUIRED_KEYS = (
    "scope", "event-name", "repository", "repository-id", "actor",
    "head-branch", "head", "tree", "merge-sha", "pr-number",
    "version", "run-id", "run-attempt",
    "web-artifact-id", "lite-artifact-id",
    "web-artifact-sha256", "lite-artifact-sha256",
)


class Refuse(identity.Refuse):
    """A PR-rehearsal identity check failed."""


def parse_identity(values: dict) -> dict:
    """Bind one same-repo PR event to H/Y/P/V/R/B and two artifact IDs."""
    if not isinstance(values, dict):
        raise Refuse("rehearsal identity is not an object")
    unknown = set(values) - set(REQUIRED_KEYS)
    if unknown:
        raise Refuse(f"unknown rehearsal identity field: {sorted(unknown)!r}")
    missing = [k for k in REQUIRED_KEYS if k not in values]
    if missing:
        raise Refuse(f"missing rehearsal identity field: {missing!r}")
    if values["scope"] != REHEARSAL_SCOPE:
        raise Refuse("rehearsal scope is not pr-rehearsal")
    if values["event-name"] != EVENT_NAME:
        raise Refuse("rehearsal is not a pull_request event")
    if values["repository"] != identity.REPOSITORY:
        raise Refuse("rehearsal is not in the reviewed same repository")
    if values["repository-id"] != identity.REPOSITORY_ID:
        raise Refuse("rehearsal repository ID does not match")
    if values["actor"] != "wojzj57":
        raise Refuse("rehearsal actor is not the reviewed actor")
    if values["head-branch"] != HEAD_BRANCH:
        raise Refuse("rehearsal is not the dedicated head branch")
    identity.SEMVER_RE.fullmatch(values["version"]) or \
        _refuse("invalid rehearsal SemVer version")
    identity._check_sha1(values["head"])
    identity._check_sha1(values["tree"])
    identity._check_sha1(values["merge-sha"])
    if len({values["head"], values["tree"], values["merge-sha"]}) != 3:
        raise Refuse("H, Y and P must be three distinct Git identities")
    for k in ("pr-number", "run-id", "run-attempt"):
        identity._check_decimal(values[k])
    if values["pr-number"] == "0" or values["run-attempt"] != identity.PRODUCTION_ATTEMPT:
        raise Refuse("rehearsal needs a real PR number and B=1")
    for k in ("web-artifact-id", "lite-artifact-id"):
        identity._check_decimal(values[k])
    for k in ("web-artifact-sha256", "lite-artifact-sha256"):
        identity._check_sha256(values[k])
    if values["web-artifact-id"] == values["lite-artifact-id"]:
        raise Refuse("Web and Lite artifact IDs must be distinct")
    if values["web-artifact-sha256"] == values["lite-artifact-sha256"]:
        raise Refuse("Web and Lite outer digests must be distinct")
    out = dict(values)
    h12 = out["head"][:12]
    v, r, b = out["version"], out["run-id"], out["run-attempt"]
    out["web-artifact-name"] = f"rehearsal-web-{v}-{h12}-{r}-{b}"
    out["lite-artifact-name"] = f"lite-{v}-{h12}-{r}-{b}"
    out["evidence-artifact-name"] = f"rehearsal-parity-{h12}-{r}-{b}"
    out["web-zip-name"] = f"photocraft-web-{v}.zip"
    out["lite-zip-name"] = f"photocraft-lite-{v}.zip"
    return out


def _refuse(message):
    raise Refuse(message)


def check_artifact_metadata(meta: dict, ident: dict, role: str) -> None:
    """One REST row must be this PR run's exact immutable artifact."""
    if role not in ("web", "lite"):
        raise Refuse("unknown artifact role")
    if not isinstance(meta, dict):
        raise Refuse("artifact metadata is not an object")
    if str(meta.get("id")) != ident[f"{role}-artifact-id"]:
        raise Refuse(f"{role} artifact ID does not match the rehearsal ID")
    if meta.get("name") != ident[f"{role}-artifact-name"]:
        raise Refuse(f"{role} artifact name does not match the rehearsal name")
    if meta.get("expired") is not False or not isinstance(meta.get("expires_at"), str) \
            or not meta["expires_at"]:
        raise Refuse(f"{role} artifact is expired or has no expiry")
    if not isinstance(meta.get("size_in_bytes"), int) or \
            isinstance(meta["size_in_bytes"], bool) or meta["size_in_bytes"] <= 0:
        raise Refuse(f"{role} artifact size is invalid")
    if identity.bare_digest(meta.get("digest")) != ident[f"{role}-artifact-sha256"]:
        raise Refuse(f"{role} artifact outer digest does not match the rehearsal digest")
    wr = meta.get("workflow_run")
    if not isinstance(wr, dict):
        raise Refuse(f"{role} artifact has no workflow_run identity")
    expected = {"id": ident["run-id"], "head_sha": ident["head"],
                "head_branch": HEAD_BRANCH,
                "repository_id": identity.REPOSITORY_ID,
                "head_repository_id": identity.REPOSITORY_ID}
    for k, v in expected.items():
        if str(wr.get(k)) != v:
            raise Refuse(f"{role} artifact is from another run, repo or commit on {k}")


def build_rehearsal(values: dict, algorithm: dict, digests: dict) -> dict:
    """One independent-schema diagnostic; never a production parity.json."""
    ident = parse_identity(values)
    if not isinstance(algorithm, dict) or algorithm.get("passed") is not True:
        raise Refuse("rehearsal needs a real passed algorithm result")
    if not isinstance(digests, dict):
        raise Refuse("rehearsal needs a digest record")
    return {
        "schema": "pr-rehearsal-1",
        "scope": REHEARSAL_SCOPE,
        "releaseEligible": False,
        "version": ident["version"], "head": ident["head"],
        "tree": ident["tree"], "merge-sha": ident["merge-sha"],
        "pr-number": ident["pr-number"],
        "run-id": ident["run-id"], "run-attempt": ident["run-attempt"],
        "web-artifact-id": ident["web-artifact-id"],
        "lite-artifact-id": ident["lite-artifact-id"],
        "web-artifact-name": ident["web-artifact-name"],
        "lite-artifact-name": ident["lite-artifact-name"],
        "evidence-artifact-name": ident["evidence-artifact-name"],
        "digests": dict(digests),
        "algorithm": dict(algorithm),
    }


def canonical_bytes(doc: dict) -> bytes:
    import json
    return json.dumps(doc, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8") + b"\n"
