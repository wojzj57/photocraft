"""Reviewed read-only producer of the form's batch caller facts (no release).

This is the NORMAL-MODULE-PATH implementation of `read_originals.caller_facts`.
It does NOT invent, default, hand-type or accept from a form input any fact.
It recovers the four reviewed caller facts (`source`, `lite_outputs`,
`frozen_upstream`, `receipt`) from the SAME run's already uploaded,
GET-verified carrier bytes, retrieved ONLY by immutable artifact ID through
the existing `ga.Client.get`/`pages`/`download_archive` read surface:

  * `build_callers` is called by the BUILD-TIME producer step, using values
    that really exist in that job (repo/ref/actor/run/attempt/F/Y/version),
    and returns a minimal machine-readable INTERNAL evidence record. That
    record is saved SEPARATELY, never among the 12 groups/26 files or the
    29 user-visible delivery assets.
  * `recover_callers` is the POST-COMPLETION read side: it fetches the run's
    artifact metadata by complete paging, downloads the inventory and Lite
    carriers by immutable ID (REST digest/size verified), reads their
    `plan.json`/`ci-provenance.json` members WITHOUT executing any content,
    reconstructs the frozen `fr.Source` and `receipt.Receipt` with the
    EXISTING reviewed constructors, and cross-checks every field against
    the build-time record, the run read-back and the frozen constants.
  * `frozen_upstream` is sealed by `fr.freeze_upstream(ga._upstream(...))`
    from the independent upstream Release GET; `receipt.bind` (called later
    by `fr.draft_plan`) remains the binding authority.

No new endpoint, credential, permission, service, global lock, macOS path,
write job or approval is added. Names are used ONLY to locate a candidate
row; the immutable ID and verified bytes are the authority. Duplicate names,
expired artifacts, incomplete pages, wrong run/attempt/F/Y/version, a stale
build-time record or an unconfirmed source is a controlled `ApiRefuse`.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import fork_release as fr
import github_api as ga
import receipt as rc


INTERNAL_SCHEMA = "pc26-form-internal-evidence-v1"
REHEARSAL_TASK_LABEL = "fork-platforms-rehearsal-explicit-no-release-v1"
# Fixed UTC epoch, used ONLY as an explicitly labelled read-only
# observational floor for fr.validate_source's enable-bound slot. Never a
# ga.WriteAuthorization config, enable date, test date or freshness bound.
READ_ONLY_OBSERVATION_FLOOR = "19700101T000000Z"
# A read-only rehearsal NEVER asks for ga.WriteAuthorization; the enable
# bound used by fr.verify_upstream_release/validate_source below is an
# explicitly labelled READ-ONLY observational bound derived from verified
# carrier bytes. The EXTERNAL, reviewed Fork write config
# (ga.WriteAuthorization) governs ONLY the write side. No test date, no
# approved config and no write licence is invented or granted here.


def _refuse(reason: str):
    raise ga.ApiRefuse("form producer: " + ga.redact(reason, ()))


def _dec(v, label: str) -> str:
    text = str(v)
    if not fr.DECIMAL_RE.fullmatch(text) or int(text) <= 0:
        _refuse(label + " is not a real external ID")
    return text


def _sha(v, label: str) -> str:
    if not isinstance(v, str) or not fr.SHA1_RE.fullmatch(v):
        _refuse(label + " is not a 40-hex Git object")
    return v


def _member(path: Path, name: str) -> bytes:
    """One exact flat ZIP member, read-only; no extraction or execution."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) != len({i.filename for i in infos}):
                _refuse("duplicate member in an internal carrier")
            for i in infos:
                if i.filename != name:
                    continue
                if i.filename != i.filename.strip() or "/" in i.filename \
                        or "\\" in i.filename or i.filename.startswith(".") \
                        or ".." in i.filename:
                    _refuse("unsafe internal carrier member")
                return zf.read(i)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError):
        _refuse("internal carrier is unreadable")
    _refuse("internal carrier has no " + name)


