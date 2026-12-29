#!/usr/bin/env python3
"""Verify the reviewed GET shapes for the read-only rehearsal source view.

INTERNAL step of the one reviewed rehearsal workflow. The workflow's fixed
`gh api` GETs stay inside the adapter's reviewed precise read-only entry set
(ga.READ_ENDPOINTS / ga._allowed_path): `/releases`, `/releases/{id}`,
`/git/ref/tags/{tag}`, `/git/tags/{sha}`, `/git/commits/{sha}` and
`/contents/{workflow}?ref={M}`. There is NO `/releases/tags/{tag}` or
`/git/ref/heads/main` GET: those are not in the reviewed allowlist and a
default-branch head could drift after M was verified.

This module only READS local files produced by the reviewed GETs and applies
exact shape checks; it has no client, sender, credential, socket, arbitrary
URL or write path. The `contents` object must carry `sha`, `path`,
`encoding=="base64"` and a real `content` whose decoded bytes hash to the
reviewed workflow blob SHA, anchored to the ALREADY VERIFIED M (never the
subsequent default branch head). Any missing, foreign, drifted or malformed
field refuses with a short desensitised reason (never full API content).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal gets: " + reason)


def _no_dup(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            _refuse("duplicate key in a REST GET object")
        seen.add(k)
    return dict(pairs)


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"),
                         object_pairs_hook=_no_dup)
    except (OSError, ValueError, TypeError):
        _refuse("REST GET file is unreadable")


def check_release_list(release: dict, tag: str, u: str) -> dict:
    """Verify the ONE exact Release from the reviewed /releases/{id} GET."""
    if not isinstance(release, dict):
        _refuse("upstream /releases/{id} is not a real object")
    if release.get("tag_name") != tag:
        _refuse("upstream Release is not the reviewed tag")
    if release.get("draft") is not False or release.get("prerelease") is not False \
            or not isinstance(release.get("published_at"), str):
        _refuse("upstream Release is not a published non-prerelease")
    if fr.canonical_positive_id(release.get("id"), "upstream Release ID U") != u:
        _refuse("upstream Release ID differs from the reviewed U")
    return release


def check_fork_main_ref(ref: dict, m: str) -> None:
    """The reviewed /git/commits/{M} shape: M is ALREADY VERIFIED, no ref head."""
    if not isinstance(ref, dict) or ref.get("sha") != m:
        _refuse("fork main commit does not match the reviewed M")
    if not isinstance(ref.get("tree"), dict) \
            or not fr.SHA1_RE.fullmatch(str(ref["tree"].get("sha", ""))):
        _refuse("fork main commit has no real tree")


def check_contents(obj: dict, m: str, wsha: str) -> None:
    """contents GET anchored to the verified M, with real decoded blob bytes."""
    if not isinstance(obj, dict) or obj.get("path") != fr.WORKFLOW_PATH:
        _refuse("workflow contents is not the reviewed path")
    if obj.get("encoding") != "base64" or not isinstance(obj.get("content"), str):
        _refuse("workflow contents has no reviewed base64 content")
    if obj.get("sha") != wsha:
        _refuse("workflow contents sha differs from the reviewed blob")
    # The real contents GET has no top-level `ref`: M is bound by the
    # checked request parameter (check_contents_get), not by a response
    # field that an untrusted body could self-report.
    if "ref" in obj:
        _refuse("workflow contents carries an invented top-level ref")
    try:
        blob = base64.b64decode(obj["content"], validate=True)
    except (ValueError, TypeError):
        _refuse("workflow contents base64 is malformed")
    if not blob or not _git_blob_sha(blob, wsha):
        _refuse("workflow contents blob bytes differ from the reviewed sha")


def _git_blob_sha(blob: bytes, want: str) -> bool:
    """Git blob SHA1 of the reviewed workflow content (exact, no network)."""
    h = hashlib.sha1()
    h.update(b"blob " + str(len(blob)).encode() + b"\0")
    h.update(blob)
    return h.hexdigest() == want


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="verify reviewed GET shapes")
    for k in ("releases", "tag", "tag-ref", "fork-main", "fork-main-ref",
              "contents", "m", "workflow-sha", "release-id"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = ap.parse_args(argv)
    try:
        if not fr.SHA1_RE.fullmatch(a.m) or not fr.SHA1_RE.fullmatch(a.workflow_sha):
            _refuse("M or workflow SHA is not a real 40-hex Git object")
        if not fr.DECIMAL_RE.fullmatch(a.release_id):
            _refuse("upstream Release ID is not a real external ID")
        r = check_release_list(_load(Path(a.releases)), a.tag, a.release_id)
        tag_ref = _load(Path(a.tag_ref))
        if not isinstance(tag_ref, dict) or tag_ref.get("ref") != \
                "refs/tags/" + a.tag:
            _refuse("tag ref is not the exact reviewed ref object")
        check_fork_main_ref(_load(Path(a.fork_main_ref)), a.m)
        fm = _load(Path(a.fork_main))
        if not isinstance(fm, dict) or fm.get("sha") != a.m:
            _refuse("fork main commit differs from the reviewed M")
        check_contents(_load(Path(a.contents)), a.m, a.workflow_sha)
        # target_commitish is NEVER used as T; only ga._deref_tag decides T.
        # No output emission: the reviewed /releases/{id} object is passed
        # directly to rehearsal_source.py as --upstream.
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"tag": a.tag, "M": a.m[:8],
                      "workflow-sha": a.workflow_sha[:8]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
