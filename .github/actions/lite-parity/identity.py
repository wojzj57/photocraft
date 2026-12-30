#!/usr/bin/env python3
"""Pure, offline-first identity and strict-JSON checks for the parity action.

Release-gate CI tooling, not a packaging tool and not a product dependency:
it never builds, installs, unpacks product content, executes downloaded code,
or opens a network connection. Standard library only (Python 3.11+).

`parse_identity` binds the candidate's V/F/Y/R/B, the two immutable artifact
IDs and their outer digests to one approved production attempt. The strict
JSON reader rejects duplicate keys, matching the release-side inventory's
`_json` contract. `check_artifact_metadata` checks one REST artifact row by
ID against the same identity.
"""

from __future__ import annotations

import hashlib
import json
import re


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

# Fixed Fork release policy, mirrored from the reviewed release-side adapter.
REPOSITORY = "wojzj57/photocraft"
REPOSITORY_ID = "1416703228"
CONSUMER_COMMIT = "28abc4eda40322866b55efbfd4f17d4e26c61f5e"
CONSUMER_REPOSITORY = "wojzj57/ag-psd"
CONSUMER_LOCK_SHA256 = "c4da209d6efb580ef7fc4d08061a007a7d90ef8b44dc574ed9d7bc9ee797c921"
CONSUMER_PACKAGE_SHA256 = "390b812a886516e771608c2703aac4f82b566f40dde2c1bc6167db47a86bc9c0"
PRODUCTION_ATTEMPT = "1"

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)$")
SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")
SAFE_TAG_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$")

REQUIRED_KEYS = (
    "version", "head", "tree", "run-id", "run-attempt", "head-branch",
    "web-artifact-id", "lite-artifact-id", "web-artifact-sha256",
    "lite-artifact-sha256",
)
OPTIONAL_KEYS = ("web-artifact-name", "lite-artifact-name",
                 "web-zip-name", "lite-zip-name")


class Refuse(Exception):
    """A check failed: stop, report no success, write nothing remotely."""


def _check_sha1(v):
    if not isinstance(v, str) or not SHA1_RE.fullmatch(v):
        raise Refuse(f"invalid 40-digit Git SHA: {v!r}")


def _check_sha256(v):
    if not isinstance(v, str) or not SHA256_RE.fullmatch(v):
        raise Refuse(f"invalid bare SHA256: {v!r}")


def _check_decimal(v):
    if not isinstance(v, str) or not DECIMAL_RE.fullmatch(v):
        raise Refuse(f"invalid canonical decimal ID: {v!r}")


def bare_digest(digest):
    """Accept exactly one `sha256:` prefix followed by a bare 64-hex digest."""
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise Refuse("artifact digest is not a sha256: digest")
    bare = digest[len("sha256:"):]
    _check_sha256(bare)
    return bare