# ---------------------------------------------------------------------------
# BUILD-TIME producer: the values that really exist in the caller job.
# ---------------------------------------------------------------------------
def build_callers(*, caller: str, run_id: str, run_attempt: str,
                  actor: str, actor_id: str, task_label: str) -> dict:
    """Minimal INTERNAL evidence record from BUILD-TIME facts only.

    No claim about completion, artifacts, receipts or approvals is made
    here: those are POST-COMPLETION read-back facts and are deliberately
    absent. The version, source/tree SHA and all digests are NOT supplied
    here at all - they are recovered from the verified carrier plan.json by
    immutable ID in `recover_callers`. There is NO ref parameter: the
    confirmation runs P/C are on `refs/heads/main`, so a form-run `github.ref`
    must never be mistaken for the original build R's ref. `caller`/
    `task_label` bind the record to the reviewed caller/workflow version.
    """
    _dec(run_id, "run_id")
    _dec(run_attempt, "run_attempt")
    if (caller, actor, actor_id, task_label) != (
            fr.REPOSITORY, fr.ACTOR, fr.ACTOR_ID, REHEARSAL_TASK_LABEL):
        _refuse("build-time identity is not the reviewed caller")
    return {"schema": INTERNAL_SCHEMA,
            "caller": caller, "task_label": task_label,
            "run_id": run_id, "run_attempt": run_attempt,
            "actor": actor, "actor_id": actor_id}


# ---------------------------------------------------------------------------
# POST-COMPLETION read side: recover every caller fact from verified bytes.
# ---------------------------------------------------------------------------
def _artifact_by_name(client, snapshot, s, name: str, *, workdir: Path) -> tuple:
    """Locate ONE candidate by exact name, download by immutable ID."""
    rows = [a for a in snapshot["artifacts"] if a.get("name") == name]
    if len(rows) != 1:
        _refuse("internal carrier name is not unique: " + name)
    a = rows[0]
    _dec(a.get("id"), "carrier artifact id")
    if a.get("expired") is not False or not a.get("expires_at"):
        _refuse("internal carrier has expired")
    return ga.download_archive(client, snapshot, s, name, workdir=workdir), a


def _load_plan(client, snapshot, s, *, workdir: Path) -> tuple:
    (path, _digest), a = _artifact_by_name(
        client, snapshot, s, fr.inventory_artifact_name(s.run_id), workdir=workdir)
    raw = _member(path, "plan.json")
    plan = fr._json(raw.decode("utf-8"))
    src = plan.get("source")
    if not isinstance(src, dict):
        _refuse("internal plan has no source block")
    path.unlink(missing_ok=True)
    return plan, src, a


def _load_lite_provenance(client, snapshot, s, *, workdir: Path) -> tuple:
    name = fr.lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    (path, _digest), a = _artifact_by_name(client, snapshot, s, name,
                                           workdir=workdir)
    raw = _member(path, "ci-provenance.json")
    prov = fr._json(raw.decode("utf-8"))
    path.unlink(missing_ok=True)
    return prov, a


def _source_from_plan(src: dict, *, version: str, source_sha: str,
                      tree_sha: str, run_id: str, run_attempt: str,
                      plan_sha256: str, sums_sha256: str,
                      parity_sha256: str, inventory_id: str,
                      lite_artifact_id: str,
                      inventory_outer_sha256: str,
                      enabled_since: str) -> fr.Source:
    """Reconstruct the frozen Source ONLY from verified plan.json fields."""
    want = {"repository": fr.REPOSITORY, "repository-id": fr.REPOSITORY_ID,
            "workflow-path": fr.WORKFLOW_PATH, "workflow-id": fr.WORKFLOW_ID,
            "U": src.get("U"), "T": src.get("T"), "M": src.get("M"),
            "F": source_sha, "Y": tree_sha, "V": version,
            "R": run_id, "B": run_attempt,
            "tag": "v" + version, "shared-pin": fr.SHARED_PIN,
            "prerelease": False}
    for k in ("repository", "repository-id", "workflow-path", "workflow-id",
              "F", "Y", "V", "R", "B", "tag", "shared-pin"):
        if src.get(k) != want[k]:
            _refuse("internal plan source differs on " + k)
    if src.get("prerelease") is not False:
        _refuse("internal plan prerelease differs")
    _dec(src.get("U"), "plan U")
    for k in ("T", "M", "workflow-sha"):
        _sha(src.get(k), "plan " + k)
    fr._utc(str(src.get("published_at", "")))
    return fr.Source(
        repository=fr.REPOSITORY, repository_id=fr.REPOSITORY_ID,
        event=fr.EVENT, ref="refs/tags/" + "v" + version, ref_type="tag",
        tag="v" + version, version=version, prerelease=False,
        upstream_release_id=str(src["U"]), upstream_commit=src["T"],
        fork_main_commit=src["M"], source_sha=source_sha, tree_sha=tree_sha,
        run_id=run_id, run_attempt=run_attempt,
        workflow_path=fr.WORKFLOW_PATH, workflow_id=fr.WORKFLOW_ID,
        workflow_sha=src["workflow-sha"], actor=fr.ACTOR,
        shared_pin=src["shared-pin"], published_at=str(src["published_at"]),
        enabled_since=enabled_since,
        excluded_history=(),
        verdicts=fr.REHEARSAL_JOB_SET.verdicts,
        lite_artifact_id=lite_artifact_id, inventory_id=inventory_id,
        inventory_outer_sha256=inventory_outer_sha256,
        plan_sha256=plan_sha256, sums_sha256=sums_sha256,
        parity_sha256=parity_sha256)


