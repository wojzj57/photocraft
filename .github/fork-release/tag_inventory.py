"""Read-only tag dispatch. No handoff, approval, retries or release mutations.

Prepare the two product inputs, verify 15 archives, then independently
read back the uploaded pair of reports. Completed forms reconstruct that
pair from the original product bytes under a separate, terminal job gate.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import tempfile
import zipfile
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "actions/lite-parity"))
import fork_release as fr
import form_producer as fp
import github_api as ga
import identity
import receipt
import rehearsal_credits as credits


def require(ok, reason):
    if not ok:
        raise ga.ApiRefuse(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def one(rows, name):
    require(isinstance(rows, list) and all(isinstance(a, dict) for a in rows),
            "carrier records must be a list of objects")
    found = [a for a in rows if a["name"] == name]
    require(len(found) == 1, "expected one carrier for the reviewed role")
    return found[0]


def check_row(row, s):
    require(isinstance(row, dict) and isinstance(row["workflow_run"], dict),
            "artifact lacks run identity")
    fr.canonical_positive_id(row["id"], "artifact ID")
    identity.bare_digest(row["digest"])
    wr = row["workflow_run"]
    require(str(wr["id"]) == s.run_id and wr["head_sha"] == s.source_sha
            and wr["head_branch"] == s.tag
            and str(wr["repository_id"]) == str(wr["head_repository_id"]) == fr.REPOSITORY_ID
            and row["expired"] is False and row["expires_at"]
            and type(row["size_in_bytes"]) is int and row["size_in_bytes"] > 0,
            "artifact identity, expiry or size differs from this tag run")


def output_matches(row, aid, digest):
    fr._check_sha256(digest)
    require(str(row["id"]) == aid and row["digest"] == "sha256:" + digest,
            "report ID or digest differs from the uploader output")


def definition(client, ref):
    return client.get(ga.REPO + "/contents/" + fr.WORKFLOW_PATH, "workflow-file",
                      params={"ref": ref})


def source(client, run_id, head, tag, run, *, active):
    fr.canonical_positive_id(run_id, "run ID")
    fr._check_sha(head)
    require(fr.TAG_RE.fullmatch(tag) and str(run["id"]) == run_id
            and str(run["workflow_id"]) == fr.WORKFLOW_ID
            and run["name"] == fr.TAG_WORKFLOW and run["path"] == fr.WORKFLOW_PATH
            and run["event"] == fr.EVENT and str(run["run_attempt"]) == "1"
            and run["head_sha"] == head and run["head_branch"] == tag
            and (run["status"], run["conclusion"]) == (
                ("in_progress", None) if active else ("completed", "success")),
            "expected the exact first tag dispatch and phase")
    for key in ("repository", "head_repository"):
        require(str(run[key]["id"]) == fr.REPOSITORY_ID
                and run[key]["full_name"] == fr.REPOSITORY, "foreign run")
    for key in ("actor", "triggering_actor"):
        ga._operator_identity(run[key], key)
    fr.check_workflow_calls(run["referenced_workflows"], head=head,
                            ref="refs/tags/" + tag, shared_pin=fr.SHARED_PIN)
    require(ga._deref_tag(client, tag, root=ga.REPO) == head, "Fork tag moved")
    commit = client.get(ga.REPO + "/git/commits/" + head, "candidate-commit")
    require(commit["sha"] == head, "candidate commit mismatch")
    tree = commit["tree"]["sha"]
    fr._check_sha(tree)
    trail = ga._trailers(commit["message"])
    uid = fr.canonical_positive_id(trail["Upstream-Release-ID"], "upstream ID")
    require(trail["Upstream-Tag"] == tag, "upstream trailer tag mismatch")
    main = trail["Fork-Main-Commit"]
    fr._check_sha(main)
    fr._check_sha(trail["Upstream-Commit"])
    main_commit = client.get(ga.REPO + "/git/commits/" + main, "recorded-main")
    require(main_commit["sha"] == main, "recorded main commit mismatch")
    fr._check_sha(main_commit["tree"]["sha"])
    main_doc = definition(client, main)
    main_sha = sha(fr.workflow_bytes(main_doc))
    if main_sha == fr.MAIN_SHARED_LAYOUT:
        fr.release_shared_pin(main_doc, main=True)
    else:
        fr._release_pin(main_doc, main=False, local_layout=fr.TAG_LAYOUT)
    workflow = definition(client, head)
    fr._release_pin(workflow, main=False, local_layout=fr.TAG_LAYOUT)
    upstream = client.get(ga.UPSTREAM + "/releases/" + uid, "upstream-release")
    s = fr.Source(version=tag[1:], tag=tag, ref="refs/tags/" + tag, run_id=run_id,
                  source_sha=head, tree_sha=tree, workflow_sha=workflow["sha"],
                  fork_main_commit=main, upstream_release_id=uid,
                  upstream_commit=trail["Upstream-Commit"],
                  prerelease=upstream["prerelease"], published_at=upstream["published_at"],
                  enabled_since=fp.READ_ONLY_OBSERVATION_FLOOR)
    fr.verify_upstream_release({**upstream, "tag_commit": ga._deref_tag(
        client, tag, root=ga.UPSTREAM)}, s)
    return s


def caller(client, env):
    tag = env["GITHUB_REF_NAME"]
    require(env["GITHUB_EVENT_NAME"] == fr.EVENT and env["GITHUB_REF_TYPE"] == "tag"
            and env["GITHUB_REF"] == "refs/tags/" + tag and tag == "v" + env["VERSION"]
            and env["GITHUB_WORKFLOW"] == fr.TAG_WORKFLOW
            and env["GITHUB_REPOSITORY"] == fr.REPOSITORY
            and env["GITHUB_REPOSITORY_ID"] == fr.REPOSITORY_ID
            and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == fr.ACTOR
            and env["GITHUB_ACTOR_ID"] == fr.ACTOR_ID and env["GITHUB_RUN_ATTEMPT"] == "1",
            "only the reviewed tag dispatch at attempt one can read this batch")
    rid = fr.canonical_positive_id(env["GITHUB_RUN_ID"], "run ID")
    run = client.get(ga.REPO + "/actions/runs/" + rid, "tag-run")
    s = source(client, rid, env["GITHUB_SHA"], tag, run, active=True)
    require(s.tree_sha == env["TREE_SHA"] and s.upstream_release_id == env["UPSTREAM_RELEASE_ID"]
            and str(s.prerelease).lower() == env["PRERELEASE"]
            and env["CREDITS_NAME"] == "contributor-snapshot-" + rid + "-1",
            "checkout or producer outputs disagree with this dispatch")
    lo = fr._json(env["LITE_OUTPUTS"])
    require(isinstance(lo, dict) and lo["verified"] == "true" and lo["version"] == s.version
            and lo["run-id"] == rid and lo["run-attempt"] == "1"
            and lo["source-sha"] == s.source_sha and not lo.get("merge-sha", ""),
            "Lite verification differs from this tag")
    fr.canonical_positive_id(lo["artifact-id"], "Lite ID")
    # Empty job outputs may be omitted. The tag and actual provenance
    # independently require the empty (non-PR) merge identity.
    lo.setdefault("merge-sha", "")
    return replace(s, lite_artifact_id=lo["artifact-id"]), lo


def prepare(client, s, lo, root):
    # Only jobs that have started are returned. The dependent inventory
    # must not exist at the comparison checkpoint.
    jobs = client.pages(f"{ga.REPO}/actions/runs/{s.run_id}/attempts/1/jobs", "attempt-jobs")
    expected_jobs = fr.TAG_JOBS.expected - {"inventory"}
    require(len(jobs) == len(expected_jobs) and {j["name"] for j in jobs} == expected_jobs,
            "unexpected job set before comparison")
    ids, checks = set(), set()
    for job in jobs:
        ids.add(fr.canonical_positive_id(job["id"], "job ID"))
        checks.add(fr.check_run_id_from_url(job["check_run_url"], fr.REPOSITORY))
        expected = ("in_progress", None) if job["name"] == "parity" else ("completed", "success")
        require((job["status"], job["conclusion"]) == expected and not fr.mac_runner_evidence(job)
                and "check_run_id" not in job and str(job["run_attempt"]) == "1"
                and str(job["run_id"]) == s.run_id and job["head_sha"] == s.source_sha,
                "unverified prerequisite or wrong comparison phase")
    require(len(ids) == len(checks) == len(jobs), "duplicate job or check identity")
    rows = client.pages(f"{ga.REPO}/actions/runs/{s.run_id}/artifacts", "artifacts")
    lite_name = fr.lite_artifact_name(s.version, s.source_sha, s.run_id, "1")
    expected = set(fr.expected_groups(s.version)) | {
        lite_name, "contributor-snapshot-" + s.run_id + "-1"}
    require(len(rows) == len({str(a["id"]) for a in rows}) == len(expected)
            and {a["name"] for a in rows} == expected, "expected 14 unique pre-parity carriers")
    for row in rows:
        check_row(row, s)
    web, lite = one(rows, "release-web"), one(rows, lite_name)
    output_matches(lite, lo["artifact-id"], lo["artifact-digest"])
    ident = identity.parse_identity({
        "version": s.version, "head": s.source_sha, "tree": s.tree_sha,
        "run-id": s.run_id, "run-attempt": "1", "head-branch": s.tag,
        "web-artifact-id": str(web["id"]), "lite-artifact-id": lo["artifact-id"],
        "web-artifact-sha256": identity.bare_digest(web["digest"]),
        "lite-artifact-sha256": lo["artifact-digest"],
        "lite-artifact-name": lo["artifact-name"], "lite-zip-name": lo["zip-name"]})
    pair = root / "tag-pair"
    pair.mkdir()
    for role, row in (("web", web), ("lite", lite)):
        identity.check_artifact_metadata(row, ident, role)
        require(row["size_in_bytes"] <= ga.MAX_UPLOAD_READ, "parity input exceeds the file budget")
        path, _ = ga.download_archive(client, {"artifacts": rows}, s, row["name"], workdir=pair)
        path.rename(pair / (role + ".zip"))
        (pair / (role + ".json")).write_bytes(encode(row))
    (pair / "identity.json").write_bytes(encode(ident))


def small_members(client, s, rows, name, keys, workdir):
    row = one(rows, name)
    check_row(row, s)
    path, _ = ga.download_archive(client, {"artifacts": rows}, s, name, workdir=workdir)
    with zipfile.ZipFile(path) as zf:
        declared = fr.check_declared_members(zf.infolist(), frozenset(keys))
        require(not any(i.external_attr & 0x10 for i in zf.infolist()), "directory in report")
        measured = ga.outer_members(path, max_uncompressed=fr.LITE_REPORT_BUDGET)
        data = {key: zf.read(key) for key in keys}
        require(all(measured[k] == (declared[k], sha(b)) and len(b) == declared[k]
                    for k, b in data.items()), "report length or digest mismatch")
        return data


def collect(client, s, snapshot, workdir, task):
    name = "contributor-snapshot-" + s.run_id + "-1"
    for row in snapshot["artifacts"]:
        check_row(row, s)
    data = small_members(client, s, snapshot["artifacts"], name, ["contributors.json"], workdir)
    credits.check_contributor_snapshot(data["contributors.json"], repo=s.repository,
                                       head=s.source_sha, branch=s.tag)
    return ga.collect_first_handles(client, snapshot, s, workdir=workdir, task=task)


def readback(client, s, snapshot, row, evidence, handles, workdir, task):
    check_row(row, s)
    # Bind the actual upload ID and REST digest. The hosted ZIP's timestamps
    # and compression are not those of the deterministic offline test double.
    carrier = {"inventory-id": str(row["id"]), "inventory-outer-sha256":
               identity.bare_digest(row["digest"]), "evidence": evidence}
    result = ga.verify_first_pass_carrier(client, s, snapshot, carrier, handles,
                                          workdir=workdir, task=task)
    require(result["carrier-verified"] is True and result["streamed-handles"] == 29,
            "inventory readback incomplete")


def inventory(client, s, lo, root, env, task):
    snap = ga.build_snapshot(client, s, lite_outputs=lo, task=task)
    rows = snap["artifacts"]
    parity = one(rows, fr.parity_artifact_name(s.run_id))
    output_matches(parity, env["PARITY_ID"], env["PARITY_DIGEST"])
    raw = base64.b64decode(env["PARITY_REPORT"], validate=True)
    require(0 < len(raw) <= 65536 and base64.b64encode(raw).decode() == env["PARITY_REPORT"],
            "missing or noncanonical report output")
    snap["parity-raw-bytes"] = raw
    work = root / "tag-inputs"
    report = root / "tag-report"
    record = root / "tag-collection.json"
    name = fr.inventory_artifact_name(s.run_id)
    inputs = sorted((a for a in rows if a["name"] != name), key=lambda a: a["name"])
    # The two inventory steps are independent processes. Seal the source,
    # attempt jobs and producer identities as well as the generated files.
    basis = sha(encode([inputs, sorted(snap["jobs"], key=lambda j: j["name"]),
                        snap["upstream"], lo, s.workflow_sha, s.fork_main_commit, s.tree_sha]))
    if task is fr.TAG_COLLECTION:
        work.mkdir()
        result = collect(client, s, snap, work, task)
        ev = result["evidence"]
        report.mkdir()
        (report / "plan.json").write_bytes(ev["plan-bytes"])
        (report / fr.SHA256SUMS_NAME).write_bytes(ev["sums-bytes"])
        files = {k: str(h.path.relative_to(work)) for k, h in result["handles"].items()}
        record.write_bytes(encode({"files": files, "basis": basis,
                                   "plan": ev["plan-sha256"], "sums": ev["sums-sha256"],
                                   "parity": ev["parity-sha256"]}))
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            print("seal=" + sha(record.read_bytes()), file=f)
        return
    row = one(rows, name)
    output_matches(row, env["INVENTORY_ID"], env["INVENTORY_DIGEST"])
    frozen = record.read_bytes()
    require(sha(frozen) == env["SEAL"], "collection seal mismatch")
    state = fr._json(frozen.decode())
    plan = (report / "plan.json").read_bytes()
    sums = (report / fr.SHA256SUMS_NAME).read_bytes()
    require(basis == state["basis"] and sha(raw) == state["parity"]
            and sha(plan) == state["plan"] and sha(sums) == state["sums"],
            "first-pass files or carrier set changed")
    parsed = fr._json(plan.decode())
    fps = tuple(sorted(parsed["assets"], key=lambda a: a["name"]))
    handles = {}
    for a in fps:
        key = a["name"]
        path = work / state["files"][key]
        require(not path.is_symlink() and path.resolve().is_relative_to(work.resolve()),
                "handle escaped the collection directory")
        handles[key] = ga.AssetHandle(key, path, a["bytes"], a["sha256"])
    ev = {"plan-bytes": plan, "sums-bytes": sums, "fingerprints": fps,
          "plan-sha256": state["plan"], "sums-sha256": state["sums"],
          "parity-sha256": state["parity"]}
    readback(client, s, snap, row, ev, handles, work, task)


def read_completed(client, run, build_id, attempt, workdir):
    """No job outputs survive into the form. Verify all 16 carriers again."""
    try:
        return _read_completed(client, run, build_id, attempt, workdir)
    except (identity.Refuse, zipfile.BadZipFile, KeyError, ValueError, TypeError):
        raise ga.ApiRefuse("invalid tag carrier or incomplete run") from None


def _read_completed(client, run, build_id, attempt, workdir):
    import form_source as fs
    import owner_batch as ob

    require(attempt == "1", "only the first tag attempt is reviewed")
    s = source(client, build_id, run["head_sha"], run["head_branch"], run, active=False)
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        work = Path(tmp)
        rows = client.pages(f"{ga.REPO}/actions/runs/{build_id}/artifacts", "artifacts")
        require(len(rows) == 16, "expected 16 completed carriers")
        for candidate in rows:
            check_row(candidate, s)
        name = fr.inventory_artifact_name(build_id)
        row = one(rows, name)
        files = small_members(client, s, rows, name, ["plan.json", fr.SHA256SUMS_NAME], work)
        plan = fr._json(files["plan.json"].decode())
        # These are claims. The independent run, tag, jobs, Lite provenance,
        # products and regenerated plan below must reproduce them exactly.
        lo = one(plan["archives"], fr.lite_artifact_name(s.version, s.source_sha,
                                                        build_id, "1"))["lite-outputs"]
        require(isinstance(lo, dict), "missing Lite outputs from the inventory")
        fr.canonical_positive_id(lo["artifact-id"], "Lite ID")
        s = replace(s, lite_artifact_id=lo["artifact-id"])
        snap = ga.build_snapshot(client, s, lite_outputs=lo, task=fr.TAG_COMPLETE)
        snap["inventory-parity-sha256"] = plan["parity"]["parity-json-sha256"]
        result = collect(client, s, snap, work, fr.TAG_COMPLETE)
        ev, handles = result["evidence"], result["handles"]
        require(ev["plan-bytes"] == files["plan.json"] and ev["sums-bytes"] == files[fr.SHA256SUMS_NAME],
                "completed report differs from regenerated inventory")
        readback(client, s, snap, row, ev, handles, work, fr.TAG_COMPLETE)
        s = replace(s, inventory_id=str(row["id"]), inventory_outer_sha256=identity.bare_digest(
            row["digest"]), plan_sha256=ev["plan-sha256"], sums_sha256=ev["sums-sha256"],
            parity_sha256=ev["parity-sha256"])
        assets = {a["name"]: (a["name"], a["bytes"], a["sha256"]) for a in plan["assets"]}
        bound = receipt.receipt_from_inventory(s, {"assets": assets, "plan_bytes": files["plan.json"]})
        bound.bind(s, handles)
        upstream = fr.freeze_upstream(snap["upstream"], s)
        fields = ob.build_create_payload_from_evidence(upstream, s, {"outcome": "preview"})
        return fs.BatchOriginal(
            build_id=build_id, build_attempt=attempt, version=s.version, source_sha=s.source_sha,
            tree_sha=s.tree_sha, create_fields=fields, groups=fr.expected_groups(s.version),
            assets=tuple({"order": i, **a} for i, a in enumerate(plan["assets"])),
            handles_verified=True, history=(), history_complete=False,
            history_unavailable="no independently verified history read is connected")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=("prepare", "collect", "verify"))
    phase = p.parse_args().phase
    token = os.environ.pop("ACTIONS_READ_TOKEN", "")
    try:
        require(token.strip(), "missing Actions read identity")
        client = ga.ActionsReader(ga.urllib_sender, credential=lambda: token, label="read-only-get")
        root = Path(os.environ["RUNNER_TEMP"])
        expected_job = "parity" if phase == "prepare" else "inventory"
        require(os.environ["GITHUB_JOB"] == expected_job, "wrong tag job")
        s, lo = caller(client, os.environ)
        if phase == "prepare":
            prepare(client, s, lo, root)
        else:
            task = fr.TAG_COLLECTION if phase == "collect" else fr.TAG_READBACK
            inventory(client, s, lo, root, os.environ, task)
    except (ga.ApiRefuse, fr.Refuse, identity.Refuse, OSError, ValueError,
            KeyError, TypeError, zipfile.BadZipFile) as exc:
        reason = str(exc) if isinstance(exc, (ga.ApiRefuse, fr.Refuse, identity.Refuse)) else (
            "invalid or missing tag input or carrier")
        print("tag read refused: " + ga.redact(reason, (token,)), file=sys.stderr)
        return 1
    print("Verified tag inputs" if phase == "prepare" else
          "Collected 15 carriers" if phase == "collect" else "Verified 16 carriers and 29 handles")
    return 0


if __name__ == "__main__":
    sys.exit(main())
