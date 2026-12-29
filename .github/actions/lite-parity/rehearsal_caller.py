#!/usr/bin/env python3
"""Internal READ-ONLY branch-push caller for the parity carrier (no new API).

The two reviewed public entries of `.github/actions/lite-parity` are:
  * production  -> identity.parse_identity requires head-branch == "v"+V
                   (a version TAG);
  * pr-rehearsal-> rehearsal.parse_identity requires a pull_request on a
                   dedicated PR head branch and writes rehearsal.json only.
The explicit no-publish platform rehearsal R is a **branch push**, so this
module binds R without pretending it is a tag or PR. It is an INTERNAL caller
for one fixed reviewed workflow only; it adds no new public action, input,
permission, service, write path, environment or production/PR behaviour.

It REUSES the reviewed preparation/verification functions of entrypoint.py
(_check_outer, _web_carrier, _lite_carrier, _prepare_consumer, _dist_sha)
and the real `identity.check_lite_carrier` / `check_cli_acceptance`, then runs
the SAME pinned `parity.mjs` seven-case consumer driver and the reviewed
`rehearsal_parity.py` pure report contract. Inputs are paths/values supplied
by the reviewed workflow job; there is no network client, no inherited token
and no execution of downloaded archive content except the fixed Node driver
spawned with a fixed argv (exactly as the production compose does).

Identity binding is STRICT: repository, repository_id, workflow, ref, event,
run-id/attempt, actor/actor_id, commit/tree, version, the two immutable
artifact IDs and their outer SHA256 digests must all be the reviewed R values
supplied in --identity, checked against the two REST metadata rows and the
real outer bytes. No same-name-first, expected-name, test fixture or arbitrary
JSON is accepted as proof. Failure writes no success report and returns 1.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import identity  # noqa: E402
import entrypoint as ep  # noqa: E402
import report  # noqa: E402
import zipio  # noqa: E402
import rehearsal_parity  # noqa: E402

SCOPE = "read-only-rehearsal-parity-v1"
EVENT = "push"
WORKFLOW_REF = "refs/heads/wojzj57/photocraft-lite-distribution"


def _refuse(reason: str):
    raise report.Refuse("rehearsal parity caller: " + reason)


def _load(path: Path) -> dict:
    try:
        return identity.json_loads(ep._read(path))
    except (OSError, ValueError, identity.Refuse, TypeError):
        _refuse("identity input is unreadable: " + path.name)
    raise AssertionError("unreachable")


def check_identity(doc: dict, rows: dict) -> dict:
    """Bind the reviewed R context, not a tag or PR, to the REST rows."""
    if not isinstance(doc, dict) or doc.get("scope") != SCOPE:
        _refuse("identity is not the fixed read-only rehearsal scope")
    for k in ("repository", "repository-id", "workflow", "ref", "event-name",
              "actor", "actor-id", "version", "head", "tree", "run-id",
              "run-attempt", "web-artifact-id", "lite-artifact-id",
              "web-artifact-sha256", "lite-artifact-sha256"):
        if k not in doc:
            _refuse("identity has no " + k)
    if (doc["repository"], doc["repository-id"], doc["workflow"], doc["ref"],
            doc["event-name"], doc["actor"], doc["actor-id"],
            doc["run-attempt"]) != (
            identity.REPOSITORY, identity.REPOSITORY_ID,
            "Fork platforms rehearsal (explicit, no release)", WORKFLOW_REF,
            EVENT, "wojzj57", "44139210", "1"):
        _refuse("identity is not the reviewed branch-push rehearsal R")
    for k in ("head", "tree"):
        if not isinstance(doc[k], str) or not identity.SHA1_RE.fullmatch(doc[k]):
            _refuse("identity " + k + " is not a real 40-hex SHA")
    if not identity.SEMVER_RE.fullmatch(str(doc["version"])):
        _refuse("identity version is not reviewed SemVer")
    for k in ("web-artifact-id", "lite-artifact-id", "run-id"):
        if not isinstance(doc[k], str) or not identity.DECIMAL_RE.fullmatch(doc[k]):
            _refuse("identity " + k + " is not a real external ID")
    if doc["web-artifact-id"] == doc["lite-artifact-id"]:
        _refuse("the two immutable artifact IDs must be distinct")
    for k in ("web-artifact-sha256", "lite-artifact-sha256"):
        if not isinstance(doc[k], str) or not identity.SHA256_RE.fullmatch(doc[k]):
            _refuse("identity " + k + " is not a bare SHA256")
    if doc["web-artifact-sha256"] == doc["lite-artifact-sha256"]:
        _refuse("the two outer digests must be distinct")
    # The two REST rows must name exactly these immutable IDs and digests,
    # and belong to this run/repo/head/branch. Never a same-name-first item.
    for role in ("web", "lite"):
        m = rows[role]
        wr = m.get("workflow_run") or {}
        if str(m.get("id")) != doc[role + "-artifact-id"] \
                or identity.bare_digest(m.get("digest")) != doc[role + "-artifact-sha256"] \
                or m.get("expired") is not False \
                or not isinstance(m.get("expires_at"), str) or not m["expires_at"] \
                or not isinstance(m.get("size_in_bytes"), int) \
                or isinstance(m["size_in_bytes"], bool) or m["size_in_bytes"] <= 0:
            _refuse(role + " REST row is not the reviewed immutable artifact")
        if (str(wr.get("id")), str(wr.get("repository_id")),
                str(wr.get("head_repository_id")), wr.get("head_sha"),
                wr.get("head_branch")) != (
                doc["run-id"], identity.REPOSITORY_ID, identity.REPOSITORY_ID,
                doc["head"], WORKFLOW_REF.replace("refs/heads/", "")):
            _refuse(role + " REST row is from another run, repo or commit")
    # `entrypoint._check_outer(PRODUCTION)` -> identity.check_artifact_metadata
    # ALSO needs the two exact artifact names and this run's head branch.
    # Derive all three from the REAL REST rows (never a tag, a PR branch or an
    # expected-name literal), so the reviewed production checker has genuine
    # inputs for this branch-push rehearsal. `head-branch` is the exact branch
    # verified above against workflow_run.head_branch on BOTH rows; the
    # production identity.parse_identity still requires "v"+V for real tags,
    # and pr-rehearsal still requires its own PR branch: neither is relaxed.
    for role in ("web", "lite"):
        n = rows[role].get("name")
        if not isinstance(n, str) or not n:
            _refuse(role + " REST row has no real artifact name")
    if rows["web"]["name"] == rows["lite"]["name"]:
        _refuse("the two reviewed artifact names must be distinct")
    # report.build_report / verify_release_fields consume this exact shape;
    # the three extra keys are ignored by the pure report contract.
    return {"version": doc["version"], "head": doc["head"],
            "tree": doc["tree"], "run-id": doc["run-id"],
            "run-attempt": doc["run-attempt"],
            "web-artifact-id": doc["web-artifact-id"],
            "lite-artifact-id": doc["lite-artifact-id"],
            "web-artifact-sha256": doc["web-artifact-sha256"],
            "lite-artifact-sha256": doc["lite-artifact-sha256"],
            "web-artifact-name": rows["web"]["name"],
            "lite-artifact-name": rows["lite"]["name"],
            "head-branch": WORKFLOW_REF.replace("refs/heads/", "")}


def compose(a) -> dict:
    """One read-only parity carrier composition for the branch-push R."""
    doc = _load(Path(a.identity))
    rows = {"web": _load(Path(a.web_metadata)),
            "lite": _load(Path(a.lite_metadata))}
    ident = check_identity(doc, rows)
    web_outer, lite_outer = Path(a.web_outer), Path(a.lite_outer)
    # Reviewed byte/REST binding (outer archive SHA256 + size + row).
    for role, outer, metap in (("web", web_outer, Path(a.web_metadata)),
                               ("lite", lite_outer, Path(a.lite_metadata))):
        ep._check_outer(outer, ident, role, metap, ep.PRODUCTION)
    web_zip = ep._web_carrier(web_outer, f"photocraft-web-{ident['version']}.zip")
    lite_members, lite_carrier = ep._lite_carrier(lite_outer, ident["version"])
    lite_zip = lite_members[f"photocraft-lite-{ident['version']}.zip"]
    carrier = identity.check_lite_carrier(
        lite_members, ident["version"], ident["head"], ident["tree"],
        ident["head"], ident["run-id"], ident["run-attempt"],
        f"lite-{ident['version']}-{ident['head'][:12]}-{ident['run-id']}-1")
    if carrier["zip-sha256"] != lite_carrier["zip-sha256"]:
        _refuse("Lite carrier digest chain is inconsistent")
    web_wasm, web_info = zipio.restore_web(web_zip, ident["version"],
                                           max_wasm=zipio.MAX_GZIP_BYTES)
    lite_wasm, lite_info = zipio.read_lite_zip(lite_zip, ident["version"])
    identity.check_cli_acceptance(
        identity.json_loads(lite_members["verification.json"].decode("utf-8")),
        lite_zip, ident["version"])
    consumer_id = ep._prepare_consumer(Path(a.consumer), Path(a.consumer_lock))
    dist_sha = ep._dist_sha(Path(a.consumer))
    digests = {
        "web-artifact-sha256": ident["web-artifact-sha256"],
        "lite-artifact-sha256": ident["lite-artifact-sha256"],
        "web-zip-sha256": ep._sha(web_zip), "lite-zip-sha256": ep._sha(lite_zip),
        "web-wasm-sha256": ep._sha(web_wasm), "lite-wasm-sha256": ep._sha(lite_wasm),
    }
    if digests["lite-zip-sha256"] != carrier["zip-sha256"] \
            or digests["lite-wasm-sha256"] != lite_info["wasm-sha256"] \
            or digests["web-wasm-sha256"] != web_info["wasm-sha256"]:
        _refuse("restored module differs from the verified carrier chain")
    scratch = Path(a.scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "web.zip").write_bytes(web_zip)
    (scratch / "lite.zip").write_bytes(lite_zip)
    kit_json = scratch / "kit.json"
    probe_json = scratch / "abi-probe.json"
    cmd = ["node", str(Path(__file__).with_name("parity.mjs")),
           "--web-zip", str(scratch / "web.zip"),
           "--lite-zip", str(scratch / "lite.zip"),
           "--consumer", str(Path(a.consumer)), "--inputs", str(Path(a.fixtures)),
           "--out", str(scratch), "--version", ident["version"],
           "--expected-web-sha256", digests["web-wasm-sha256"],
           "--expected-lite-sha256", digests["lite-wasm-sha256"],
           "--json", str(kit_json)]
    if a.fonts_dir:
        cmd += ["--fonts-dir", str(Path(a.fonts_dir)),
                "--compat-toml", str(Path(a.compat_toml))]
    run = subprocess.run(cmd, capture_output=True, text=True, check=False,
                         timeout=60 * 60)
    (scratch / "parity-stdout.txt").write_text(run.stdout, encoding="utf-8")
    (scratch / "parity-stderr.txt").write_text(run.stderr, encoding="utf-8")
    if run.returncode != 0:
        _refuse(f"real consumer driver exited {run.returncode}: {run.stderr[-2000:]}")
    kit = identity.json_loads(kit_json.read_text(encoding="utf-8"))
    if any(kit.get("consumer", {}).get(k) != v for k, v in consumer_id.items()):
        _refuse("kit consumer identity differs from the prepared checkout")
    if kit.get("assertionNames") != list(report.REQUIRED_ASSERTIONS) \
            or kit.get("passed") is not True or kit.get("errors"):
        _refuse("consumer diagnostic is not a real error-free pass")
    checks = kit.get("checks")
    if not isinstance(checks, list) or any(
            not isinstance(c, dict) or c.get("pass") is not True for c in checks):
        _refuse("real consumer diagnostic has a failed check")
    # The fixed-consumer ABI probe MUST really run (same as production compose).
    (scratch / "web.wasm").write_bytes(web_wasm)
    probe = ["node", str(Path(__file__).with_name("abi-probe.mjs")),
             "--consumer", str(Path(a.consumer)),
             "--web-wasm", str(scratch / "web.wasm"), "--json", str(probe_json)]
    pr = subprocess.run(probe, capture_output=True, text=True, check=False,
                        timeout=20 * 60)
    if pr.returncode != 0:
        _refuse(f"ABI probe exited {pr.returncode}")
    probe_doc = identity.json_loads(probe_json.read_text(encoding="utf-8"))
    if probe_doc.get("consumerHead") != identity.CONSUMER_COMMIT \
            or probe_doc.get("sha256") != digests["web-wasm-sha256"] \
            or probe_doc.get("isLiteByConsumer") is not False:
        _refuse("ABI probe did not really identify this run's Web module")
    restore = {"format": web_info["format"], "parts": len(web_info["parts"]),
               "lite-marker": web_info["lite-marker"],
               "wasm-sha256": web_info["wasm-sha256"],
               "gzip-sha256": web_info["gzip-sha256"],
               "parts-file": web_info["parts-file"]}
    (scratch / "digests.json").write_bytes(report.canonical_bytes(digests))
    (scratch / "restore.json").write_bytes(report.canonical_bytes(restore))
    out = Path(a.out)
    if out.exists() or out.is_symlink():
        _refuse("report-out already contains a success report")
    # ce644aeb's reviewed formal report entry, unchanged.
    doc = rehearsal_parity.compose(
        identity=Path(a.identity), kit_path=kit_json,
        digests_path=scratch / "digests.json",
        restore_path=scratch / "restore.json",
        consumer_dist_sha256=dist_sha, out=out)
    return {"passed": doc["passed"], "cases": len(doc["cases"]),
            "assertions": len(doc["assertions"])}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="internal read-only rehearsal caller")
    for k in ("identity", "web-outer", "lite-outer", "web-metadata",
              "lite-metadata", "consumer", "consumer-lock", "fixtures",
              "scratch", "out"):
        p.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    for k in ("fonts-dir", "compat-toml"):
        p.add_argument("--" + k, dest=k.replace("-", "_"))
    a = p.parse_args(argv)
    if bool(a.fonts_dir) != bool(a.compat_toml):
        print("refused: --fonts-dir and --compat-toml go together", file=sys.stderr)
        return 1
    try:
        result = compose(a)
    except (report.Refuse, identity.Refuse, zipio.Refuse, OSError,
            ValueError, KeyError, TypeError, UnicodeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