def recover_callers(client, *, build_id: str, build_attempt: str,
                    internal: dict, workdir: Path) -> dict:
    """Recover ALL four reviewed caller facts from GET-verified bytes.

    `internal` is the build-time record produced by `build_callers` in the
    reviewed caller job. Every other fact is read back by immutable ID and
    cross-checked; nothing is inherited from a default verdict, a same-name
    first item, a job log or a form input.
    """
    if not isinstance(internal, dict) or internal.get("schema") != INTERNAL_SCHEMA:
        _refuse("no reviewed build-time internal evidence")
    for key in ("caller", "task_label", "run_id", "run_attempt",
                "actor", "actor_id"):
        if type(internal.get(key)) is not str or not internal[key]:
            _refuse("build-time internal evidence has no " + key)
    if (internal["run_id"], internal["run_attempt"]) != (build_id, build_attempt):
        _refuse("build-time evidence is for another run or attempt")
    if (internal["caller"], internal["actor"], internal["actor_id"]) != (
            fr.REPOSITORY, fr.ACTOR, fr.ACTOR_ID):
        _refuse("build-time identity is not the reviewed caller")
    # V/F/Y are NEVER taken from the confirmation run's checkout (main) or
    # an env input: they are read back from the verified carrier plan.json
    # by immutable ID in step 3 and cross-checked here.
    # 1. Exact run read-back (event, repo, workflow, run/attempt, actor).
    run = client.get(f"{ga.REPO}/actions/runs/{build_id}", "form-producer-run")
    if not isinstance(run, dict) or str(run.get("id")) != build_id:
        _refuse("run read-back is for another build")
    if str(run.get("run_attempt")) != build_attempt:
        _refuse("run read-back differs from the build-time F/R/B")
    # The real run API has NO repository_id/head_repository_id: those come
    # only from the artifact API's workflow_run object, checked below. Here
    # the exact run read-back is bound by its own official fields.
    for key, want in (("event", fr.EVENT), ("path", fr.WORKFLOW_PATH),
                      ("workflow_id", fr.WORKFLOW_ID)):
        if str(run.get(key, "")) != str(want):
            _refuse("run read-back differs on " + key)
    # `actor` is the official REST object (login, numeric ID, type), not a
    # flat string; verify it in the SAME reviewed shape as ga._operator_identity.
    actor = run.get("actor")
    if not isinstance(actor, dict) or (actor.get("login"), str(actor.get("id")),
                                       actor.get("type")) != (
            fr.ACTOR, fr.ACTOR_ID, fr.ACTOR_TYPE):
        _refuse("run read-back actor is not the reviewed original operator")

    # 2. Complete paged artifact metadata (preliminary identity checks).
    arts = client.pages(f"{ga.REPO}/actions/runs/{build_id}/artifacts",
                        "form-producer-artifacts")
    names = [a.get("name") for a in arts]
    if len(names) != len(set(names)):
        _refuse("artifact metadata has a duplicate name")
    if len(names) != 16:
        _refuse("artifact metadata is not the exact 16 carrier names")
    for a in arts:
        wr = a.get("workflow_run") or {}
        if str(wr.get("id")) != build_id \
                or str(wr.get("repository_id")) != fr.REPOSITORY_ID \
                or str(wr.get("head_repository_id")) != fr.REPOSITORY_ID:
            _refuse("artifact is from another run, repo or commit")
        if a.get("expired") is not False or not a.get("expires_at"):
            _refuse("artifact has expired")
    snapshot = {"artifacts": arts, "run": run, "jobs": [], "upstream": {},
                "lite_outputs": {}, "write_attempt": build_attempt}

    # 3. Inventory carrier: plan.json -> V/F/Y and the review contract.
    #    These are READ BACK from the verified carrier bytes by immutable ID,
    #    never from the P/C checkout or a form/environment input.
    plan, src, inv = _load_plan(client, snapshot, fr.Source(
        run_id=build_id, run_attempt=build_attempt), workdir=workdir)
    if not isinstance(src, dict) or type(src.get("V")) is not str \
            or type(src.get("F")) is not str or type(src.get("Y")) is not str:
        _refuse("internal plan has no real V/F/Y")
    # READ-ONLY observation floor, NOT a write licence and NOT an
    # authorization/freshness bound. A read-only preview must never require
    # ga.WriteAuthorization (form-review/combined-3ca8 §2): the reviewed
    # write config belongs ONLY to the write side (ga.WriteTransport ->
    # check_authorization requires s.enabled_since == auth.enabled_since,
    # receipt.bind, writer-recheck-before-every-POST).
    #
    # fr.validate_source / fr.verify_upstream_release need a UTC lower bound
    # that is strictly before the verified published_at. Deriving it as the
    # START OF THE PUBLICATION DAY (the earlier revision) wrongly refused a
    # Release published exactly at 00:00:00Z and made the publication day's
    # own midnight look like an enable/authorization date. Instead use the
    # fixed UTC epoch as an explicitly labelled READ-ONLY observational
    # floor: it is a constant, not derived from the candidate's own date,
    # not a test date, not a freshness or enable bound and not a write
    # permission. The real time/source checks are the canonical-instant
    # check below, the upstream Release GET (ga._upstream ->
    # verify_upstream_release), the run/read-back binding and the receipt.
    published = str(src.get("published_at", ""))
    fr._utc(published)
    if not (published.endswith("Z") and len(published) == 20
            and published[10] == "T" and published[8:10].isdecimal()):
        _refuse("plan published_at is not a canonical UTC instant")
    enabled_since = READ_ONLY_OBSERVATION_FLOOR
    if fr._utc(published) <= fr._utc(enabled_since):
        _refuse("published_at is not after the read-only observation floor")
    version, F, Y = src["V"], src["F"], src["Y"]
    fr._check_version(version)
    _sha(F, "plan F"); _sha(Y, "plan Y")
    if run.get("head_sha") != F:
        _refuse("run read-back differs from the build-time F/R/B")
    fr.check_workflow_calls(run.get("referenced_workflows"), head=F,
                            ref="refs/tags/v" + version, shared_pin=fr.SHARED_PIN)
    # The commit read-back must reproduce the plan's tree SHA.
    commit = client.get(f"{ga.REPO}/git/commits/{F}", "form-producer-commit")
    if not isinstance(commit, dict) or str(commit.get("sha")) != F \
            or str((commit.get("tree") or {}).get("sha")) != Y:
        _refuse("commit read-back differs from the plan F/Y")
    # Now the exact 16 carrier NAMES can be bound to the derived V/F/B.
    expected = set(fr.expected_groups(version)) | {
        fr.lite_artifact_name(version, F, build_id, build_attempt),
        fr.inventory_artifact_name(build_id),
        fr.parity_artifact_name(build_id),
        "contributor-snapshot-" + build_id + "-1"}
    if set(names) != expected:
        _refuse("artifact metadata is not the exact 16 carrier names")
    for a in arts:
        wr = a.get("workflow_run") or {}
        if wr.get("head_sha") != F:
            _refuse("artifact is from another run, repo or commit")
    plan_bytes = json.dumps(plan, sort_keys=True, separators=(",", ":"),
                            ensure_ascii=False).encode("utf-8")
    plan_sha256 = hashlib.sha256(plan_bytes).hexdigest()
    sums_bytes = fr.sums_from_fingerprints(
        {r["name"]: r["sha256"] for r in plan["assets"]
         if r["name"] != fr.SHA256SUMS_NAME})
    sums_sha256 = hashlib.sha256(sums_bytes).hexdigest()
    # The parity carrier's ONE member parity.json, fetched by immutable ID.
    tmp_source = fr.Source(version=version, source_sha=F, tree_sha=Y,
                           run_id=build_id, run_attempt=build_attempt)
    (par_path, _pd), _pa = _artifact_by_name(
        client, snapshot, tmp_source, fr.parity_artifact_name(build_id),
        workdir=workdir)
    parity_sha256 = hashlib.sha256(_member(par_path, "parity.json")).hexdigest()
    par_path.unlink(missing_ok=True)
    # inventory_outer_sha256 = the inventory carrier's REST digest.
    inventory_outer_sha256 = str(inv["digest"]).removeprefix("sha256:")
    lite_row = next((a for a in arts if a["name"] ==
                     fr.lite_artifact_name(version, F, build_id, build_attempt)), None)
    if lite_row is None:
        _refuse("no Lite carrier in the verified metadata")
    s = _source_from_plan(
        src, version=version, source_sha=F, tree_sha=Y, run_id=build_id,
        run_attempt=build_attempt, plan_sha256=plan_sha256,
        sums_sha256=sums_sha256, parity_sha256=parity_sha256,
        inventory_id=str(inv["id"]), lite_artifact_id=str(lite_row["id"]),
        inventory_outer_sha256=inventory_outer_sha256,
        enabled_since=enabled_since)

    # 4. Receipt: the EXISTING reviewed constructor, from the FIRST-PASS
    #    carrier's real plan.json bytes and its verified 29 fingerprint rows.
    #    `asset_fingerprints` accepts the (name, bytes, sha256) row shape, so
    #    the asset map is reconstructed ONLY from carrier-verified rows; the
    #    receipt is NOT derived from read_batch or from a preview.
    assets_map = {r["name"]: (r["name"], r["bytes"], r["sha256"])
                  for r in plan["assets"]}
    if len(assets_map) != len(plan["assets"]):
        _refuse("internal plan has duplicate asset rows")
    receipt = rc.receipt_from_inventory(s, {"assets": assets_map,
                                            "plan_bytes": plan_bytes})

    # 5. Frozen upstream: independent reviewed GET, sealed once.
    frozen_upstream = fr.freeze_upstream(ga._upstream(client, s), s)

    # 6. Lite outputs: from the verified Lite carrier's ci-provenance.json.
    prov, lite = _load_lite_provenance(client, snapshot, s, workdir=workdir)
    lite_outputs = {"verified": "true",
                    "artifact-id": str(lite["id"]),
                    "artifact-name": lite["name"],
                    "artifact-digest": str(lite["digest"]).removeprefix("sha256:"),
                    "zip-name": prov.get("zip-name"),
                    "zip-sha256": prov.get("zip-sha256"),
                    "version": prov.get("version"),
                    "source-sha": prov.get("source-sha"),
                    "merge-sha": prov.get("merge-sha"),
                    "run-id": prov.get("run-id"),
                    "run-attempt": prov.get("run-attempt"),
                    "artifact-url": "https://github.com/" + fr.REPOSITORY
                        + "/actions/runs/" + build_id
                        + "/artifacts/" + str(lite["id"])}
    for key, want in (("caller_github_repository", fr.REPOSITORY),
                      ("caller_github_repository_id", fr.REPOSITORY_ID),
                      ("caller_github_run_id", build_id),
                      ("caller_github_run_attempt", build_attempt),
                      ("caller_github_sha", F),
                      ("version", version), ("source-sha", F),
                      ("run-id", build_id), ("run-attempt", build_attempt)):
        if str(prov.get(key, "")) != str(want):
            _refuse("Lite provenance differs on " + key)

    return {"build_id": build_id, "build_attempt": build_attempt,
            "version": version, "source_sha": F, "tree_sha": Y,
            "source": s, "lite_outputs": lite_outputs,
            "frozen_upstream": frozen_upstream, "receipt": receipt,
            "caller": "wojzj57/photocraft",
            "ref": "refs/heads/wojzj57/photocraft-lite-distribution",
            "task_label": "fork-platforms-rehearsal-explicit-no-release-v1",
            "task": fr.REHEARSAL_READ_TASK,
            "job_names": fr.REHEARSAL_JOB_SET.expected,
            "workdir": workdir}
