#!/usr/bin/env python3
"""STRICT read-only run-identity contract for the explicit rehearsal R.

This is a DEDICATED read-only view, NOT a relaxation of the production
replay adapter. `form_producer.recover_callers` / `form_source.read_batch`
/ `fr.validate_source` / `ga._run` keep their exact production requirements
(`event=workflow_dispatch`, `path=fork-release.yml`, `head_branch=="v"+V`,
`_version_tuple > (0,24,6)`, `WriteAuthorization`). R is a BRANCH PUSH and
must NOT be made to satisfy them by forging a tag, an event, an approval or
a "either/or" relaxation; the two contracts are separated by TaskContext
identity (`fr.REHEARSAL_READ_TASK`) and `check_entry_scope`.

The coordinator-verified public run shape (historical FAILED run 52316915803,
attempt 1, used ONLY as a SHAPE/negative comparison, never to fabricate a
success and never written into production logic):
  workflow_id=471554973,
  name="Fork platforms rehearsal (explicit, no release)",
  path=".github/workflows/fork-platforms-rehearsal.yml",
  event="push", head_branch="wojzj57/photocraft-lite-distribution",
  repository.id=head_repository.id=1416703228.

`check_run_identity` verifies ONE run GET row against that strict rehearsal
identity plus the exact R build id/attempt/source SHA; `check_carriers`
verifies ALL 16 real REST carriers' `workflow_run` rows; `check_jobs`
verifies the exact 20 job names; `check_source_plan` re-verifies the
generated plan.source; `check_lite_provenance` verifies the Lite carrier's
ci-provenance identity. Every check fails closed with a short desensitised
reason (never full API content). No client, sender, credential, socket,
arbitrary URL, write path, tag claim, approval or publish here.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402

SCOPE = "read-only-rehearsal-readback-v1"
EVENT = "push"
WORKFLOW_PATH = ".github/workflows/fork-platforms-rehearsal.yml"
WORKFLOW_NAME = "Fork platforms rehearsal (explicit, no release)"
WORKFLOW_ID = "471554973"
HEAD_BRANCH = "wojzj57/photocraft-lite-distribution"
REHEARSAL_REF = "refs/heads/" + HEAD_BRANCH


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal readback: " + reason)


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        _refuse("REST GET file is unreadable")


def check_run_identity(run: dict, *, build_id: str, build_attempt: str,
                       source_sha: str, collecting: bool = False) -> None:
    """Check the same push attempt, with a separate phase-specific status."""
    if not isinstance(run, dict) or str(run.get("id")) != build_id:
        _refuse("run read-back is for another build")
    want = {"event": EVENT, "path": WORKFLOW_PATH,
            "name": WORKFLOW_NAME, "workflow_id": WORKFLOW_ID,
            "head_branch": HEAD_BRANCH, "head_sha": source_sha,
            "run_attempt": build_attempt}
    for k, v in want.items():
        if str(run.get(k, "")) != str(v):
            _refuse("run read-back differs on " + k)
    if build_attempt != "1":
        _refuse("rehearsal requires the first attempt")
    if collecting:
        if run.get("status") != "in_progress" or "conclusion" not in run \
                or run["conclusion"] is not None:
            _refuse("inventory collection requires the current in-progress run")
    elif run.get("status") != "completed" or run.get("conclusion") != "success":
        _refuse("rehearsal run is not a completed success")
    repo = run.get("repository") or {}
    head = run.get("head_repository") or {}
    if any(not isinstance(item, dict) or str(item.get("id")) != fr.REPOSITORY_ID
           or item.get("full_name") != fr.REPOSITORY for item in (repo, head)):
        _refuse("run repository identity differs")
    actor = run.get("actor") or {}
    if not isinstance(actor, dict) or (
            actor.get("login"), str(actor.get("id")), actor.get("type")) != (
            fr.ACTOR, fr.ACTOR_ID, fr.ACTOR_TYPE):
        _refuse("run actor is not the reviewed original operator")
    fr.check_workflow_calls(run.get("referenced_workflows"), head=source_sha,
                            ref=REHEARSAL_REF, shared_pin=fr.SHARED_PIN)


def check_carriers(arts: list, *, build_id: str, source_sha: str) -> None:
    """ALL 16 real REST carriers bound to R's branch push."""
    if not isinstance(arts, list) or len(arts) != 16:
        _refuse("artifact metadata is not the exact 16 carrier names")
    names = [a.get("name") for a in arts]
    if len(set(names)) != 16:
        _refuse("carrier names are not unique")
    for a in arts:
        wr = a.get("workflow_run") or {}
        if (str(wr.get("id")), str(wr.get("repository_id")),
                str(wr.get("head_repository_id")), wr.get("head_sha"),
                wr.get("head_branch")) != (
                build_id, fr.REPOSITORY_ID, fr.REPOSITORY_ID,
                source_sha, HEAD_BRANCH):
            _refuse("carrier workflow_run is not R's branch push")
        if a.get("expired") is not False or not a.get("expires_at"):
            _refuse("carrier has expired")


