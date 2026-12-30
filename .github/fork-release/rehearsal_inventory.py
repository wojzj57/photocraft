#!/usr/bin/env python3
"""READ-ONLY collection-phase finalizer of the explicit no-publish rehearsal R.

This is an INTERNAL module for exactly one fixed reviewed workflow. It does
NOT reuse `fr.INVENTORY_COLLECTION`/`NEW_TASK_JOB_SET`/`SAME_RUN_DRAFT`,
`ga.collect_first_handles`, `fr.validate_source`, `fr.check_first_collection_jobs`,
`fr.collect_first_inventory` or `ga.WriteAuthorization`: those are the
production same-run-write/approval chain, whose tag/PR/trusted-record/
21-name semantics are unchanged. The fixed read-only context here is
`fr.REHEARSAL_COLLECTION` (completed-run-readonly, exact 19 rehearsal job
names, phase=inventory-collection, NO approval_source/write_job).

Inputs are supplied by the reviewed workflow job's GET-only step:
  * `--identity` : the exact R identity (V/F/Y/R/B, repository/ref/event/
                   actor/workflow, 15 REST artifact rows with immutable IDs,
                   digests, sizes, expiry and workflow_run ownership);
  * `--originals`: the REAL bytes' independently recomputed 28 name ->
                   {"bytes", "sha256"} rows, one per publishable asset,
                   produced by the workflow's immutable-ID download/byte
                   verification step, plus the six reviewed parity digests
                   and the real parity.json bytes;
  * `--source`   : main workflow contents and verified attempt references
                   from rehearsal_source.py, used only for validation;
  * `--out`      : fresh directory for the ONE generated inventory carrier.

Only pure shared functions are used: `fr.sums_from_fingerprints`,
`fr.expected_asset_names`, `fr.expected_groups`, `fr.lite_artifact_name`,
`fr.parity_artifact_name`, `fr.inventory_artifact_name`,
`ga.canonical_fingerprints` and `fr.rehearsal_first_pass` -> the shared
pure `fr._first_pass_data` (identical algorithm to production's
`fr.generate_first_pass`). 28 fingerprints come from the real originals; the
canonical plan.json, SHA256SUMS.txt and 29 ordered assets are GENERATED,
never supplied as a pre-known answer. The finalizer NEVER predicts its own
success, never self-references a future inventory ID/digest, runs no client,
inherits no token, and writes only into `--out`.

The 16th carrier `fork-inventory-<R>-1` is uploaded afterwards by the
reviewed `actions/upload-artifact` step (runtime toolkit credentials, NOT
`actions: write`). Only after that upload does its real REST ID/digest exist;
the completed-run read side (`form_producer.recover_callers` /
`form_source.read_batch`) checks exactly 16 carriers. No write permission,
environment, secret, service, publish, tag, PR, `workflow_dispatch`, cloud
evaluation or history claim here. A missing, foreign, duplicated, tampered,
expired, cross-batch, wrong-count or out-of-order input refuses with a
nonzero status and writes no success carrier.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402

SCOPE = "read-only-rehearsal-collection-v1"
CONTRIBUTOR = lambda run: "contributor-snapshot-" + run + "-1"
FINALIZER = "Collect inventory carrier (read-only)"


def _sha(value, label):
    """One real 40-hex Git object SHA with the reviewed exact error."""
    if not isinstance(value, str) or not fr.SHA1_RE.fullmatch(value):
        _refuse(label + " is not a 40-hex Git object")
    return value


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal collection: " + reason)


def _load(path: Path) -> dict:
    try:
        obj = fr._json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, UnicodeError):
        _refuse("input is unreadable: " + path.name)
    if not isinstance(obj, dict):
        _refuse("input is not an object: " + path.name)
    return obj


def check_collection_scope(doc: dict, originals: dict,
                           view: dict | None = None) -> tuple[fr.Source, dict]:
    """Exact 15 carriers, 20 job names, real prerequisites, no prior receipt."""
    if doc.get("scope") != SCOPE:
        _refuse("identity is not the fixed read-only rehearsal collection")
    for k in ("version", "head", "tree", "run-id", "run-attempt", "repository",
              "ref", "event-name", "actor", "actor-id", "workflow"):
        if k not in doc:
            _refuse("identity has no " + k)
    if (doc["repository"], doc["ref"], doc["event-name"], doc["actor"],
            doc["actor-id"], doc["workflow"], doc["run-attempt"]) != (
            fr.REPOSITORY, "refs/heads/wojzj57/photocraft-lite-distribution",
            "push", fr.ACTOR, "44139210",
            "Fork platforms rehearsal (explicit, no release)", "1"):
        _refuse("identity is not the reviewed branch-push rehearsal R")
    for k in ("head", "tree"):
        if not isinstance(doc[k], str) or not fr.SHA1_RE.fullmatch(doc[k]):
            _refuse("identity " + k + " is not a real 40-hex SHA")
    for k in ("run-id",):
        if not isinstance(doc[k], str) or not fr.DECIMAL_RE.fullmatch(doc[k]):
            _refuse("identity " + k + " is not a real external ID")
    fr._check_version(doc["version"])
    # The REAL, GET-verified upstream/workflow facts come from the dedicated
    # read-only source view (rehearsal_source.py), never from defaults or a
    # fixture. Without it, `_source_from_plan` would refuse on an empty tag;
    # with it, plan.source carries only facts that were cross-checked against
    # the reviewed upstream Release/tag/Git GETs and this exact R identity.
    # No production event/ref/tag claim is made for R itself.
    if not isinstance(view, dict) or view.get("scope") != SCOPE:
        _refuse("collection has no reviewed read-only source view")
    for k in ("version", "head", "tree", "run-id", "run-attempt", "U", "T",
              "M", "workflow-sha", "published_at", "tag", "prerelease",
              "workflow-path", "workflow-id", "shared-pin"):
        if k not in view:
            _refuse("source view has no " + k)
    if (view["version"], view["head"], view["tree"], view["run-id"],
            view["run-attempt"], view["tag"], view["prerelease"],
            view["workflow-path"], view["workflow-id"],
            view["shared-pin"]) != (
            doc["version"], doc["head"], doc["tree"], doc["run-id"],
            doc["run-attempt"], "v" + doc["version"], False,
            fr.WORKFLOW_PATH, fr.WORKFLOW_ID, fr.SHARED_PIN):
        _refuse("source view is not bound to this exact R")
    definition = view.get("workflow-contents")
    if fr.release_shared_pin(definition, main=True) != view["shared-pin"] \
            or definition["sha"] != view["workflow-sha"]:
        _refuse("source view disagrees with its anchored workflow")
    fr.check_workflow_calls(view.get("referenced-workflows"), head=doc["head"],
                            ref=doc["ref"], shared_pin=view["shared-pin"])
    fr.canonical_positive_id(view["U"], "source view U")
    for k in ("T", "M", "workflow-sha"):
        _sha(view[k], "source view " + k)
    fr._utc(view["published_at"])
    s = fr.Source(repository=fr.REPOSITORY,
                  repository_id=fr.REPOSITORY_ID,
                  version=doc["version"], source_sha=doc["head"],
                  tree_sha=doc["tree"], run_id=doc["run-id"],
                  run_attempt=doc["run-attempt"], event="push",
                  ref_type="branch",
                  tag=view["tag"], prerelease=view["prerelease"],
                  upstream_release_id=str(view["U"]),
                  upstream_commit=view["T"],
                  fork_main_commit=view["M"],
                  workflow_sha=view["workflow-sha"],
                  workflow_path=view["workflow-path"],
                  workflow_id=view["workflow-id"],
                  shared_pin=view["shared-pin"],
                  published_at=view["published_at"],
                  verdicts=fr.REHEARSAL_JOB_SET.verdicts)
    arts = doc.get("artifacts")
    if not isinstance(arts, list) or len(arts) != 15:
        _refuse("collection needs exactly the 15 REST carriers")
    names = [a.get("name") for a in arts]
    if len(set(names)) != 15:
        _refuse("carrier names are not unique")
    groups = fr.expected_groups(s.version)
    lite = fr.lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    parity = fr.parity_artifact_name(s.run_id)
    inv = fr.inventory_artifact_name(s.run_id)
    want = set(groups) | {lite, parity, CONTRIBUTOR(s.run_id)}
    if set(names) != want or inv in names:
        _refuse("artifact metadata is not the exact 15 rehearsal carriers")
    for a in arts:
        wr = a.get("workflow_run") or {}
        bare = str(a.get("digest", "")).removeprefix("sha256:")
        if (a.get("expired") is not False or not a.get("expires_at")
                or not fr.SHA256_RE.fullmatch(bare)
                or not isinstance(a.get("size_in_bytes"), int)
                or a["size_in_bytes"] <= 0
                or not isinstance(a.get("id"), (int, str))
                or not fr.DECIMAL_RE.fullmatch(str(a["id"]))):
            _refuse("carrier REST row is not a real live artifact")
        if (str(wr.get("id")), str(wr.get("repository_id")),
                str(wr.get("head_repository_id")), wr.get("head_sha")) != (
                s.run_id, fr.REPOSITORY_ID, fr.REPOSITORY_ID, s.source_sha):
            _refuse("carrier REST row is from another run, repo or commit")
    jobs = doc.get("jobs")
    if not isinstance(jobs, list) or frozenset(
            j.get("name") for j in jobs) != fr.REHEARSAL_JOB_SET.expected:
        _refuse("job rows are not the exact rehearsal job names")
    # Every prerequisite role is a real success; the finalizer itself is the
    # one in_progress row. No draft/write job, no predicted self-success.
    for j in jobs:
        name, st = j.get("name"), j.get("status")
        if name == FINALIZER:
            if st != "in_progress" or j.get("conclusion") is not None:
                _refuse("finalizer is not the one in_progress role")
        elif st != "completed" or j.get("conclusion") != "success":
            _refuse("prerequisite job is not a real success: " + str(name))
    if s.plan_sha256 is not None or s.inventory_id or s.inventory_outer_sha256 \
            or s.sums_sha256 or s.parity_sha256:
        _refuse("first collection must not carry a prior inventory receipt")
    # Real originals: exactly 28 independent byte/digest rows, one per asset.
    fps = originals.get("fingerprints")
    want28 = set(fr.expected_asset_names(s.version)) - {fr.SHA256SUMS_NAME}
    if not isinstance(fps, dict) or set(fps) != want28 or len(fps) != 28:
        _refuse("originals are not the reviewed 28-file matrix")
    for n, row in fps.items():
        fr._check_asset_name(n)
        if not isinstance(row, dict) or type(row.get("bytes")) is not int \
                or row["bytes"] <= 0 or not isinstance(row.get("sha256"), str) \
                or not fr.SHA256_RE.fullmatch(row["sha256"]):
            _refuse("original fingerprint is not a real row: " + n)
    report = originals.get("parity-report")
    cases = report.get("cases") if isinstance(report, dict) else None
    if not isinstance(report, dict) or report.get("passed") is not True \
            or not isinstance(cases, list) or len(cases) != len(fr.PARITY_CASE_NAMES):
        _refuse("parity report is not a real seven-case pass")
    # ONE serialization口径: the uploaded parity.json member's RAW bytes are
    # the sole digest basis (report.canonical_bytes includes a trailing LF).
    # Re-serializing the dict without that LF would produce a second SHA256
    # and break first-pass vs completed-run read-back. Never strip/rewrite.
    import base64 as _b64
    raw_text = originals.get("parity-raw-bytes")
    if not isinstance(raw_text, str):
        _refuse("originals have no real uploaded parity.json bytes")
    try:
        raw = _b64.b64decode(raw_text, validate=True)
    except (ValueError, TypeError):
        _refuse("uploaded parity.json bytes are not valid base64")
    if not raw or not raw.endswith(b"\n") or raw.count(b"\n") != 1 \
            or raw.find(b"\n") != len(raw) - 1:
        _refuse("uploaded parity.json is not one canonical line")
    import json as _json
    if _json.loads(raw.decode("utf-8")) != report:
        _refuse("parity report differs from its real uploaded bytes")
    if report.get("web-artifact-id") != str(_meta(doc, "release-web")["id"]) \
            or report.get("lite-artifact-id") != str(_meta(doc, lite)["id"]):
        _refuse("parity report does not name this run's real Web/Lite IDs")
    evidence = originals.get("digests")
    if not isinstance(evidence, dict):
        _refuse("originals have no independently recomputed digests")
    import parity_evidence as pe
    for k in pe.DIGEST_FIELDS:
        fr._check_sha256(evidence.get(k))
    if evidence["web-zip-sha256"] != fps[f"photocraft-web-{s.version}.zip"]["sha256"] \
            or evidence["lite-zip-sha256"] != fps[f"photocraft-lite-{s.version}.zip"]["sha256"]:
        _refuse("parity digests disagree with the real product ZIP bytes")
    for k in pe.DIGEST_FIELDS:
        if report.get(k) != evidence[k]:
            _refuse("parity report disagrees with the real input on " + k)
    return s, {"report": report, "cases": cases, "evidence": evidence,
               "fingerprints": fps}


def _meta(doc, name):
    got = [a for a in doc["artifacts"] if a["name"] == name]
    if len(got) != 1:
        _refuse("archive name is not unique in REST metadata")
    return got[0]


def check_platform_members(infos, expected):
    """Only the reviewed platform filenames get the per-asset budget."""
    return fr.check_declared_members(
        infos, frozenset(expected), per_member={key: ga.MAX_UPLOAD_READ for key in expected},
        total_limit=8 * 1024**3)


def verify_parity_products(raw: bytes, *, snapshot, handles, version, head, tree,
                           run_id, workdir) -> tuple[dict, dict]:
    """Use the two bound product files, never the report itself, as module evidence."""
    if not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        _refuse("uploaded parity.json is not one canonical line")
    report = fr._json(raw.decode("utf-8"))
    if not isinstance(report, dict) or report.get("passed") is not True:
        _refuse("parity report is not a real seven-case pass")
    web = handles[f"photocraft-web-{version}.zip"]
    lite = handles[f"photocraft-lite-{version}.zip"]
    web_row = _meta(snapshot, "release-web")
    lite_row = _meta(snapshot, fr.lite_artifact_name(version, head, run_id, "1"))
    expected = {"version": version, "head": head, "tree": tree, "run-id": run_id,
                "run-attempt": "1", "web-artifact-id": str(web_row["id"]),
                "lite-artifact-id": str(lite_row["id"])}
    if any(report.get(k) != v for k, v in expected.items()):
        _refuse("parity report is not bound to this run and its Web/Lite artifacts")
    return report, fr.pe.verify_digests(
        report, web_artifact_sha256=web_row["digest"].removeprefix("sha256:"),
        lite_artifact_sha256=lite_row["digest"].removeprefix("sha256:"),
        web_zip_sha256=web.sha256, lite_zip_sha256=lite.sha256,
        web_zip_path=web.path, lite_zip_path=lite.path, version=version, workdir=workdir)


def compose(*, identity: Path, originals: Path, source: Path | None,
            out: Path, task: fr.TaskContext = fr.REHEARSAL_COLLECTION) -> dict:
    """Read-only collection: exact scope -> real bytes -> generated plan/sums."""
    if task is not fr.REHEARSAL_COLLECTION:
        _refuse("collection needs the fixed read-only rehearsal task")
    doc, orig = _load(identity), _load(originals)
    view = _load(source) if source is not None else None
    s, real = check_collection_scope(doc, orig, view)
    lite = fr.lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    parity = fr.parity_artifact_name(s.run_id)
    # 13 platform + Lite archive rows from the exact REST metadata, in the
    # reviewed order; the parity carrier becomes the 15th (pa) row.
    groups = fr.expected_groups(s.version)
    archive_rows = []
    for name in sorted(groups):
        a = _meta(doc, name)
        archive_rows.append({"role": "platform", "artifact-id": str(a["id"]),
                             "name": name, "bytes": a["size_in_bytes"],
                             "sha256": str(a["digest"]).removeprefix("sha256:"),
                             "expires_at": a["expires_at"],
                             "members": sorted(groups[name])})
    la = _meta(doc, lite)
    archive_rows.append({"role": "lite", "artifact-id": str(la["id"]),
                         "name": lite, "bytes": la["size_in_bytes"],
                         "sha256": str(la["digest"]).removeprefix("sha256:"),
                         "expires_at": la["expires_at"],
                         "members": sorted(["photocraft-lite-" + s.version + ".zip",
                                            "photocraft-lite-" + s.version + ".zip.sha256",
                                            "ci-provenance.json", "verification.json"])})
    pa = _meta(doc, parity)
    class _Parity:
        artifact_id = str(pa["id"])
        name = parity
        size_in_bytes = pa["size_in_bytes"]
        digest = str(pa["digest"]).removeprefix("sha256:")
        expires_at = pa["expires_at"]
    # `observed` contains ONLY real prerequisite verdicts; the finalizer's
    # own success never appears (no predicted completion).
    observed = tuple(j["name"] + ":success" for j in doc["jobs"]
                     if j.get("name") != FINALIZER)
    if not observed or FINALIZER + ":success" in observed:
        _refuse("collection must not predict its own success")
    # The EXACT uploaded parity.json member bytes (trailing LF included),
    # not a re-serialization: one digest口径 from production to read-back.
    import base64 as _b64
    report_bytes = _b64.b64decode(orig["parity-raw-bytes"], validate=True)
    first = fr.rehearsal_first_pass(
        s, doc, real["fingerprints"], archive_rows, _Parity(),
        report_bytes, real["report"], real["cases"], real["evidence"],
        task=task, observed=observed)
    # The 29th handle is the GENERATED sums file, not a downloaded artifact.
    if out.exists() or out.is_symlink():
        _refuse("report-out already contains a success report")
    out.mkdir(parents=True, exist_ok=True)
    with (out / "plan.json").open("xb") as f:
        f.write(first["plan_bytes"])
    with (out / "SHA256SUMS.txt").open("xb") as f:
        f.write(first["sums"])
    return {"plan": first["plan"], "plan_bytes": first["plan_bytes"],
            "sums": first["sums"], "fingerprints": first["fingerprints"],
            "plan-sha256": first["plan-sha256"],
            "sums-sha256": first["sums-sha256"],
            "parity-sha256": first["parity-sha256"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="read-only rehearsal inventory finalizer")
    for k in ("identity", "originals", "out"):
        ap.add_argument("--" + k, dest=k, required=True)
    ap.add_argument("--source", dest="source", default=None)
    a = ap.parse_args(argv)
    try:
        result = compose(identity=Path(a.identity), originals=Path(a.originals),
                         source=Path(a.source) if a.source else None,
                         out=Path(a.out))
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"scope": SCOPE, "assets": len(result["fingerprints"]),
                      "plan-sha256": result["plan-sha256"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