def json_loads(text: str) -> dict:
    """Parse one JSON object, rejecting duplicate keys and trailing data."""
    def hook(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise Refuse(f"duplicate JSON key: {k!r}")
            out[k] = v
        return out
    try:
        doc = json.loads(text, object_pairs_hook=hook)
    except (ValueError, TypeError) as exc:
        raise Refuse(f"invalid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise Refuse("JSON document is not an object")
    return doc


def parse_identity(values: dict) -> dict:
    """Bind every identity field to one attempt and derive the fixed names."""
    if not isinstance(values, dict):
        raise Refuse("identity is not an object")
    unknown = set(values) - set(REQUIRED_KEYS) - set(OPTIONAL_KEYS)
    if unknown:
        raise Refuse(f"unknown identity field: {sorted(unknown)!r}")
    for k in REQUIRED_KEYS:
        if k not in values:
            raise Refuse(f"missing identity field: {k}")
    if not isinstance(values["version"], str) or not SEMVER_RE.fullmatch(values["version"]):
        raise Refuse(f"invalid SemVer version: {values['version']!r}")
    _check_sha1(values["head"])
    _check_sha1(values["tree"])
    _check_decimal(values["run-id"])
    _check_decimal(values["run-attempt"])
    if values["run-attempt"] != PRODUCTION_ATTEMPT:
        raise Refuse("production parity is only defined for B=1")
    if not isinstance(values["head-branch"], str) or \
            not SAFE_TAG_RE.fullmatch(values["head-branch"]) or \
            "v" + values["version"] != values["head-branch"]:
        raise Refuse("head-branch is not this version's exact tag")
    for k in ("web-artifact-id", "lite-artifact-id"):
        _check_decimal(values[k])
    for k in ("web-artifact-sha256", "lite-artifact-sha256"):
        _check_sha256(values[k])
    if values["web-artifact-id"] == values["lite-artifact-id"]:
        raise Refuse("Web and Lite artifact IDs must be distinct")
    if values["web-artifact-sha256"] == values["lite-artifact-sha256"]:
        raise Refuse("Web and Lite outer digests must be distinct")

    out = dict(values)
    out["web-artifact-name"] = "release-web"
    out["lite-artifact-name"] = (
        f"lite-{out['version']}-{out['head'][:12]}-{out['run-id']}-{out['run-attempt']}")
    out["web-zip-name"] = f"photocraft-web-{out['version']}.zip"
    out["lite-zip-name"] = f"photocraft-lite-{out['version']}.zip"
    for k in OPTIONAL_KEYS:
        if k in values and values[k] != out[k]:
            raise Refuse(f"explicit {k} disagrees with the derived identity")
    return out


def check_lite_carrier(members: dict, ident: dict, *, event_name: str) -> dict:
    """Bind all four members to the parsed job identity, never to their own claims."""
    version, head, tree = ident["version"], ident["head"], ident["tree"]
    run_id, run_attempt = ident["run-id"], ident["run-attempt"]
    artifact_name = f"lite-{version}-{head[:12]}-{run_id}-{run_attempt}"
    if ident["lite-artifact-name"] != artifact_name:
        raise Refuse("Lite artifact name differs from the run identity")

    # lite.yml checks out the PR tip, but GITHUB_SHA and GITHUB_REF describe
    # its merge. Branch pushes and tag dispatches have no merge commit.
    branch = ident["head-branch"]
    if event_name == "pull_request":
        source_ref = branch
        caller_ref = f"refs/pull/{ident['pr-number']}/merge"
        merge_sha = caller_sha = ident["merge-sha"]
    elif event_name in ("push", "workflow_dispatch"):
        prefix = "refs/heads/" if event_name == "push" else "refs/tags/"
        source_ref = caller_ref = prefix + branch
        merge_sha = ""
        caller_sha = head
    else:
        raise Refuse("unexpected Lite caller event")

    zip_name = f"photocraft-lite-{version}.zip"
    sidecar_name = zip_name + ".sha256"
    expected = {zip_name, sidecar_name, "ci-provenance.json", "verification.json"}
    if set(members) != expected:
        raise Refuse("Lite carrier does not have exactly the reviewed four files")
    zip_bytes = members[zip_name]
    if not isinstance(zip_bytes, bytes) or not zip_bytes:
        raise Refuse("Lite carrier ZIP is empty")
    digest = _sha256_bytes(zip_bytes)
    sidecar = members[sidecar_name].decode("utf-8")
    if sidecar.strip() != f"{digest}  {zip_name}" or "\r" in sidecar:
        raise Refuse("Lite sidecar does not match the real ZIP digest")
    prov = json_loads(members["ci-provenance.json"].decode("utf-8"))
    verdict = json_loads(members["verification.json"].decode("utf-8"))
    checks = {
        "artifact-name": artifact_name, "zip-name": zip_name,
        "zip-sha256": digest, "version": version,
        "source-sha": head, "source-tree": tree,
        "merge-sha": merge_sha, "run-id": run_id,
        "run-attempt": run_attempt, "event-name": event_name, "source-ref": source_ref,
        "caller_github_repository": REPOSITORY, "caller_github_repository_id": REPOSITORY_ID,
        "caller_github_event_name": event_name, "caller_github_ref": caller_ref,
        "caller_github_sha": caller_sha, "caller_github_run_id": run_id,
        "caller_github_run_attempt": run_attempt,
    }
    for k, v in checks.items():
        if k not in prov or prov[k] != v:
            raise Refuse(f"Lite provenance disagrees on {k}")
    if verdict.get("schema") != 1 or verdict.get("version") != version or \
            verdict.get("head") != head or verdict.get("tree") != tree:
        raise Refuse("Lite verification report is not bound to H/Y/V")
    source = verdict.get("source")
    if not isinstance(source, dict) or source.get("kind") != "git" or \
            source.get("commit") != head or source.get("tree") != tree:
        raise Refuse("Lite verification report is not the same real Git source")
    v = verdict.get("verification")
    if not isinstance(v, dict) or v.get("errors") or \
            not isinstance(v.get("checks"), list) or not v["checks"] or \
            any(not isinstance(c, dict) or c.get("pass") is not True
                for c in v["checks"]):
        raise Refuse("Lite verification report has no real all-pass checks")
    summary = v.get("summary")
    if not isinstance(summary, dict) or summary.get("failed") != 0 or \
            summary.get("passed") != summary.get("total") or \
            not isinstance(summary.get("total"), int) or summary["total"] <= 0:
        raise Refuse("Lite verification summary is not an all-pass record")
    zinfo = verdict.get("zip")
    if not isinstance(zinfo, dict) or zinfo.get("sha256") != digest or \
            zinfo.get("bytes") != len(zip_bytes):
        raise Refuse("Lite verification zip record does not match the ZIP")
    return {"zip-sha256": digest, "zip-bytes": len(zip_bytes),
            "sidecar-sha256": _sha256_bytes(members[sidecar_name]),
            "provenance-sha256": _sha256_bytes(members["ci-provenance.json"]),
            "verification-sha256": _sha256_bytes(members["verification.json"])}


def check_cli_acceptance(verdict: dict, zip_bytes: bytes, version: str) -> None:
    """Bind the report's cliAcceptance record to the real product ZIP bytes.

    Pure parse/check over the outer verification.json and the bounded ZIP
    reader. Nothing from the ZIP is executed, and the report is not a trust
    anchor: its digests must equal the real inner bytes we read here.
    """
    import zipio
    entries = zipio.read_zip(zip_bytes, max_total=64 * 1024 * 1024)
    root = f"photocraft-lite-{version}/"
    cli = verdict.get("cliAcceptance")
    if not isinstance(cli, dict):
        raise Refuse("verification.json has no cliAcceptance record")
    if type(cli.get("schema")) is not int or cli["schema"] != 1 \
            or cli.get("version") != version:
        raise Refuse("cliAcceptance schema/version is not bound to this package")
    for key, name in (("wasmSha256", "ag-psd-photocraft_bg.wasm"),
                      ("packageJsonSha256", "package.json"),
                      ("entrySha256", "photocraft-lite.mjs"),
                      ("cmdSha256", "photocraft-lite.cmd"),
                      ("launcherSha256", "photocraft-lite")):
        val = cli.get(key)
        if not isinstance(val, str) or not re.fullmatch(r"[0-9a-f]{64}", val) \
                or val != hashlib.sha256(entries[root + name]).hexdigest():
            raise Refuse(f"cliAcceptance {key} does not match the real ZIP member")
    if cli.get("errors") != []:
        raise Refuse("cliAcceptance has errors")
    checks, cases, summary = cli.get("checks"), cli.get("cases"), cli.get("summary")
    if not isinstance(checks, list) or not checks or \
            any(not isinstance(c, dict) or c.get("pass") is not True or
                not isinstance(c.get("name"), str) or not c["name"].strip() or
                (("detail" in c) and not isinstance(c["detail"], str))
                for c in checks) or \
            len({c["name"] for c in checks}) != len(checks):
        raise Refuse("cliAcceptance checks are not a real all-pass list")
    if not isinstance(cases, list) or not cases or \
            any(not isinstance(c, dict) or
                not isinstance(c.get("label"), str) or not c["label"].strip() or
                not isinstance(c.get("category"), str) or not c["category"].strip() or
                type(c.get("exit")) is not int or c["exit"] == 0
                for c in cases) or \
            len({c["label"] for c in cases}) != len(cases):
        raise Refuse("cliAcceptance cases are not a real non-successful negative list")
    total, passed, failed = (summary.get(k) if isinstance(summary, dict) else None
                             for k in ("total", "passed", "failed"))
    if any(type(x) is not int for x in (total, passed, failed)) or total <= 0 \
            or total != len(checks) or passed != total or failed != 0:
        raise Refuse("cliAcceptance summary is not a real integer all-pass record")


def check_artifact_metadata(meta: dict, ident: dict, role: str) -> None:
    """One REST artifact row must be this run's exact immutable artifact."""
    if role not in ("web", "lite"):
        raise Refuse("unknown artifact role")
    if not isinstance(meta, dict):
        raise Refuse("artifact metadata is not an object")
    if str(meta.get("id")) != ident[f"{role}-artifact-id"]:
        raise Refuse(f"{role} artifact ID does not match the trusted ID")
    if meta.get("name") != ident[f"{role}-artifact-name"]:
        raise Refuse(f"{role} artifact name does not match the reviewed name")
    if meta.get("expired") is not False or not isinstance(meta.get("expires_at"), str) \
            or not meta["expires_at"]:
        raise Refuse(f"{role} artifact is expired or has no expiry")
    if not isinstance(meta.get("size_in_bytes"), int) or \
            isinstance(meta["size_in_bytes"], bool) or meta["size_in_bytes"] <= 0:
        raise Refuse(f"{role} artifact size is invalid")
    if bare_digest(meta.get("digest")) != ident[f"{role}-artifact-sha256"]:
        raise Refuse(f"{role} artifact outer digest does not match the trusted digest")
    wr = meta.get("workflow_run")
    if not isinstance(wr, dict):
        raise Refuse(f"{role} artifact has no workflow_run identity")
    expected = {"id": ident["run-id"], "head_sha": ident["head"],
                "head_branch": ident["head-branch"],
                "repository_id": REPOSITORY_ID,
                "head_repository_id": REPOSITORY_ID}
    for k, v in expected.items():
        if str(wr.get(k)) != v:
            raise Refuse(f"{role} artifact is from another run, repo or commit on {k}")
