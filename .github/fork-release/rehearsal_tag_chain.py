#!/usr/bin/env python3
"""Verify and accumulate ONE reviewed annotated-tag object (no network).

INTERNAL verified step of the one reviewed rehearsal workflow. The workflow's
bounded loop fetches `git/tags/{sha}` through the fixed reviewed GET path;
this module checks that the returned object's own `sha` equals the exact
40-hex SHA it was fetched by, that its `object` is a dict with a canonical
40-hex SHA and an exact `commit`/`tag` type, and then stores it in the
tag-objects map for `rehearsal_source` -> `ga._deref_tag`. No client, sender,
credential, socket, arbitrary URL or write outside the given map. A missing,
foreign, duplicated, malformed or unexpected-type object refuses with a short
desensitised reason (never full API content).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal tag chain: " + reason)


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        _refuse("tag object GET file is unreadable")


def check(obj: dict, sha: str, objects: dict) -> dict:
    if not fr.SHA1_RE.fullmatch(sha):
        _refuse("tag object SHA is not a real 40-hex Git object")
    if not isinstance(obj, dict) or str(obj.get("sha")) != sha:
        _refuse("tag object ID does not match the GET path")
    if not isinstance(obj.get("object"), dict):
        _refuse("annotated tag object has no target")
    t = obj["object"]
    if t.get("type") not in ("commit", "tag") \
            or not isinstance(t.get("sha"), str) \
            or not fr.SHA1_RE.fullmatch(t["sha"]):
        _refuse("annotated tag target has no reviewed type and SHA")
    if sha in objects:
        _refuse("duplicate annotated tag object")
    return {**objects, sha: obj}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="verify one annotated tag object")
    ap.add_argument("--tag-object", dest="tag_object", required=True)
    ap.add_argument("--objects", required=True)
    ap.add_argument("--sha", required=True)
    a = ap.parse_args(argv)
    try:
        p = Path(a.objects)
        objects = _load(p) if p.is_file() else {}
        if not isinstance(objects, dict):
            _refuse("tag objects map is not an object")
        merged = check(_load(Path(a.tag_object)), a.sha, objects)
        p.write_text(json.dumps(merged, sort_keys=True), encoding="utf-8")
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"tag-objects": len(merged)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
