#!/usr/bin/env python3
"""DEDICATED read-only formal read chain for the explicit no-publish rehearsal R.

This is the ACTUAL entry used by the formal `read_originals.py` when the
reviewed caller identity is the fixed branch-push rehearsal R. It keeps the
production replay adapter (`form_producer.recover_callers`,
`form_source.read_batch`, `fr.validate_source`, `ga._run`,
`ga.build_handles`, `ga.read_view`, `fr.draft_plan`) and its
workflow_dispatch / "v"+V tag / write-authorization strictness UNCHANGED.
R is never packaged as a tag, never given a production event, never
admitted through an either/or relaxation and never falls back to the
production path after a failure.

Equivalent strictness is preserved through a SEPARATE read-only view:
  1. `rehearsal_readback.check_all` verifies the exact R run identity
     (push, rehearsal path/name/workflow_id, real branch, repository/actor,
     source SHA, attempt, completed success), all 16 real REST carriers'
     workflow_run rows, the exact 20 job names, plan.source and Lite
     provenance, against real paged GETs.
  2. All 12 platform groups + Lite + inventory + parity carriers are
     downloaded ONCE by immutable ID through the SAME reviewed
     `ga.download_archive` (REST digest/size check) and their flat member
     sets, per-file streamed SHA256 and the Lite semantic report are
     verified by the SAME bounded helpers; the plan.json, SHA256SUMS.txt,
     parity.json and ci-provenance.json members are read from those real
     bytes. No filename is accepted without verified content.
  3. The canonical 29 fingerprints, the generated sums file, the six
     reviewed parity digests and the `parity-raw-bytes` serialization
     (ONE口径 with trailing LF) are cross-checked with the shared pure
     functions; `rc.receipt_from_inventory` and `fr.freeze_upstream`
     reconstruct the reviewed receipt and independently sealed upstream
     snapshot from real GET facts.
  4. `fr.draft_plan` is NOT called with a production task; the six create
     fields are sealed by `ob.build_create_payload_from_evidence` from the
     verified frozen upstream, the read-only Source VALUE HOLDER and the
     real carrier plan's unique marker. This is a READ-ONLY display,
     not a write intent and not draft eligibility.

The result is a `fs.BatchOriginal` (same shape that `source_contract.
load_originals`, T0 `show_preview` and T1 `run_form` consume) with
`handles_verified=True`, 29 ordered asset rows and
`history_complete=False` plus an explicit `history_unavailable` reason:
history availability remains a separate, unproven fact, so the T1
confirmation entry MUST refuse. No `ga.WriteAuthorization`, no
`ga.WriteTransport`, no POST, no approval, no publish, no draft creation,
no permission change, no environment, no service, no socket of its own.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import fork_release as fr
import github_api as ga
import form_source as fs
import form_producer as fp
import receipt as rc
import owner_batch as ob
import rehearsal_readback as rr
import rehearsal_inventory as ri
import rehearsal_credits as rcred


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal read: " + reason)


def _open_archive(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path, "r")
    except zipfile.BadZipFile as exc:
        _refuse(f"invalid Actions archive: {exc}")


def _paged(client, path: str, purpose: str) -> list:
    rows = client.pages(path, purpose)
    if not isinstance(rows, list) or not rows:
        _refuse("complete paged GET returned no rows: " + purpose)
    return rows


def read_rehearsal(client, *, build_id: str, build_attempt: str,
                   caller: str, ref: str, task_label: str,
                   workdir: Path) -> fs.BatchOriginal:
    """The strict read-only formal read chain for R (no production gate)."""
    # 0. Exact reviewed caller/ref/task identity; NO flag selects this path.
    fs.check_entry_scope(caller=caller, ref=ref, task_label=task_label,
                         task=fr.REHEARSAL_READ_TASK,
                         job_names=fs.REHEARSAL_JOB_NAMES)
    if task_label != fr.REHEARSAL_JOB_SET.label \
            or caller != fr.REPOSITORY or ref != rr.REHEARSAL_REF:
        _refuse("rehearsal caller/ref/task is not the fixed reviewed R")
    # 1. Real paged GETs; complete paging is enforced by ga.Client.pages.
    run = client.get(f"{ga.REPO}/actions/runs/{build_id}", "rehearsal-run")
    jobs = _paged(client, f"{ga.REPO}/actions/runs/{build_id}"
                  f"/attempts/{build_attempt}/jobs", "rehearsal-jobs")
    arts = _paged(client, f"{ga.REPO}/actions/runs/{build_id}/artifacts",
                  "rehearsal-artifacts")
    if len(arts) != 16:
        _refuse("artifact metadata is not the exact 16 carrier names")
    snapshot = {"artifacts": arts, "run": run, "jobs": jobs, "upstream": {},
                "lite_outputs": {}, "write_attempt": build_attempt}
    # 2. The strict read-only identity contract over the REAL GET rows.
    inv_name = fr.inventory_artifact_name(build_id)
    inv = next((a for a in arts if a.get("name") == inv_name), None)
    if inv is None:
        _refuse("no inventory carrier in the verified metadata")
    (inv_path, _d) = ga.download_archive(client, snapshot, fr.Source(
        run_id=build_id, run_attempt=build_attempt), inv_name, workdir=workdir)
    with _open_archive(inv_path) as zf:
        infos = zf.infolist()
        inventory_sizes = fr.check_declared_members(
            infos, frozenset({"plan.json", fr.SHA256SUMS_NAME}))
        # Apply the outer_members file rules to BOTH entries before reading
        # either payload. Some ordinary ZIP producers omit Unix type bits.
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            encrypted = info.flag_bits & (0x01 | 0x40)  # Encryption or strong encryption
            # A DOS directory flag can be present without a trailing slash.
            dos_directory = info.create_system == 0 and info.external_attr & 0x10
            if encrypted or mode not in (0, 0o100000) or info.is_dir() or dos_directory:
                _refuse("special or encrypted ZIP member: " + info.filename)
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                _refuse("unexpected compression for " + info.filename)
    plan_bytes = fp._member(inv_path, "plan.json")
    if len(plan_bytes) != inventory_sizes["plan.json"]:
        _refuse("inventory member length mismatch: plan.json")
    plan = fr._json(plan_bytes.decode("utf-8"))
    src = plan.get("source")
    if not isinstance(src, dict):
        _refuse("internal plan has no source block")
    version, F, Y = str(src.get("V", "")), str(src.get("F", "")), str(src.get("Y", ""))
    fr._check_version(version)
    if not fr.SHA1_RE.fullmatch(F) or not fr.SHA1_RE.fullmatch(Y):
        _refuse("internal plan has no real F/Y")
    # Lite provenance from the real Lite carrier, by immutable ID.
    lite_name = fr.lite_artifact_name(version, F, build_id, build_attempt)
    (lite_path, _ld) = ga.download_archive(client, snapshot, fr.Source(
        run_id=build_id, run_attempt=build_attempt), lite_name, workdir=workdir)
    with _open_archive(lite_path) as zf:
        declared = {i.filename: i.file_size for i in zf.infolist()}
        fr.check_lite_declared_sizes(declared)
    prov = fr._json(fp._member(lite_path, "ci-provenance.json").decode("utf-8"))
    # Independent upstream/main/tag facts from the reviewed GET-only client,
    # NOT from the carrier plan itself: plan.source.U must equal the Release
    # ID discovered by the exact version tag and read back BY that ID; T is
    # the real ga._deref_tag commit of the upstream tag; M comes from the
    # fork main ref/commit GET; workflow-sha from the M-anchored contents
    # GET. A merely well-formed U (or a drifted T/M/published_at) refuses.
    tag = "v" + version
    # The precise reviewed GET /repos/upstream/releases/{U} is INDEPENDENT
    # of the carrier plan: U is taken from the plan's source block only as a
    # lookup key, then the returned Release MUST reproduce the exact version
    # tag, published_at and T/M/workflow facts. A merely well-formed U (1)
    # cannot pass because its by-ID Release is not this version's Release.
    U = fr.canonical_positive_id(src.get("U"), "plan U lookup key")
    upstream = client.get("/repos/" + fr.UPSTREAM_REPOSITORY + "/releases/" + U,
                          "rehearsal-upstream-release-by-id")
    tag_commit = ga._deref_tag(client, tag, root=ga.UPSTREAM,
                               purpose="rehearsal-upstream-tag-ref")
    # M likewise uses the reviewed /git/commits/{M} GET as an independent
    # read-back of the plan's M lookup key; no production allowlist change.
    main_commit = str(src.get("M", ""))
    if not fr.SHA1_RE.fullmatch(main_commit):
        _refuse("plan M lookup key is not a real 40-hex Git object")
    mc = client.get(f"{ga.REPO}/git/commits/{main_commit}",
                    "rehearsal-main-commit")
    if not isinstance(mc, dict) or mc.get("sha") != main_commit:
        _refuse("fork main commit read-back differs from the discovered M")
    contents = client.get(
        f"{ga.REPO}/contents/{fr.WORKFLOW_PATH}",
        "rehearsal-workflow-contents", params={"ref": main_commit})
    if not isinstance(contents, dict) or contents.get("ref") not in (
            None, "", main_commit):
        _refuse("workflow contents is not anchored to the discovered M")
    workflow_sha = str(contents.get("sha", ""))
    rr.check_all(run=run, artifacts=arts, jobs=jobs, plan=plan,
                 provenance=prov, build_id=build_id,
                 build_attempt=build_attempt, version=version,
                 source_sha=F, tree_sha=Y, upstream=upstream,
                 tag_commit=tag_commit, main_commit=main_commit,
                 workflow_sha=workflow_sha, workflow=contents)
    # 3. Download the 12 platform groups + parity by immutable ID and
    #    stream every publishable member ONCE with its real SHA256.
    groups = fr.expected_groups(version)
    par_name = fr.parity_artifact_name(build_id)
    wanted = set(groups) | {par_name}
    handles = {}
    for name in sorted(wanted):
        path, _ = ga.download_archive(client, snapshot, fr.Source(
            run_id=build_id, run_attempt=build_attempt), name, workdir=workdir)
        with _open_archive(path) as zf:
            infos = zf.infolist()
            if name in groups:
                ri.check_platform_members(infos, groups[name])
            else:
                fr.check_declared_members(infos, frozenset({"parity.json"}))
            members = ga.outer_members(path)
        expect = set(groups[name]) if name in groups else {"parity.json"}
        if set(members) != expect:
            _refuse("carrier's exact flat member set mismatch: " + name)
        with _open_archive(path) as zf:
            for key, (size, sha) in members.items():
                if name == par_name:
                    parity_raw = zf.read(key)
                    continue
                dest = workdir / (str(next(a["id"] for a in arts
                                          if a["name"] == name)) + "-" + key)
                fd = dest.open("xb"); fd.close()
                got_size, got_sha = ga.stream_asset(zf, info_of(zf, key),
                                                    dest, owned=True)
                if got_size != size or got_sha != sha or got_size <= 0:
                    _refuse("streamed member differs from its hash: " + key)
                if key in handles:
                    _refuse("asset streamed twice")
                handles[key] = ga.AssetHandle(key, dest, got_size, got_sha)
        path.unlink(missing_ok=True)
    # Lite's FOUR reviewed members from the already downloaded archive.
    # The bounded semantic contract fr.verify_lite_report is SHARED with the
    # production streaming path: verification.json (summary/checks/errors,
    # schema/head/tree/zip/abi/finalWasm/source/packager, CLI/ABI/version
    # inner checks), ci-provenance.json, the product ZIP and its sidecar.
    # Declared central-directory sizes are checked BEFORE any member read.
    with _open_archive(lite_path) as zf:
        lite_members = ga.outer_members(lite_path, max_uncompressed=fr.LITE_REPORT_BUDGET)
        zip_name = f"photocraft-lite-{version}.zip"
        want = {zip_name, zip_name + ".sha256",
                "ci-provenance.json", "verification.json"}
        if set(lite_members) != want:
            _refuse("Lite artifact does not have exactly the four reviewed files")
        got = {}
        for key, (size, sha) in lite_members.items():
            info = info_of(zf, key)
            data = zf.read(key)
            if len(data) != size or hashlib.sha256(data).hexdigest() != sha \
                    or len(data) != declared.get(key):
                _refuse("Lite semantic member differs from its hash: " + key)
            got[key] = data
        lite_outputs = {"zip-sha256": got[zip_name + ".sha256"].decode(
            "ascii").strip().split()[0]}
        # PURE shared semantic contract (NO production validate_source tag
        # gate): the R identity is instead bound by rr.check_all as a real
        # branch push, and the Lite provenance by rr.check_lite_provenance.
        fr.lite_semantic_assets(
            fr.Source(repository=fr.REPOSITORY,
                      repository_id=fr.REPOSITORY_ID, version=version,
                      source_sha=F, tree_sha=Y, run_id=build_id,
                      run_attempt=build_attempt, tag=tag, prerelease=False,
                      workflow_path=fr.WORKFLOW_PATH,
                      workflow_id=fr.WORKFLOW_ID,
                      shared_pin=src["shared-pin"],
                      verdicts=fr.REHEARSAL_JOB_SET.verdicts),
            got, lite_outputs, declared_sizes=declared)
        if got["ci-provenance.json"] != fp._member(lite_path, "ci-provenance.json"):
            _refuse("Lite semantic provenance differs from the downloaded member")
        rr.check_lite_provenance(prov, version=version, source_sha=F, tree_sha=Y,
                                 build_id=build_id, build_attempt=build_attempt)
        # Only the two publishable members become asset handles.
        for key in (zip_name, zip_name + ".sha256"):
            size, sha = lite_members[key]
            dest = workdir / (str(inv["id"]) + "-lite-" + key)
            fd = dest.open("xb"); fd.close()
            got_size, got_sha = ga.stream_asset(zf, info_of(zf, key),
                                                dest, owned=True)
            if got_size != size or got_sha != sha:
                _refuse("Lite product member differs from its hash")
            handles[key] = ga.AssetHandle(key, dest, got_size, got_sha)
    # Contributor snapshot carrier: the 16th SET member, NOT a 29th asset.
    # The reviewed upload-artifact strips the parent dir for one file, so
    # the real ZIP has a single flat "contributors.json" member. Verify by
    # immutable ID: size, ownership, digest, exact member and non-empty JSON.
    contrib_name = "contributor-snapshot-" + build_id + "-1"
    contrib_rows = [a for a in arts if a.get("name") == contrib_name]
    if len(contrib_rows) != 1:
        _refuse("contributor snapshot carrier is not unique in REST metadata")
    contrib = contrib_rows[0]
    (cpath, _cd) = ga.download_archive(client, snapshot, fr.Source(
        run_id=build_id, run_attempt=build_attempt),
        contrib_name, workdir=workdir)
    with _open_archive(cpath) as zf:
        infos = zf.infolist()
        fr.check_declared_members(infos, frozenset({"contributors.json"}),
                                  total_limit=fr.LITE_REPORT_BUDGET)
        cmembers = ga.outer_members(cpath)
        if set(cmembers) != {"contributors.json"}:
            _refuse("contributor snapshot ZIP is not the reviewed single member")
        size, sha = cmembers["contributors.json"]
        data = zf.read("contributors.json")
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha \
                or not data.strip():
            _refuse("contributor snapshot bytes differ from their hash")
        # SHARED pure contract with the generation side: exact reviewed
        # top-level object/keys, schema=1, repo/head/branch bound to the
        # independently verified R identity, non-empty legal contributor
        # records with unique logins. Only counts/reasons are used; no
        # personal data is emitted or logged.
        try:
            rcred.check_contributor_snapshot(
                data, repo=fr.REPOSITORY, head=F, branch=rr.HEAD_BRANCH)
        except fr.Refuse as e:
            raise ga.ApiRefuse("rehearsal read: " + str(e)) from None
        # Origin and expiry are verified by rr.check_carriers (all 16 rows);
        # the byte digest above is bound to the REST row by download_archive.
    cpath.unlink(missing_ok=True)
    lite_path.unlink(missing_ok=True)
    # inv_path is kept until the downloaded SHA256SUMS.txt is read in step 4.
    want28 = set(fr.expected_asset_names(version)) - {fr.SHA256SUMS_NAME}
    if set(handles) != want28 or len(handles) != 28:
        _refuse("real handles are not the reviewed 28-file matrix")
    # 4. Generated sums file (the 29th handle) from the SAME pure builder,
    #    then INDEPENDENTLY compare with the REAL downloaded inventory
    #    carrier's SHA256SUMS.txt member, byte for byte. Downloaded bytes are
    #    the authority; the recomputation may not self-certify.
    sums = fr.sums_from_fingerprints(
        {n: h.sha256 for n, h in handles.items()})
    downloaded_sums = fp._member(inv_path, "SHA256SUMS.txt")
    if len(downloaded_sums) != inventory_sizes[fr.SHA256SUMS_NAME]:
        _refuse("inventory member length mismatch: SHA256SUMS.txt")
    if downloaded_sums != sums:
        _refuse("downloaded SHA256SUMS.txt differs from the recomputed 28 bytes")
    inv_path.unlink(missing_ok=True)
    sums_path = workdir / "SHA256SUMS.txt"
    with sums_path.open("xb") as f:
        f.write(sums)
    handles[fr.SHA256SUMS_NAME] = ga.AssetHandle(
        fr.SHA256SUMS_NAME, sums_path, len(sums),
        hashlib.sha256(sums).hexdigest())
    fps = ga.canonical_fingerprints(handles)
    by_name = {r["name"]: r for r in fps}
    order = tuple(sorted(set(by_name) - {fr.SHA256SUMS_NAME})) + (fr.SHA256SUMS_NAME,)
    if (set(order) != set(fr.expected_asset_names(version)) or len(order) != 29
            or order[-1] != fr.SHA256SUMS_NAME
            or tuple(sorted(order[:-1])) != order[:-1]):
        _refuse("verified rows are not the ordered 29")
    rows = tuple(by_name[n] for n in order)
    # The carrier's real plan.json must reproduce those exact 29 rows.
    plan_rows = plan.get("assets")
    if not isinstance(plan_rows, list) or len(plan_rows) != 29 \
            or tuple(sorted(plan_rows, key=lambda r: r["name"])) != fps:
        _refuse("carrier plan.json does not reproduce the verified 29")
    # 5. Real parity carrier: ONE serialization口径 with trailing LF.
    parity_sha256 = hashlib.sha256(parity_raw).hexdigest()
    planned = plan.get("parity")
    if not isinstance(planned, dict) or planned.get("parity-json-sha256") != parity_sha256:
        _refuse("plan parity SHA differs from the real uploaded bytes")
    _, digests = ri.verify_parity_products(
        parity_raw, snapshot=snapshot, handles=handles, version=version,
        head=F, tree=Y, run_id=build_id, workdir=workdir)
    if any(planned.get(k) != v for k, v in digests.items()):
        _refuse("plan parity digests differ from the verified products")
    # 6. Reviewed receipt + independently sealed upstream, from REAL facts.
    plan_sha256 = hashlib.sha256(plan_bytes).hexdigest()
    sums_sha256 = hashlib.sha256(sums).hexdigest()
    s = fp._source_from_plan(
        src, version=version, source_sha=F, tree_sha=Y, run_id=build_id,
        run_attempt=build_attempt, plan_sha256=plan_sha256,
        sums_sha256=sums_sha256, parity_sha256=parity_sha256,
        inventory_id=str(inv["id"]),
        lite_artifact_id=str(next(a["id"] for a in arts
                                  if a["name"] == lite_name)),
        inventory_outer_sha256=str(inv["digest"]).removeprefix("sha256:"),
        enabled_since=fp.READ_ONLY_OBSERVATION_FLOOR)
    # s is a PRODUCTION-TYPE value holder for the upstream/receipt pure
    # constructors ONLY; the R identity was verified by check_all as push.
    assets_map = {r["name"]: (r["name"], r["bytes"], r["sha256"])
                  for r in fps}
    receipt = rc.receipt_from_inventory(s, {"assets": assets_map,
                                            "plan_bytes": plan_bytes})
    # ACTUAL BINDING, not merely construction: Receipt.bind checks V/R/B,
    # inventory_id/outer, plan/sums/parity SHA against the frozen Source,
    # the canonical 29 fingerprints against the REAL 29 AssetHandles and
    # the global sums against both. `handles` is the independently
    # downloaded/streamed set; the receipt's fingerprints came from the
    # carrier plan_bytes, so this is NOT self-certification on one set.
    receipt.bind(s, handles)
    # Cross-check the receipt's own identity against the REAL REST carrier.
    if (receipt.version, receipt.run_id, receipt.run_attempt) != (
            version, build_id, build_attempt) \
            or receipt.inventory_id != str(inv["id"]) \
            or receipt.inventory_outer_sha256 != str(inv["digest"]).removeprefix(
                "sha256:") \
            or receipt.plan_sha256 != plan_sha256 \
            or receipt.sums_sha256 != sums_sha256 \
            or receipt.parity_sha256 != parity_sha256:
        _refuse("trusted receipt differs from the real inventory carrier")
    frozen_upstream = fr.freeze_upstream(ga._upstream(client, s), s)
    create_fields = ob.build_create_payload_from_evidence(
        frozen_upstream, s, {"outcome": "create", "writes": [
            {"kind": "create-draft", "body-flag": fr.marker(s)}]})
    if not isinstance(create_fields, dict) or len(create_fields) != 6:
        _refuse("the six reviewed display fields are incomplete")
    # 7. History stays explicitly UNVERIFIED (no GET producer exists).
    return fs.BatchOriginal(
        build_id=build_id, build_attempt=build_attempt, version=version,
        source_sha=F, tree_sha=Y, create_fields=create_fields,
        assets=tuple({"order": i, **r} for i, r in enumerate(rows)),
        groups=groups, handles_verified=True, history=(),
        history_complete=False,
        history_unavailable="no independently verified history read is connected")


def info_of(zf, key):
    """One exact central-directory entry (no fallback, no prefix match)."""
    got = [i for i in zf.infolist() if i.filename == key and not i.is_dir()]
    if len(got) != 1:
        _refuse("archive member is not unique: " + key)
    return got[0]
