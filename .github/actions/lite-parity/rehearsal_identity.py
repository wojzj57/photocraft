#!/usr/bin/env python3
"""Read-only resolver of the exact branch-push rehearsal R identity.

Inputs are the SAME-run REST artifact rows (`gh api .../artifacts`), supplied
as a JSON array by the reviewed workflow step. This module has NO network
client, token or credential: it only reads the file and applies the strict
binding to `rehearsal_caller.check_identity`. It is an INTERNAL step for one
fixed reviewed workflow; no public API, permission or production change.

It emits three files: the reviewed identity document and the exact two REST
rows (one per immutable artifact ID). A duplicate name, missing row, expired
artifact, foreign run/repo/commit/branch, wrong digest or missing Lite output
is a controlled nonzero refusal, never a same-name-first or expected-name
fallback. This is the GENERATION stage only: the real byte/identity check
happens afterwards in rehearsal_caller.py / the reviewed pure contracts.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import identity  # noqa: E402
import rehearsal_caller as rc  # noqa: E402


def resolve(rows: list, env: dict) -> tuple[dict, dict, dict]:
    if not isinstance(rows, list) or not rows:
        raise identity.Refuse("no real REST artifact rows for this run")
    want = {
        "repository": identity.REPOSITORY,
        "repository-id": identity.REPOSITORY_ID,
        "workflow": "Fork platforms rehearsal (explicit, no release)",
        "ref": rc.WORKFLOW_REF, "event-name": rc.EVENT,
        "actor": "wojzj57", "actor-id": "44139210",
        "version": env["VERSION"], "head": env["SOURCE_SHA"],
        "tree": env["TREE_SHA"], "run-id": env["GITHUB_RUN_ID"],
        "run-attempt": "1",
        "web-artifact-id": "", "lite-artifact-id": "",
        "web-artifact-sha256": "", "lite-artifact-sha256": "",
        "scope": rc.SCOPE,
    }
    # The Web group name is a REVIEWED name used only to LOCATE candidates;
    # the immutable ID + REST row are the authority (no same-name-first).
    web_name = "release-web"
    lite_name = env["LITE_NAME"]
    by_name = {}
    for r in rows:
        n = r.get("name")
        by_name.setdefault(n, []).append(r)
    for n in (web_name, lite_name):
        if len(by_name.get(n, [])) != 1:
            raise identity.Refuse("artifact name is not unique: " + str(n))
    web, lite = by_name[web_name][0], by_name[lite_name][0]
    if str(lite.get("id")) != env["LITE_ID"]:
        raise identity.Refuse("Lite REST ID differs from the verified job output")
    if identity.bare_digest(lite.get("digest")) != env["LITE_DIGEST"]:
        raise identity.Refuse("Lite REST digest differs from the verified job output")
    want["web-artifact-id"] = str(web["id"])
    want["lite-artifact-id"] = str(lite["id"])
    want["web-artifact-sha256"] = identity.bare_digest(web.get("digest"))
    want["lite-artifact-sha256"] = identity.bare_digest(lite.get("digest"))
    ident = dict(want)
    # The SAME strict checker used by the internal caller, so resolution and
    # report production can never disagree about R's identity.
    rc.check_identity(ident, {"web": web, "lite": lite})
    return ident, web, lite


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="resolve R identity from REST rows")
    for k in ("rows", "identity-out", "web-row-out", "lite-row-out"):
        p.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = p.parse_args(argv)
    try:
        env = dict(os.environ)
        for k in ("VERSION", "SOURCE_SHA", "TREE_SHA", "GITHUB_RUN_ID",
                  "LITE_ID", "LITE_NAME", "LITE_DIGEST"):
            if not env.get(k):
                raise identity.Refuse("reviewed workflow env has no " + k)
        raw = Path(a.rows).read_text(encoding="utf-8")
        def no_dup(pairs):
            seen = set()
            for k, _ in pairs:
                if k in seen:
                    raise identity.Refuse("duplicate key in the REST rows")
                seen.add(k)
            return dict(pairs)
        rows = json.loads(raw, object_pairs_hook=no_dup)
        ident, web, lite = resolve(rows, env)
        for path, obj in ((a.identity_out, ident), (a.web_row_out, web),
                         (a.lite_row_out, lite)):
            q = Path(path)
            if q.exists() or q.is_symlink():
                raise identity.Refuse("output already exists: " + q.name)
            q.write_text(json.dumps(obj, sort_keys=True), encoding="utf-8")
    except (identity.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"scope": rc.SCOPE, "web-id": ident["web-artifact-id"],
                      "lite-id": ident["lite-artifact-id"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
