#!/usr/bin/env python3
"""GET-only originals binder for the read-only rehearsal collection step.

This is an INTERNAL step of exactly one fixed reviewed workflow. It takes the
same-run REST artifact/job arrays (already produced by the reviewed `gh api`
GET step) and a local directory of the REALLY DOWNLOADED carrier archives
(`actions/download-artifact` by immutable ID), then independently recomputes
every byte digest. It writes the reviewed identity document and the originals
document that `rehearsal_inventory.py` consumes; it does NOT run the pure
generator, does NOT predict the finalizer's success and does NOT claim the
16th carrier's future REST ID/digest.

Strict checks: exact 15 carrier names (12 groups + Lite + parity + the real
contributor snapshot), distinct immutable IDs, REST digest/size/expiry/
workflow_run ownership, exact 20 job names with the finalizer as the only
in_progress row, and exactly the 28 publishable flat members whose bytes are
hashed from the downloaded archives. No network client, token, credential,
write permission, environment, service, production task, tag/PR semantics or
publish path. Any missing, foreign, duplicated, tampered, expired or
cross-batch input refuses with a nonzero status and writes no success file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402
import rehearsal_inventory as ri  # noqa: E402
import rehearsal_credits as rcred  # noqa: E402
import rehearsal_readback as rr  # noqa: E402

SCOPE = ri.SCOPE


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal originals: " + reason)


def _rows(path: Path) -> list:
    def no_dup(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                _refuse("duplicate key in the REST rows")
            seen.add(k)
        return dict(pairs)
    try:
        obj = json.loads(path.read_text(encoding="utf-8"),
                         object_pairs_hook=no_dup)
    except (OSError, ValueError, TypeError) as e:
        _refuse("REST rows are unreadable: " + str(e))
    if not isinstance(obj, list):
        _refuse("REST rows are not an array")
    return obj


def build(rows: list, jobs: list, env: dict, download_dir: Path) -> tuple[dict, dict]:
    """Bind the exact R identity and 28 real byte fingerprints."""
    with tempfile.TemporaryDirectory(dir=download_dir.parent) as tmp:
        return _build(rows, jobs, env, download_dir, Path(tmp))


def _build(rows, jobs, env, download_dir, scratch):
    for k in ("VERSION", "SOURCE_SHA", "TREE_SHA", "GITHUB_RUN_ID",
              "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_ID", "LITE_ID",
              "LITE_NAME", "LITE_DIGEST"):
        if not env.get(k):
            _refuse("reviewed workflow env has no " + k)
    if env["GITHUB_REPOSITORY"] != fr.REPOSITORY \
            or env["GITHUB_REPOSITORY_ID"] != fr.REPOSITORY_ID:
        _refuse("wrong repository or repository ID")
    groups = fr.expected_groups(env["VERSION"])
    lite = fr.lite_artifact_name(env["VERSION"], env["SOURCE_SHA"],
                                 env["GITHUB_RUN_ID"], "1")
    parity = fr.parity_artifact_name(env["GITHUB_RUN_ID"])
    inv = fr.inventory_artifact_name(env["GITHUB_RUN_ID"])
    want = set(groups) | {lite, parity, ri.CONTRIBUTOR(env["GITHUB_RUN_ID"])}
    if len(rows) != 15 or {r.get("name") for r in rows} != want or inv in {
            r.get("name") for r in rows}:
        _refuse("artifact metadata is not the exact 15 rehearsal carriers")
    if len({str(r.get("id")) for r in rows}) != 15:
        _refuse("carrier IDs are not distinct")
    meta = {}
    for r in rows:
        wr = r.get("workflow_run") or {}
        bare = str(r.get("digest", "")).removeprefix("sha256:")
        if (r.get("expired") is not False or not r.get("expires_at")
                or not fr.SHA256_RE.fullmatch(bare)
                or not isinstance(r.get("size_in_bytes"), int)
                or r["size_in_bytes"] <= 0
                or not fr.DECIMAL_RE.fullmatch(str(r.get("id")))):
            _refuse("carrier REST row is not a real live artifact")
        if (str(wr.get("id")), str(wr.get("repository_id")),
                str(wr.get("head_repository_id")), wr.get("head_sha")) != (
                env["GITHUB_RUN_ID"], fr.REPOSITORY_ID, fr.REPOSITORY_ID,
                env["SOURCE_SHA"]):
            _refuse("carrier REST row is from another run, repo or commit")
        meta[r["name"]] = r
    if env["LITE_NAME"] != lite or str(meta[lite]["id"]) != env["LITE_ID"] \
            or str(meta[lite]["digest"]).removeprefix("sha256:") != env["LITE_DIGEST"]:
        _refuse("Lite REST row differs from the verified job output")
    # Exact 20-name job contract; the finalizer is the one in_progress row.
    if frozenset(j.get("name") for j in jobs) != fr.REHEARSAL_JOB_SET.expected:
        _refuse("job rows are not the exact rehearsal job names")
    for j in jobs:
        if j.get("name") == ri.FINALIZER:
            if j.get("status") != "in_progress" or j.get("conclusion") is not None:
                _refuse("finalizer is not the one in_progress role")
        elif j.get("status") != "completed" or j.get("conclusion") != "success":
            _refuse("prerequisite job is not a real success")
    # 28 publishable members, hashed from the REALLY downloaded archives.
    fingerprints, seen_ids = {}, set()
    web = f"photocraft-web-{env['VERSION']}.zip"
    lite_zip = f"photocraft-lite-{env['VERSION']}.zip"
    products = {}
    for name in sorted(want):
        r = meta[name]
        aid = str(r["id"])
        if aid in seen_ids:
            _refuse("same immutable ID bound twice")
        seen_ids.add(aid)
        outer = download_dir / (aid + ".zip")
        if outer.is_symlink() or not outer.is_file():
            _refuse("real downloaded archive is missing: " + name)
        with outer.open("rb") as stream:
            got = hashlib.file_digest(stream, "sha256").hexdigest()
        if got != str(r["digest"]).removeprefix("sha256:") \
                or outer.stat().st_size != r["size_in_bytes"]:
            _refuse("downloaded bytes differ from the REST digest/size")
        with zipfile.ZipFile(outer, "r") as zf:
            infos = zf.infolist()
            if name in groups:
                ri.check_platform_members(infos, groups[name])
            elif name == lite:
                expect = {lite_zip, lite_zip + ".sha256",
                          "ci-provenance.json", "verification.json"}
                if len(infos) != len(expect) or {i.filename for i in infos} != expect:
                    _refuse("carrier flat member set mismatch: " + name)
                fr.check_lite_declared_sizes({i.filename: i.file_size for i in infos})
            elif name == parity:
                fr.check_declared_members(infos, frozenset({"parity.json"}))
            else:  # contributor snapshot (input only, no publishable asset)
                # The reviewed upload-artifact strips the parent directory
                # for a single file: the real ZIP has a flat contributors.json
                # member, not contributors/contributors.json.
                expect = {"contributors.json"}
                fr.check_declared_members(infos, frozenset(expect))
            # Validate paths, types, CRC, sizes and hashes in chunks. Only the
            # two inner product ZIPs need temporary files for bounded Wasm reads.
            members = ga.outer_members(outer)
            for key, (size, digest) in members.items():
                if key in (web, lite_zip):
                    path = scratch / key
                    if ga.stream_asset(zf, zf.getinfo(key), path) != (size, digest):
                        _refuse("streamed product differs from its verified bytes: " + key)
                    products[key] = ga.AssetHandle(key, path, size, digest)
                if name == lite and key == "ci-provenance.json":
                    rr.check_lite_provenance(
                        fr._json(zf.read(key).decode("utf-8")), version=env["VERSION"],
                        source_sha=env["SOURCE_SHA"], tree_sha=env["TREE_SHA"],
                        build_id=env["GITHUB_RUN_ID"], build_attempt="1")
                if key == "contributors.json":
                    # SHARED pure contract with the completed-run read view:
                    # exact reviewed snapshot object, schema=1, repo/head/
                    # branch bound to the independently verified R identity,
                    # non-empty legal contributor records. No personal data
                    # is emitted or kept (only counts/reasons).
                    try:
                        rcred.check_contributor_snapshot(
                            zf.read(key), repo=fr.REPOSITORY,
                            head=env["SOURCE_SHA"],
                            branch="wojzj57/photocraft-lite-distribution")
                    except fr.Refuse as e:
                        raise ga.ApiRefuse("rehearsal originals: " + str(e)) from None
                if name in groups or key in (lite_zip, lite_zip + ".sha256"):
                    if key in fingerprints:
                        _refuse("asset streamed twice")
                    fingerprints[key] = {"bytes": size, "sha256": digest}
            if name == parity:
                parity_raw = zf.read("parity.json")
    want28 = set(fr.expected_asset_names(env["VERSION"])) - {fr.SHA256SUMS_NAME}
    if set(fingerprints) != want28 or len(fingerprints) != 28:
        _refuse("originals are not the reviewed 28-file matrix")
    # The parity report and its six independently recomputed digests.
    report, digests = ri.verify_parity_products(
        parity_raw, snapshot={"artifacts": rows}, handles=products, version=env["VERSION"],
        head=env["SOURCE_SHA"], tree=env["TREE_SHA"], run_id=env["GITHUB_RUN_ID"],
        workdir=scratch)
    identity = {"scope": SCOPE, "version": env["VERSION"],
                "head": env["SOURCE_SHA"], "tree": env["TREE_SHA"],
                "run-id": env["GITHUB_RUN_ID"], "run-attempt": "1",
                "repository": fr.REPOSITORY,
                "ref": "refs/heads/wojzj57/photocraft-lite-distribution",
                "event-name": "push", "actor": fr.ACTOR, "actor-id": "44139210",
                "workflow": "Fork platforms rehearsal (explicit, no release)",
                "artifacts": sorted(rows, key=lambda r: r["name"]),
                "jobs": sorted(jobs, key=lambda j: j.get("name", ""))}
    # The REAL uploaded parity.json member bytes (with its canonical trailing
    # LF) are the ONLY digest basis. The report dict is derived FROM them,
    # never re-serialized: `report.canonical_bytes` writes a trailing LF while
    # a bare json.dumps would not, so two serializations would produce two
    # different parity SHA256 values and break the completed-run read-back.
    import base64 as _b64
    originals = {"fingerprints": fingerprints, "digests": digests,
                 "parity-report": report,
                 "parity-raw-bytes": _b64.b64encode(parity_raw).decode("ascii")}
    return identity, originals


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="GET-only rehearsal originals binder")
    for k in ("rows", "jobs", "identity-out", "originals-out", "download-dir"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = ap.parse_args(argv)
    try:
        identity, originals = build(_rows(Path(a.rows)), _rows(Path(a.jobs)),
                                    dict(os.environ), Path(a.download_dir))
        for path, obj in ((Path(a.identity_out), identity),
                          (Path(a.originals_out), originals)):
            if path.exists() or path.is_symlink():
                _refuse("output already exists: " + path.name)
            path.write_text(json.dumps(obj, sort_keys=True), encoding="utf-8")
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError,
            zipfile.BadZipFile, zlib.error) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"scope": SCOPE, "carriers": len(identity["artifacts"]),
                      "assets": len(originals["fingerprints"])}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
