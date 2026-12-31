#!/usr/bin/env python3
"""DEDICATED READ-ONLY source view for the explicit no-publish rehearsal R.

This exists because `form_producer._source_from_plan` reconstructs a
PRODUCTION `fr.Source` (tag="v"+V, event=workflow_dispatch,
ref=refs/tags/v<V>, workflow-path=fork-release.yml) from the first-pass
inventory carrier's `plan.json`. A branch-push rehearsal has no such tag or
dispatch, so its plan.source must NOT claim one. Instead this module supplies
the REAL, GET-verified upstream/workflow facts that the reviewed completed-run
read side cross-checks, WITHOUT fabricating a tag, release, approval source,
write authorization or production run identity.

Inputs (all from reviewed read-only GETs of the SAME run/version):
  * `--identity` : the exact R identity document (rehearsal_originals.build),
                   with the 15 REST carriers and 20 job names;
  * `--upstream` : the flat `gh api` slurp of the reviewed upstream Release
                   GET for the tag `v<V>` (real Release object: id, tag_name,
                   published_at, draft, prerelease, name, body);
  * `--tag-ref`  : the reviewed `git/ref/tags/v<V>` GET (real tag -> T);
  * `--fork-main`: the reviewed fork main Git commit GET (real M);
  * `--run`      : current run GET including its resolved reusable workflows;
  * `--workflow` : the reviewed workflow file GET (real workflow-sha);
  * `--out`      : fresh `source.json` for rehearsal_inventory.

Every value is verified with the EXISTING reviewed pure functions
(`fr._dec`, `fr._sha`, `fr._utc`, `fr.canonical_positive_id`,
`fr.verify_upstream_release`, `ga._upstream` shape) and bound to the exact
R identity from the carrier REST rows (`workflow_run.head_sha`,
`repository_id`, `head_repository_id`, `run.id`). No network client, token,
credential, write permission, environment, service, production task, tag
claim, PR semantics, publish path or fixture default. A missing, foreign,
expired, cross-batch, duplicated or inconsistent fact refuses with a nonzero
status and writes no success file. `ga.WriteAuthorization` and every write
gate are untouched: history remains UNVERIFIED and the confirmation entry
must still refuse.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402
import rehearsal_inventory as ri  # noqa: E402
import rehearsal_readback as rr  # noqa: E402

SCOPE = ri.SCOPE


def _sha(value, label):
    """One real 40-hex Git object SHA with the reviewed exact error."""
    if not isinstance(value, str) or not fr.SHA1_RE.fullmatch(value):
        _refuse(label + " is not a 40-hex Git object")
    return value


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal source view: " + reason)


def _no_dup(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            _refuse("duplicate key in a REST GET object")
        seen.add(k)
    return dict(pairs)


def _load(path: Path) -> dict:
    try:
        obj = fr._json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, UnicodeError):
        _refuse("input is unreadable: " + path.name)
    if not isinstance(obj, dict):
        _refuse("input is not an object: " + path.name)
    return obj


class _LocalUpstreamClient:
    """RESTRICTED local-only GET client for the reviewed `ga._deref_tag`.

    It serves ONLY the exact upstream tag-ref path and (for annotated tags)
    the exact `git/tags/{sha}` objects supplied by the workflow's reviewed
    GET steps. It has NO sender, credential, socket, redirect host or
    arbitrary URL: any other path is a controlled ApiRefuse. This lets the
    GENERATION entry use the SAME `ga._deref_tag` resolution rule (exact
    ref/type, 40-hex SHA, 4-hop bound, final kind=="commit") as the
    completed-run read-back, so T can never be a tag object SHA.
    """
    def __init__(self, tag: str, tag_ref: dict, tag_objects: dict):
        self.tag, self.tag_ref, self.tag_objects = tag, tag_ref, tag_objects

    def get(self, path: str, purpose: str):
        if path == ga.UPSTREAM + "/git/ref/tags/" + self.tag:
            return self.tag_ref
        prefix = ga.UPSTREAM + "/git/tags/"
        if path.startswith(prefix) and path[len(prefix):] in self.tag_objects \
                and "/" not in path[len(prefix):]:
            return self.tag_objects[path[len(prefix):]]
        raise ga.ApiRefuse("unreviewed upstream tag dereference GET")


def build(identity: dict, upstream: dict, tag_ref: dict,
          fork_main: dict, workflow: dict, *,
          run: dict, tag_objects: dict | None = None) -> dict:
    """Bind the real GET facts into an explicitly read-only source view."""
    if identity.get("scope") != SCOPE:
        _refuse("identity is not the fixed rehearsal collection scope")
    v = identity.get("version")
    fr._check_version(v)
    tag = "v" + v
    head, tree = identity.get("head"), identity.get("tree")
    for k in ("head", "tree"):
        if not isinstance(identity.get(k), str)                 or not fr.SHA1_RE.fullmatch(identity[k]):
            _refuse("identity " + k + " is not a real 40-hex SHA")
    run_id = identity.get("run-id")
    if not isinstance(run_id, str) or not fr.DECIMAL_RE.fullmatch(run_id):
        _refuse("identity run-id is not a real external ID")
    rr.check_run_identity(run, build_id=run_id, build_attempt=identity.get("run-attempt"),
                          source_sha=head, collecting=True)
    arts = identity.get("artifacts")
    jobs = identity.get("jobs")
    if not isinstance(arts, list) or len(arts) != 15 \
            or frozenset(j.get("name") for j in jobs) != fr.REHEARSAL_JOB_SET.expected:
        _refuse("identity is not the exact 15-carrier/20-job rehearsal R")
    for a in arts:
        wr = a.get("workflow_run") or {}
        if (str(wr.get("id")), str(wr.get("repository_id")),
                str(wr.get("head_repository_id")), wr.get("head_sha")) != (
                run_id, fr.REPOSITORY_ID, fr.REPOSITORY_ID, head):
            _refuse("carrier REST row is from another run, repo or commit")
    # Real upstream Release object, bound to the reviewed tag and version.
    if upstream.get("tag_name") != tag \
            or upstream.get("prerelease") is not False \
            or upstream.get("draft") is not False:
        _refuse("upstream Release is not the reviewed published tag")
    U = fr.canonical_positive_id(upstream.get("id"), "upstream Release ID U")
    published = str(upstream.get("published_at", ""))
    fr._utc(published)
    if not (published.endswith("Z") and len(published) == 20
            and published[10] == "T" and published[8:10].isdecimal()):
        _refuse("upstream published_at is not a canonical UTC instant")
    # SHARED tag resolution: the EXACT reviewed ga._deref_tag rule (exact
    # ref/type, 40-hex SHA, 4-hop bound, final kind=="commit"), driven by a
    # restricted local-only GET client over the workflow's reviewed upstream
    # GET shapes. A lightweight tag resolves in one hop; an annotated tag is
    # followed through its real git/tags/{sha} objects. A tag OBJECT sha can
    # no longer become T, so generation and completed-run read-back agree.
    if tag_ref.get("ref") != "refs/tags/" + tag \
            or not isinstance(tag_ref.get("object"), dict):
        _refuse("upstream tag ref is not the exact reviewed ref object")
    if not fr.TAG_RE.fullmatch(tag):
        _refuse("tag is not a reviewed version tag")
    objs = tag_objects or {}
    if not isinstance(objs, dict):
        _refuse("annotated tag objects are not a real map")
    for sha, obj in objs.items():
        if not isinstance(sha, str) or not fr.SHA1_RE.fullmatch(sha) \
                or not isinstance(obj, dict):
            _refuse("annotated tag object has no reviewed SHA")
    T = ga._deref_tag(_LocalUpstreamClient(tag, tag_ref, objs), tag,
                      root=ga.UPSTREAM, purpose="upstream-tag-ref")
    _sha(T, "upstream tag commit T")
    # Real fork main commit -> M.
    M = fork_main.get("sha")
    _sha(M, "fork main commit M")
    if not isinstance(fork_main.get("tree"), dict) \
            or not fr.SHA1_RE.fullmatch(str(fork_main["tree"].get("sha", ""))):
        _refuse("fork main commit has no real tree")
    # Real workflow file GET -> workflow-sha (the reviewed pinned content).
    shared_pin = fr.release_shared_pin(workflow, main=True)
    wsha = workflow["sha"]
    # Cross-verify with the EXISTING reviewed pure upstream contract. Its
    # frozen Source is used ONLY as a value holder for the real GET facts;
    # no production tag/ref/event claim is made for R itself.
    s = fr.Source(repository=fr.REPOSITORY, repository_id=fr.REPOSITORY_ID,
                  version=v, source_sha=head, tree_sha=tree, run_id=run_id,
                  run_attempt="1", tag=tag, prerelease=False,
                  upstream_release_id=U, upstream_commit=T,
                  fork_main_commit=M, workflow_sha=wsha, shared_pin=shared_pin,
                  workflow_path=fr.WORKFLOW_PATH, workflow_id=fr.WORKFLOW_ID,
                  published_at=published,
                  enabled_since="19700101T000000Z",
                  verdicts=fr.REHEARSAL_JOB_SET.verdicts)
    verified = fr.verify_upstream_release(
        {**upstream, "tag_commit": T, "repository": fr.UPSTREAM_REPOSITORY},
        s, frozen=None)
    if verified["id"] != U or verified["tag_commit"] != T \
            or verified["published_at"] != published:
        _refuse("upstream Release does not match the reviewed GET facts")
    # The read-only view: NO event/ref/tag claim for R, NO approval_source,
    # NO write authorization, NO inventory/plan/parity receipt.
    return {"scope": SCOPE, "version": v, "head": head, "tree": tree,
            "run-id": run_id, "run-attempt": "1",
            "U": U, "T": T, "M": M, "workflow-sha": wsha,
            "published_at": published, "prerelease": False,
            "workflow-path": fr.WORKFLOW_PATH, "workflow-id": fr.WORKFLOW_ID,
            "shared-pin": shared_pin, "tag": tag,
            # Internal only. The finalizer checks the evidence again. Do not
            # carry REST links, run details or source text into the plan.
            "workflow-contents": {k: workflow[k] for k in
                                  ("path", "sha", "content", "encoding", "type", "size")},
            "referenced-workflows": run["referenced_workflows"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="read-only rehearsal source view")
    for k in ("identity", "run", "upstream", "tag-ref", "fork-main", "workflow", "out"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    ap.add_argument("--tag-objects", dest="tag_objects", default=None)
    a = ap.parse_args(argv)
    try:
        objs = None
        if a.tag_objects:
            objs = json.loads(Path(a.tag_objects).read_text(encoding="utf-8"),
                              object_pairs_hook=_no_dup)
        view = build(_load(Path(a.identity)), _load(Path(a.upstream)),
                     _load(Path(a.tag_ref)), _load(Path(a.fork_main)),
                     _load(Path(a.workflow)), run=_load(Path(a.run)), tag_objects=objs)
        out = Path(a.out)
        if out.exists() or out.is_symlink():
            _refuse("output already exists")
        out.write_text(json.dumps(view, sort_keys=True), encoding="utf-8")
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"scope": SCOPE, "U": view["U"], "T": view["T"][:8],
                      "M": view["M"][:8]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