def check_carrier_names(arts: list, version: str, source_sha: str,
                        build_id: str, build_attempt: str) -> None:
    want = set(fr.expected_groups(version)) | {
        fr.lite_artifact_name(version, source_sha, build_id, build_attempt),
        fr.inventory_artifact_name(build_id),
        fr.parity_artifact_name(build_id),
        "contributor-snapshot-" + build_id + "-1"}
    if set(a.get("name") for a in arts) != want or len(want) != 16:
        _refuse("artifact metadata is not the exact 16 carrier names")


def check_jobs(jobs: list, *, build_id: str, build_attempt: str,
               source_sha: str) -> None:
    if not isinstance(jobs, list) or frozenset(
            j.get("name") for j in jobs) != fr.REHEARSAL_JOB_SET.expected:
        _refuse("job rows are not the exact rehearsal 20 job names")
    for j in jobs:
        if str(j.get("run_id")) != build_id \
                or str(j.get("run_attempt")) != build_attempt \
                or j.get("head_sha") != source_sha \
                or j.get("conclusion") != "success" \
                or j.get("status") != "completed":
            _refuse("job is not a real completed success of R")


def check_source_plan(src: dict, *, version: str, source_sha: str,
                      tree_sha: str, build_id: str, build_attempt: str,
                      upstream: dict | None = None,
                      tag_commit: str | None = None,
                      main_commit: str | None = None,
                      workflow_sha: str | None = None) -> None:
    if not isinstance(src, dict):
        _refuse("internal plan has no source block")
    want = {"repository": fr.REPOSITORY, "repository-id": fr.REPOSITORY_ID,
            "workflow-path": fr.WORKFLOW_PATH, "workflow-id": fr.WORKFLOW_ID,
            "F": source_sha, "Y": tree_sha, "V": version,
            "R": build_id, "B": build_attempt,
            "tag": "v" + version, "shared-pin": fr.SHARED_PIN,
            "prerelease": False}
    for k, v in want.items():
        if src.get(k) != v:
            _refuse("internal plan source differs on " + k)
    # U MUST equal the independently discovered upstream Release ID, obtained
    # by the exact version tag and cross-checked by the by-ID /releases/{U}
    # GET. A merely well-formed positive integer (e.g. 1) is NOT enough.
    U = fr.canonical_positive_id(src.get("U"), "plan U")
    if not isinstance(upstream, dict) or not upstream:
        _refuse("no independently discovered upstream Release read-back")
    if fr.canonical_positive_id(upstream.get("id"), "upstream Release id") != U \
            or upstream.get("tag_name") != "v" + version \
            or upstream.get("draft") is not False \
            or upstream.get("prerelease") is not False:
        _refuse("plan U differs from the independently discovered Release")
    published = str(upstream.get("published_at", ""))
    fr._utc(published)
    if not (published.endswith("Z") and len(published) == 20
            and published[10] == "T" and published[8:10].isdecimal()) \
            or src.get("published_at") != published:
        _refuse("plan published_at differs from the upstream Release GET")
    # T/M/workflow-sha are real GET facts, not merely 40-hex strings.
    if not fr.SHA1_RE.fullmatch(str(tag_commit or "")) \
            or src.get("T") != tag_commit:
        _refuse("plan T differs from the independently dereferenced tag commit")
    if not fr.SHA1_RE.fullmatch(str(main_commit or "")) \
            or src.get("M") != main_commit:
        _refuse("plan M differs from the independently discovered main commit")
    if not fr.SHA1_RE.fullmatch(str(workflow_sha or "")) \
            or src.get("workflow-sha") != workflow_sha:
        _refuse("plan workflow-sha differs from the M-anchored blob GET")


