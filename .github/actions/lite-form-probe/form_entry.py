#!/usr/bin/env python3
"""Seal the reviewed preview from ARCHIVED VERIFIED ORIGINALS (r6).

NO network, NO credentials, NO writes, NO execution of downloaded content.

`seal_from_originals` consumes the SAME `BatchOriginal.object()` directory
that T0 preview and T1 re-read both get from the reviewed read-only caller
(`source_contract.load_originals`, produced by `form_source.read_batch`).
NO `offline_simulator.Fixture`, fixed source-A, sample ids/times or test
program in the formal entry. The six create fields and the ordered 29
assets come from `create_fields` and `assets` (verified handles), NEVER
from `expected_assets`. A different valid batch changes the visible digest.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
# The reviewed shared modules live in the repository's `.github/fork-release`
# directory. Anchor from THIS file (as tests/read_originals.py does), so the
# import works under `-I -S -B` from ANY cwd, with no PYTHONPATH, sitecustomize,
# copied `frozen/` library, machine absolute path or external sys.path injection.
# This is a load-path fix ONLY; no approval/form logic is changed.
REPO_ROOT = ROOT.parents[2]
sys.path.insert(0, str(REPO_ROOT / ".github" / "fork-release"))
import fork_release as fr  # noqa: E402
import owner_batch as ob  # noqa: E402
from form_check import seal_preview  # noqa: E402
from source_contract import Refuse, load_originals  # noqa: E402


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def h(obj) -> str:
    return hashlib.sha256(canon(obj)).hexdigest()


def make_owner_policy(o: dict):
    """The reviewed OwnerPolicy bound to the ORIGINALS' real identity."""
    order = ob.reviewed_manifest(o["version"])
    if tuple(sorted(order)) != tuple(sorted(r["name"] for r in o["assets"])):
        raise Refuse("verified assets differ from the reviewed 29-name matrix")
    return ob.OwnerPolicy(
        kind="pc26-owner-batch-policy-v2", schema=ob.SCHEMA,
        owner=ob.OwnerIdentity(login="wojzj57", id="44139210", type="User"),
        repository=fr.REPOSITORY, repository_id=fr.REPOSITORY_ID,
        version=o["version"], tag="v" + o["version"],
        source_sha=o["source_sha"], tree_sha=o["tree_sha"],
        run_id=o["build_id"], inventory_id=o["build_id"],
        manifest_digest=ob.manifest_digest(order),
        create_body=dict(o["create_fields"]),
        minimum_permissions=("contents: write (draft only)", "actions: read"),
        publish=0)


def seal_from_originals(d: Path) -> dict:
    """THE formal-entry preview sealer. No fixture/sample fallback."""
    o = load_originals(d)
    order = ob.reviewed_manifest(o["version"])
    policy = make_owner_policy(o)
    create = dict(o["create_fields"])
    # The ordered 29 rows are the VERIFIED handles' (name, bytes, sha256),
    # not the expected-name list; `SHA256SUMS.txt` is last by contract.
    rows = tuple({"order": i, "name": r["name"], "size": r["bytes"],
                  "sha256": r["sha256"]}
                 for i, r in enumerate(o["assets"]))
    if tuple(x["name"] for x in rows) != order:
        raise Refuse("verified assets are not in the reviewed order")
    sd = h({"source": "pc26-sealed-first-source-head-v6",
            "build_id": o["build_id"], "source_sha": o["source_sha"],
            "tree_sha": o["tree_sha"], "version": o["version"],
            "groups": o["groups"], "assets": [dict(r) for r in o["assets"]]})
    note = " ".join(("pc26-lite-form-v6", "wojzj57", o["build_id"], "1",
                     o["build_id"], h(create),
                     h([r["name"] for r in rows]),
                     h([dict(r) for r in rows]), sd))
    preview = seal_preview(
        version=o["version"], tag="v" + o["version"],
        build_id=o["build_id"], build_attempt=o["build_attempt"],
        source_sha=o["source_sha"], tree_sha=o["tree_sha"],
        inventory_id=o["build_id"], source_digest=sd,
        evidence_digest=h({"source": "pc26-batch-originals-evidence-v6",
                           "originals": o}),
        receipt_digest=h({"source": "pc26-batch-originals-receipt-v6",
                          "fingerprints": [dict(r) for r in rows],
                          "build": o["build_id"]}),
        plan_digest=h({"source": "pc26-batch-originals-plan-v6",
                       "create": create, "assets": [dict(r) for r in rows],
                       "build": o["build_id"]}),
        policy_digest=ob.check_owner_policy(policy),
        create=create, rows=rows, note=note)
    return {"preview": preview, "originals": o, "create": create, "rows": rows,
            "policy": policy}
