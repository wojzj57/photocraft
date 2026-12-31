#!/usr/bin/env python3
"""TEST-SIDE ONLY adapter: materialize a controlled BatchOriginal directory.

Never called by the workflow. Produces `originals.json` shaped exactly like
`form_source.read_batch(...).object()` (six `create_fields`, 29 VERIFIED
`assets` rows, `groups` 12->26, `handles_verified`, `history_complete`),
`history.json` (the same 6-key record set) and `source.json` (the full
SourceBundle proof) in a test-owned directory, for offline rehearsal only.

A DIFFERENT valid batch (build id / source sha / assets) changes the visible
preview digest. `history_complete=False` is rejected by the formal entry.
All values are local test data, isolated from platform facts; no network,
credentials or writes outside --dir.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
# Anchor the reviewed shared modules from THIS file's repository path (see
# form_entry.py / tests/read_originals.py): works with `-I -S -B` from any
# cwd, no PYTHONPATH, sitecustomize, copied `frozen/` dir, machine absolute
# path or external sys.path injection. TEST-SIDE load path only.
REPO_ROOT = ROOT.parents[2]
sys.path.insert(0, str(REPO_ROOT / ".github" / "fork-release"))
from evidence_source import SourceBundle, SCHEMA, REPOSITORY, REPOSITORY_ID, OWNER  # noqa: E402
from form_entry import seal_from_originals  # noqa: E402
import fork_release as fr  # noqa: E402


def h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description="test-side BatchOriginal adapter")
    ap.add_argument("--dir", required=True)
    ap.add_argument("--build-id", default="51000000001")
    ap.add_argument("--source-sha", default="a" * 40)
    ap.add_argument("--tree-sha", default="b" * 40)
    ap.add_argument("--version", default="0.24.7")
    ap.add_argument("--conf-run", default="52319990002")
    ap.add_argument("--conf-attempt", default="1")
    ap.add_argument("--history-json", default="[]")
    ap.add_argument("--history-complete", default="true")
    ap.add_argument("--variant", default="")
    a = ap.parse_args()
    d = Path(a.dir); d.mkdir(parents=True, exist_ok=True)
    expected = list(fr.expected_asset_names(a.version))
    order = list(fr.expected_asset_names(a.version))
    # `assets` = VERIFIED handles (name/bytes/sha256), not expected names.
    order = list(sorted(set(order) - {"SHA256SUMS.txt"})) + ["SHA256SUMS.txt"]
    assets = [{"order": i, "name": n,
               "bytes": 64 + i,
               "sha256": h({"n": n, "build": a.build_id,
                            "sha": a.source_sha})}
              for i, n in enumerate(order)]
    if a.variant:
        assets[0]["sha256"] = h({"variant": a.variant, "name": assets[0]["name"]})
    create = {"tag_name": "v" + a.version,
              "target_commitish": a.source_sha,
              "name": "photocraft-" + a.version,
              "body": "pc26-lite-form-v6 read-only create intent",
              "draft": True, "prerelease": False}
    hist = json.loads(a.history_json)
    rows = [{"confirmation_id": r.get("confirmation_id", "c0"),
             "approved_at": r.get("approved_at", "20261228T120000Z"),
             "run_id": r.get("run_id", "52319990000"),
             "run_attempt": r.get("run_attempt", "1"),
             "preview_digest": r.get("preview_digest", "0" * 64),
             "attestation_digest": r.get("attestation_digest", "2" * 64)}
            for r in hist]
    orig = {"build_id": a.build_id, "build_attempt": "1",
            "version": a.version, "source_sha": a.source_sha,
            "tree_sha": a.tree_sha,
            "create_fields": create,
            "assets": assets,
            "groups": {k: list(v) for k, v in
                       fr.expected_groups(a.version).items()},
            "handles_verified": True,
            "history": [dict(r) for r in rows],
            "history_complete": a.history_complete == "true",
            "history_unavailable": a.history_complete != "true"}
    (d / "originals.json").write_text(json.dumps(orig, sort_keys=True),
                                      encoding="utf-8")
    (d / "history.json").write_text(json.dumps([dict(r) for r in rows],
                                              sort_keys=True), encoding="utf-8")
    built = seal_from_originals(d)
    p = built["preview"]
    # Bind history rows' preview_digest to THIS preview before sealing proof.
    for r in rows:
        r["preview_digest"] = p.preview_digest
    orig["history"] = [dict(r) for r in rows]
    (d / "originals.json").write_text(json.dumps(orig, sort_keys=True),
                                      encoding="utf-8")
    (d / "history.json").write_text(json.dumps([dict(r) for r in rows],
                                              sort_keys=True), encoding="utf-8")
    b = SourceBundle(
        schema=SCHEMA, repository=REPOSITORY, repository_id=REPOSITORY_ID,
        build_id=a.build_id, build_attempt="1", source_sha=a.source_sha,
        tree_sha=a.tree_sha, preview_digest=p.preview_digest,
        evidence_digest=p.evidence_digest, receipt_digest=p.receipt_digest,
        confirmation_run_id=a.conf_run, confirmation_attempt=a.conf_attempt,
        actor={"login": OWNER[0], "id": OWNER[1], "type": OWNER[2]},
        time_source="date-u", observed_at="20261228T120000Z",
        reads_complete=True, history_complete=True,
        history=tuple(rows), attestation_digest="")
    b = SourceBundle(**{**b.__dict__, "attestation_digest": b.digest()})
    (d / "source.json").write_text(json.dumps(
        {**b.object(), "attestation_digest": b.attestation_digest},
        sort_keys=True), encoding="utf-8")
    print(json.dumps({"preview_digest": p.preview_digest, "note": p.note,
                      "rows": len(p.rows), "history_rows": len(rows)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
