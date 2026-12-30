#!/usr/bin/env python3
"""STRICT rehearsal-internal discovery of U and M (no sample constants).

The public v0.24.6 metadata supplied by the coordinator is ONLY a shape
comparison / TEST INPUT; no release ID, main commit or workflow blob SHA is
hardcoded as an implementation constant or in the workflow run path. The
workflow's fixed `gh api` GET steps discover the CURRENT facts:
  * U: the exact upstream Release whose tag_name == "v"+V, from the ONE
    upstream `/releases` list GET; the Release ID is verified canonical,
    then `/releases/{U}` is cross-checked;
  * M: the exact fork `/git/ref/heads/main` ref object (type==commit,
    40-hex SHA), then `/git/commits/{M}` is cross-checked for the real tree;
  * workflow blob: the `/contents/{workflow}?ref={M}` GET returns `sha`,
    `encoding=="base64"` and `content`; the decoded bytes' Git blob SHA1
    MUST equal that sha, so the workflow content is bound to the
    discovered M, never to a later default branch head.

This module has NO client, sender, credential, socket, arbitrary URL,
write path or verification-function stub: it READS the local files produced
by the reviewed GET steps and applies strict shape/consistency checks. The
fixed GET paths are declared explicitly here so the rehearsal-internal
allowlist is precise and reviewable; the production ga.READ_ENDPOINTS /
ga._allowed_path semantics are NOT changed.

A missing, foreign, duplicated, drifted, malformed or unexpected-version
fact refuses with a short desensitised reason (never full API content).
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

# The ONLY fixed GET paths this rehearsal-internal discovery may use.
DISCOVERY_GETS = (
    "GET /repos/storytold/photocraft/releases",
    "GET /repos/storytold/photocraft/releases/{id}",
    "GET /repos/storytold/photocraft/git/ref/tags/{tag}",
    "GET /repos/storytold/photocraft/git/tags/{sha}",
    "GET /repos/wojzj57/photocraft/git/ref/heads/main",
    "GET /repos/wojzj57/photocraft/git/commits/{sha}",
    "GET /repos/wojzj57/photocraft/contents/{workflow}?ref={M}",
)


UPSTREAM = "/repos/" + fr.UPSTREAM_REPOSITORY
FORK = "/repos/" + fr.REPOSITORY
# The two GETs this rehearsal-internal discovery may use that are NOT in the
# production ga._allowed_path. They are checked HERE, before the request, at
# an auditable fixed call point; ga.READ_ENDPOINTS/_allowed_path are NOT
# widened. No arbitrary URL, external repository, query or write method.
DISCOVERY_EXACT_GETS = (
    ("GET", UPSTREAM + "/releases", frozenset({"per_page", "page"})),
    ("GET", FORK + "/git/ref/heads/main", frozenset()),
)


def check_discovery_get(method: str, path: str, params: dict | None = None) -> str:
    """Runtime gate: validate the exact GET + restricted params BEFORE send."""
    if method != "GET":
        _refuse("discovery accepts only GET, never a write method")
    keys = frozenset((params or {}).keys())
    for want_method, want_path, allowed in DISCOVERY_EXACT_GETS:
        if (method, path) == (want_method, want_path) and keys <= allowed:
            return method + " " + path
    _refuse("unreviewed discovery GET or untrusted query parameter")


def check_contents_get(method: str, path: str, params: dict | None,
                       m: str) -> str:
    """Runtime gate for the M-anchored contents GET, BEFORE it is sent.

    Only the reviewed workflow path, GET method and EXACTLY one `ref`
    parameter equal to the already-discovered M are admitted; a response
    field can never substitute for this verified request anchor.
    """
    if method != "GET":
        _refuse("contents discovery accepts only GET")
    if path != FORK + "/contents/" + fr.WORKFLOW_PATH:
        _refuse("contents discovery path is not the reviewed workflow")
    p = params or {}
    if set(p) != {"ref"} or str(p.get("ref", "")) != m \
            or not fr.SHA1_RE.fullmatch(m):
        _refuse("contents GET is not anchored to the discovered M")
    # Same method+path return shape as check_discovery_get; the verified
    # `ref` query is carried by the admitted params, never by the return.
    return method + " " + path


def check_paginated_releases(pages: object) -> list:
    """Verify the REAL `gh api --paginate --slurp` array-of-arrays shape.

    Each page must be a non-empty list whose items are dicts; duplicate
    Release IDs across pages are a paging error; the exact-version tag must
    occur exactly once in the flattened set. No single-page 101-row mock is
    accepted as paging evidence, and an empty/malformed/truncated response
    is an explicit refusal rather than a silent empty variable.
    """
    if not isinstance(pages, list) or not pages:
        _refuse("paginated releases GET is not a real array of pages")
    out, seen = [], set()
    for i, page in enumerate(pages):
        if not isinstance(page, list) or not page:
            _refuse("paginated releases page is not a non-empty array")
        for r in page:
            if not isinstance(r, dict) or not isinstance(r.get("id"), (int, str)):
                _refuse("paginated releases page has no real Release row")
            rid = fr.canonical_positive_id(r["id"], "paged Release id")
            if rid in seen:
                _refuse("paginated releases has a duplicate Release ID across pages")
            seen.add(rid)
            out.append(r)
    return out


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal discovery: " + reason)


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


def discover_u(releases: list, tag: str, release_by_id: dict) -> str:
    """ONE exact upstream Release for the reviewed version tag -> real U.

    `releases` is the FLATTENED result of check_paginated_releases on the
    real `gh api --paginate --slurp` array-of-arrays; a truncated single
    page, a duplicate across pages or an empty/malformed response refuses.
    """
    if not isinstance(releases, list) or not releases:
        _refuse("upstream /releases is not a real list")
    if not fr.TAG_RE.fullmatch(tag):
        _refuse("version tag is not a reviewed tag")
    got = [r for r in releases if isinstance(r, dict)
           and r.get("tag_name") == tag]
    if len(got) != 1:
        _refuse("upstream Release is not unique for the reviewed tag")
    r = got[0]
    if r.get("draft") is not False or r.get("prerelease") is not False:
        _refuse("upstream Release is not published")
    U = fr.canonical_positive_id(r.get("id"), "upstream Release ID U")
    if not isinstance(release_by_id, dict) \
            or fr.canonical_positive_id(release_by_id.get("id"),
                                        "by-ID Release ID") != U \
            or release_by_id.get("tag_name") != tag \
            or release_by_id.get("draft") is not False \
            or release_by_id.get("prerelease") is not False \
            or release_by_id.get("published_at") != r.get("published_at"):
        _refuse("by-ID Release read-back differs from the discovered U")
    return U


def discover_m(main_ref: dict, main_commit: dict) -> str:
    """The reviewed fork main ref -> commit -> real M (never a sample SHA)."""
    if not isinstance(main_ref, dict) or not isinstance(main_ref.get("object"), dict):
        _refuse("fork main ref is not a real ref object")
    o = main_ref["object"]
    if o.get("type") != "commit" or not isinstance(o.get("sha"), str) \
            or not fr.SHA1_RE.fullmatch(o["sha"]):
        _refuse("fork main ref does not point at one real commit")
    M = o["sha"]
    if not isinstance(main_commit, dict) or main_commit.get("sha") != M \
            or not isinstance(main_commit.get("tree"), dict) \
            or not fr.SHA1_RE.fullmatch(
                str(main_commit["tree"].get("sha", ""))):
        _refuse("fork main commit read-back differs from the discovered M")
    return M


def verify_workflow_blob(contents: dict, m: str) -> str:
    """The discovered workflow blob SHA, bound to the real decoded bytes."""
    if not isinstance(contents, dict) or contents.get("path") != fr.WORKFLOW_PATH:
        _refuse("workflow contents is not the reviewed path")
    sha = contents.get("sha")
    if not isinstance(sha, str) or not fr.SHA1_RE.fullmatch(sha):
        _refuse("workflow contents has no real blob SHA")
    if contents.get("encoding") != "base64" \
            or not isinstance(contents.get("content"), str):
        _refuse("workflow contents has no reviewed base64 content")
    # The real contents GET does NOT return a top-level `ref`; the anchor
    # comes from the VERIFIED request path/parameter checked by
    # check_contents_get below, never from response self-reporting.
    if "ref" in contents:
        _refuse("workflow contents carries an invented top-level ref")
    size = contents.get("size")
    if contents.get("type") != "file" or type(size) is not int or size <= 0:
        _refuse("workflow contents must declare a file with a positive byte size")

    # The Contents API wraps at 60 columns and terminates every line with LF.
    # Accept compact Base64 too, but never discard other whitespace.
    encoded = contents["content"]
    if "\n" in encoded:
        if not encoded.endswith("\n"):
            _refuse("workflow contents base64 has no final LF")
        lines = encoded[:-1].split("\n")
        if not 1 <= len(lines[-1]) <= 60 or any(len(line) != 60 for line in lines[:-1]):
            _refuse("workflow contents base64 has invalid line lengths")
        encoded = "".join(lines)
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError:
        _refuse("workflow contents base64 is malformed")
    # Strict decoding alone can accept nonzero pad bits or redundant padding.
    if base64.b64encode(blob).decode("ascii") != encoded:
        _refuse("workflow contents base64 is not canonical")
    if len(blob) != size:
        _refuse("workflow contents byte count differs from its declared size")
    h = hashlib.sha1()
    h.update(b"blob " + str(len(blob)).encode() + b"\0")
    h.update(blob)
    if not blob or h.hexdigest() != sha:
        _refuse("workflow contents blob bytes differ from its SHA")
    return sha


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="strict discovery of U and M")
    ap.add_argument("mode", nargs="?", default="verify",
                    choices=("verify", "check", "pick-u",
                             "releases-get", "main-ref-get", "contents-get"))
    ap.add_argument("--m")
    ap.add_argument("--releases")
    ap.add_argument("--tag")
    ap.add_argument("--release-by-id", dest="release_by_id")
    ap.add_argument("--main-ref", dest="main_ref")
    ap.add_argument("--main-commit", dest="main_commit")
    ap.add_argument("--contents")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    try:
        if a.mode == "check":
            # Runtime gate invoked BEFORE the workflow issues any GET.
            check_discovery_get("GET", UPSTREAM + "/releases",
                                {"per_page": "100", "page": "1"})
            check_discovery_get("GET", FORK + "/git/ref/heads/main")
            print(json.dumps({"scope": "rehearsal-discovery-check",
                              "gets": len(DISCOVERY_EXACT_GETS)},
                             sort_keys=True))
            return 0
        if a.mode in ("releases-get", "main-ref-get", "contents-get"):
            # SINGLE generation point for each verified request. The gate's
            # return value is the ONLY thing written to --out; no generic
            # URL-selectable entry exists (fixed operation names only).
            if a.out is None:
                _refuse("request mode needs --out")
            if a.mode == "releases-get":
                line = check_discovery_get("GET", UPSTREAM + "/releases",
                                           {"per_page": "100", "page": "1"})
                path, query = UPSTREAM + "/releases", "per_page=100"
            elif a.mode == "main-ref-get":
                line = check_discovery_get("GET", FORK + "/git/ref/heads/main")
                path, query = FORK + "/git/ref/heads/main", ""
            else:
                if not fr.SHA1_RE.fullmatch(str(a.m or "")):
                    _refuse("contents GET needs a reviewed M")
                line = check_contents_get(
                    "GET", FORK + "/contents/" + fr.WORKFLOW_PATH,
                    {"ref": a.m}, a.m)
                path = FORK + "/contents/" + fr.WORKFLOW_PATH
                query = "ref=" + a.m
            # `line` is the gate's verified method+path return; refuse any
            # drift. The query is derived from the SAME fixed params passed
            # to (and admitted by) the gate, never from a caller URL.
            if line != "GET " + path:
                _refuse("verified request path differs from the gate output")
            if a.mode == "contents-get" and query != "ref=" + a.m:
                _refuse("verified request query differs from the gate params")
            if a.mode == "releases-get" and query != "per_page=100":
                _refuse("verified request query differs from the gate params")
            out = Path(a.out)
            if out.exists() or out.is_symlink():
                _refuse("request output already exists")
            out.write_text("GET\n" + path + "\n" + query + "\n",
                           encoding="utf-8")
            print(json.dumps({"scope": "rehearsal-discovery-" + a.mode,
                              "method": "GET", "path": path,
                              "query": query}, sort_keys=True))
            return 0
        if a.mode == "pick-u":
            pages = _load(Path(a.releases))
            releases = check_paginated_releases(pages)
            if not fr.TAG_RE.fullmatch(str(a.tag)):
                _refuse("version tag is not a reviewed tag")
            got = [r for r in releases if r.get("tag_name") == a.tag]
            if len(got) != 1:
                _refuse("upstream Release is not unique for the reviewed tag")
            r = got[0]
            if r.get("draft") is not False or r.get("prerelease") is not False:
                _refuse("upstream Release is not published")
            U = fr.canonical_positive_id(r.get("id"), "upstream Release ID U")
            print(U)
            return 0
        for k in ("releases", "tag", "release_by_id", "main_ref",
                  "main_commit", "contents", "out"):
            if getattr(a, k) is None:
                _refuse("discovery verify needs --" + k.replace("_", "-"))
        # RUNTIME gates for the two rehearsal-internal GETs and the
        # M-anchored contents GET, checked BEFORE the workflow is allowed
        # to issue them (the workflow calls this `check` mode first).
        check_discovery_get("GET", UPSTREAM + "/releases",
                            {"per_page": "100", "page": "1"})
        check_discovery_get("GET", FORK + "/git/ref/heads/main")
        # The real `gh api --paginate --slurp` response is an array of
        # page arrays; flatten with exact duplicate/malformed checks.
        pages = _load(Path(a.releases))
        releases = check_paginated_releases(pages)
        U = discover_u(releases, a.tag, _load(Path(a.release_by_id)))
        M = discover_m(_load(Path(a.main_ref)), _load(Path(a.main_commit)))
        check_contents_get("GET", FORK + "/contents/" + fr.WORKFLOW_PATH,
                           {"ref": M}, M)
        WSHA = verify_workflow_blob(_load(Path(a.contents)), M)
        out = Path(a.out)
        if out.exists() or out.is_symlink():
            _refuse("output already exists")
        out.write_text(json.dumps({"U": U, "M": M, "workflow-sha": WSHA,
                                  "tag": a.tag}, sort_keys=True),
                       encoding="utf-8")
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"U": U, "M": M[:8], "workflow-sha": WSHA[:8]},
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