def check_lite_provenance(prov: dict, *, version: str, source_sha: str,
                          tree_sha: str, build_id: str, build_attempt: str) -> None:
    if not isinstance(prov, dict):
        _refuse("Lite provenance is not a real object")
    want = {"caller_github_repository": fr.REPOSITORY,
            "caller_github_repository_id": fr.REPOSITORY_ID,
            "caller_github_event_name": EVENT,
            "caller_github_ref": REHEARSAL_REF,
            "caller_github_sha": source_sha,
            "caller_github_run_id": build_id,
            "caller_github_run_attempt": build_attempt,
            "source-ref": REHEARSAL_REF, "source-sha": source_sha,
            "source-tree": tree_sha, "merge-sha": "",
            "event-name": EVENT, "run-id": build_id,
            "run-attempt": build_attempt, "version": version}
    for k, v in want.items():
        if k not in prov or prov[k] != v:
            _refuse("Lite provenance differs on " + k)


def check_all(*, run: dict, artifacts: list, jobs: list, plan: dict,
              provenance: dict, build_id: str, build_attempt: str,
              version: str, source_sha: str, tree_sha: str,
              upstream: dict | None = None, tag_commit: str | None = None,
              main_commit: str | None = None,
              workflow_sha: str | None = None,
              workflow: dict | None = None) -> dict:
    check_run_identity(run, build_id=build_id, build_attempt=build_attempt,
                       source_sha=source_sha)
    check_carriers(artifacts, build_id=build_id, source_sha=source_sha)
    check_carrier_names(artifacts, version, source_sha, build_id, build_attempt)
    check_jobs(jobs, build_id=build_id, build_attempt=build_attempt,
               source_sha=source_sha)
    check_source_plan(plan.get("source") if isinstance(plan, dict) else None,
                      version=version, source_sha=source_sha, tree_sha=tree_sha,
                      build_id=build_id, build_attempt=build_attempt,
                      upstream=upstream, tag_commit=tag_commit,
                      main_commit=main_commit, workflow_sha=workflow_sha)
    if fr.release_shared_pin(workflow, main=True) != plan["source"]["shared-pin"] \
            or workflow["sha"] != workflow_sha:
        _refuse("plan differs from the M-anchored workflow declaration")
    check_lite_provenance(provenance, version=version, source_sha=source_sha, tree_sha=tree_sha,
                          build_id=build_id, build_attempt=build_attempt)
    return {"scope": SCOPE, "event": EVENT, "path": WORKFLOW_PATH,
            "workflow-id": WORKFLOW_ID, "head-branch": HEAD_BRANCH,
            "carriers": len(artifacts), "jobs": len(jobs)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="strict rehearsal readback contract")
    for k in ("run", "artifacts", "jobs", "plan", "provenance",
              "build-id", "build-attempt", "version", "source-sha",
              "tree-sha", "out"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = ap.parse_args(argv)
    try:
        result = check_all(run=_load(Path(a.run)), artifacts=_load(Path(a.artifacts)),
                           jobs=_load(Path(a.jobs)), plan=_load(Path(a.plan)),
                           provenance=_load(Path(a.provenance)),
                           build_id=a.build_id, build_attempt=a.build_attempt,
                           version=a.version, source_sha=a.source_sha,
                           tree_sha=a.tree_sha)
        out = Path(a.out)
        if out.exists() or out.is_symlink():
            _refuse("output already exists")
        out.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
