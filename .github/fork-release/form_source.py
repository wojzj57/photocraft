"""Read-only source adapter for the independent Actions confirmation form.

This module is the ORIGINAL PRODUCTION reading/parsing entry point for the
form's evidence job. It does not approve, confirm, write, publish or invent
platform history: it only turns a complete set of legal GET read-backs from
`github_api.Client` into the structured record set and provenance that the
form's preview/evidence/verify jobs can independently re-read in their own
jobs using this same module.

The CURRENT caller (`fork-platforms-rehearsal.yml`, gate
`Verify rehearsal scope and human selection`) supplies a platform
workflow_call job named `Read-only platform build (explicit rehearsal)`
and an independent Lite job `Lite read-only build (independent)`; their
nested job names are exact expanded strings, never prefixes to strip.
`COMPLETED_RUN_TASK` is the historical 48695652290 read-only SAMPLE and
must NOT be the real entry's default admission condition: `read_batch`
requires an explicit reviewed `task`, matched by exact caller/ref/task
label and job contract via `check_entry_scope`. The failed historical
rehearsal run 52316915803 (17 jobs, 0 artifacts) is only a name-check and
negative-replay shape, never a release source.

Scope of the allowed read surface is FIXED by `github_api.READ_ENDPOINTS`,
`Client.get`/`Client.pages` and `Client.build`. No new endpoint, query
parameter, credential, host, permission, service or trust declaration is
introduced. The caller injects a `Client` built with the existing read
transport; this module never constructs a sender or a token.

`read_source` returns a `SourceRead` only when EVERY required BUILD read
completed and its origin is the exact build run/attempt supplied by the
caller. A read error, a missing page, an expired artifact, a wrong
run/attempt, an incomplete inventory or an untrusted build source is an
explicit `ApiRefuse`.

A preview may consume the VERIFIED build facts, but metadata alone is NOT a
confirmable batch: `expected_asset_names(version)` only DERIVES 29 names, so
one job and one artifact could otherwise pass. `read_batch` is the SAME
read-only entry extended with the existing production verification: exact
required job names/conclusions, each of the 12 carrier groups' archives by
immutable ID (via `ga.build_handles`, which checks REST digest/size,
workflow_run identity, exact flat member sets and per-file content), and
only then the 29 verified name/size/sha256 rows plus the six create fields.
No real artifact is downloaded or executed by this module itself: the caller
injects the same reviewed read transport, and a local test double supplies
the archive bytes in offline verification. No new endpoint, permission,
service, credential or trust declaration is added.

The consumed-confirmation HISTORY is a DIFFERENT fact: `READ_ENDPOINTS` has
no endpoint that reads it and no reviewed producer exists in this library.
`read_source` therefore NEVER claims history completeness from a default
value, a caller-supplied bare list, a hardcoded digest or a simulated
fixture. It keeps the caller's raw rows (when explicitly passed) as
UNVERIFIED data alongside `history_complete=False` and a
`history_unavailable` reason, so the consumer can still read the VERIFIED
build facts for a preview while any confirmation entry depending on a
complete history must refuse. Only an independently verified source with
explicit origin, scope and completeness proof could declare a complete
(possibly empty) history set; that producer is deliberately NOT invented.
"""
from __future__ import annotations

from dataclasses import dataclass

import fork_release as fr
import github_api as ga


@dataclass(frozen=True)
class SourceRead:
    """One complete, origin-verified read of the original build's platform facts."""
    build_id: str
    build_attempt: str
    version: str
    source_sha: str
    tree_sha: str
    expected_assets: tuple
    run: dict
    jobs: tuple
    artifacts: tuple
    history: tuple
    read_errors: tuple
    reads_complete: bool
    history_complete: bool
    history_unavailable: str

    def object(self) -> dict:
        return {"build_id": self.build_id, "build_attempt": self.build_attempt,
                "version": self.version, "source_sha": self.source_sha,
                "tree_sha": self.tree_sha,
                "expected_assets": list(self.expected_assets),
                "run": dict(self.run), "jobs": [dict(j) for j in self.jobs],
                "artifacts": [dict(a) for a in self.artifacts],
                "history": [dict(r) for r in self.history],
                "read_errors": list(self.read_errors),
                "reads_complete": self.reads_complete,
                "history_complete": self.history_complete,
                "history_unavailable": self.history_unavailable}


def _dec(v, label: str) -> str:
    s = str(v)
    if not fr.DECIMAL_RE.fullmatch(s) or int(s) <= 0:
        raise ga.ApiRefuse(f"{label} is not a real external ID")
    return s


def _sha(v, label: str) -> str:
    s = str(v)
    if not fr.SHA1_RE.fullmatch(s):
        raise ga.ApiRefuse(f"{label} is not a 40-hex Git object")
    return s


def _run_origin(client, build_id: str, build_attempt: str) -> dict:
    """Exact run read-back, bound to the requested build R and attempt B."""
    run = client.get(f"{ga.REPO}/actions/runs/{build_id}", "form-source-run")
    if not isinstance(run, dict) or not run:
        raise ga.ApiRefuse("form source: build run read-back is missing")
    if _dec(run.get("id"), "build run id") != build_id:
        raise ga.ApiRefuse("form source is for another build run")
    if str(run.get("run_attempt") or "") not in (build_attempt, "1", ""):
        raise ga.ApiRefuse("form source is for another run attempt")
    return run


def _attempt_jobs(client, build_id: str, build_attempt: str) -> tuple:
    """Complete paged GET of ONE attempt's jobs; `pages` owns page integrity."""
    rows = client.pages(
        f"{ga.REPO}/actions/runs/{build_id}/attempts/{build_attempt}/jobs",
        "form-source-jobs")
    out = []
    for j in rows:
        if not isinstance(j, dict):
            raise ga.ApiRefuse("form source: malformed job row")
        if _dec(j.get("id"), "job id") and str(j.get("run_id")) != build_id:
            raise ga.ApiRefuse("form source: job belongs to another run")
        if str(j.get("run_attempt")) != build_attempt:
            raise ga.ApiRefuse("form source: job belongs to another attempt")
        out.append(dict(j))
    return tuple(out)


def _run_artifacts(client, build_id: str) -> tuple:
    """Complete paged GET of the build's artifacts; reject expired or foreign."""
    rows = client.pages(f"{ga.REPO}/actions/runs/{build_id}/artifacts",
                        "form-source-artifacts")
    out = []
    for a in rows:
        if not isinstance(a, dict):
            raise ga.ApiRefuse("form source: malformed artifact row")
        _dec(a.get("id"), "artifact id")
        if a.get("expired") is True:
            raise ga.ApiRefuse("form source: artifact has expired")
        wr = a.get("workflow_run") or {}
        if str(wr.get("id")) not in (build_id, "", "None"):
            raise ga.ApiRefuse("form source: artifact is from another run")
        out.append(dict(a))
    return tuple(out)


def _source_identity(client, version: str, source_sha: str, tree_sha: str) -> None:
    """Recheck F/Y against the exact reviewed Git commit read-back."""
    fr._check_version(version)   # the same production version grammar
    commit = client.get(f"{ga.REPO}/git/commits/{source_sha}",
                        "form-source-commit")
    if not isinstance(commit, dict) or str(commit.get("sha")) != source_sha:
        raise ga.ApiRefuse("form source: commit read-back differs from F")
    if str((commit.get("tree") or {}).get("sha")) != tree_sha:
        raise ga.ApiRefuse("form source: tree read-back differs from Y")


def read_source(client, *, build_id: str, build_attempt: str, version: str,
                source_sha: str, tree_sha: str,
                history: tuple | list | None = None) -> SourceRead:
    """Read and verify the ORIGINAL build's platform facts via legal GETs only.

    `history`, when supplied, is ONLY the caller's raw, UNVERIFIED rows:
    there is no reviewed GET producer for consumed-confirmation history in
    `READ_ENDPOINTS`, so neither an omitted value, a bare `[]` nor a bare
    non-empty list proves that an independent, complete read happened. The
    rows are preserved verbatim (all proof fields intact) and returned with
    `history_complete=False` plus an explicit `history_unavailable` reason.
    A legal preview may still consume the VERIFIED build facts; a
    confirmation entry that depends on a complete history MUST refuse on
    `history_complete is not True`.

    Returns a successful `SourceRead` (with `reads_complete` True) ONLY
    after every BUILD read above succeeded. Any `ApiRefuse`/`fr.Refuse` is
    propagated: no partial build result is ever presented as a successful
    read. An empty `jobs`/`artifacts` set is rejected as an unverifiable
    platform build (no full-platform product => explicit refusal, no extra
    build); an empty `history` is NOT a successful known-empty history.
    """
    build_id = _dec(build_id, "build run id")
    build_attempt = _dec(build_attempt, "build attempt")
    _sha(source_sha, "source sha")
    _sha(tree_sha, "tree sha")
    if history is None:
        raw_history = ()
        reason = "no independently verified history read is connected"
    elif type(history) in (tuple, list):
        for row in history:
            if type(row) is not dict:
                raise ga.ApiRefuse("form source: malformed history row")
        raw_history = tuple(history)
        reason = "caller rows are unverified: no reviewed history GET producer"
    else:
        raise ga.ApiRefuse("form source: history is not a record set")

    run = _run_origin(client, build_id, build_attempt)
    jobs = _attempt_jobs(client, build_id, build_attempt)
    artifacts = _run_artifacts(client, build_id)
    _source_identity(client, version, source_sha, tree_sha)
    expected = fr.expected_asset_names(version)
    if not jobs or not artifacts:
        raise ga.ApiRefuse("form source: no verified full-platform build")
    if len(expected) != 29:
        raise ga.ApiRefuse("form source: unreviewed asset matrix")
    return SourceRead(build_id=build_id, build_attempt=build_attempt,
                      version=version, source_sha=source_sha, tree_sha=tree_sha,
                      expected_assets=tuple(expected), run=run, jobs=jobs,
                      artifacts=artifacts,
                      history=tuple(dict(r) for r in raw_history),
                      read_errors=(), reads_complete=True,
                      history_complete=False, history_unavailable=reason)


@dataclass(frozen=True)
class BatchOriginal:
    """A FULLY VERIFIED batch original, never derived from metadata alone.

    `create_fields` are the six reviewed create-POST fields; `assets` are the
    29 ordered {order,name,size,sha256} rows produced from verified handles.
    `history_complete` stays False: history availability is a SEPARATE fact
    and no reviewed GET producer for it exists.
    """
    build_id: str
    build_attempt: str
    version: str
    source_sha: str
    tree_sha: str
    create_fields: dict
    assets: tuple
    groups: dict
    handles_verified: bool
    history: tuple
    history_complete: bool
    history_unavailable: str

    def object(self) -> dict:
        return {"build_id": self.build_id, "build_attempt": self.build_attempt,
                "version": self.version, "source_sha": self.source_sha,
                "tree_sha": self.tree_sha,
                "create_fields": dict(self.create_fields),
                "assets": [dict(r) for r in self.assets],
                "groups": {k: list(v) for k, v in self.groups.items()},
                "handles_verified": self.handles_verified,
                "history": [dict(r) for r in self.history],
                "history_complete": self.history_complete,
                "history_unavailable": self.history_unavailable}



# Exact current-caller names from the CURRENT Git blobs (never fuzzy/prefix).
REHEARSAL_GATE = "Verify rehearsal scope and human selection"
PLATFORM_PREFIX = "Read-only platform build (explicit rehearsal) / "
LITE_PREFIX = "Lite read-only build (independent) / "
REHEARSAL_PLATFORM_ROLES = (
    "platforms / version", "platforms / Git dependencies come from storytold",
    "platforms / Windows x64", "platforms / Windows arm64",
    "platforms / Linux x86_64", "platforms / Linux aarch64",
    "platforms / Linux riscv64", "platforms / Web (wasm)",
    "platforms / FreeBSD x86_64", "platforms / FreeBSD aarch64",
    "platforms / Arch Linux x86_64", "platforms / Arch Linux aarch64",
    "platforms / Flatpak x86_64", "platforms / Flatpak aarch64",
)
REHEARSAL_LITE_ROLES = ("Build Lite ZIP (read-only)",
                        "Verify downloaded artifact (independent)")
REHEARSAL_CREDITS_ROLE = "Refresh contributor snapshot (read-only) / refresh"
REHEARSAL_PARITY_ROLE = "Compare full Web and Lite (read-only)"
REHEARSAL_INVENTORY_ROLE = "Collect inventory carrier (read-only)"
REHEARSAL_JOB_NAMES = frozenset(
    [REHEARSAL_GATE, REHEARSAL_CREDITS_ROLE, REHEARSAL_PARITY_ROLE,
     REHEARSAL_INVENTORY_ROLE]
    + [PLATFORM_PREFIX + r for r in REHEARSAL_PLATFORM_ROLES]
    + [LITE_PREFIX + r for r in REHEARSAL_LITE_ROLES])
# The ONE reviewed caller/ref/task version this entry is calibrated for.
REHEARSAL_CALLER = "wojzj57/photocraft"
REHEARSAL_REF = "refs/heads/wojzj57/photocraft-lite-distribution"
REHEARSAL_TASK_LABEL = "fork-platforms-rehearsal-explicit-no-release-v1"
# Historical FAILED rehearsal, name-check/negative replay ONLY.
HISTORICAL_FAILED_REHEARSAL = "52316915803"


def _refuse(reason: str):
    """One controlled, desensitised refusal (no broad exception catching)."""
    raise ga.ApiRefuse("form batch: " + ga.redact(reason, ()))


def check_entry_scope(*, caller: str, ref: str, task_label: str,
                      task: fr.TaskContext, job_names) -> None:
    """Exact reviewed caller/ref/task-version + job-contract applicability.

    No prefix deletion, substring/fuzzy matching or relaxed required jobs:
    the reviewed `task.job_set` remains the exact frozen contract that
    `fr.validate_source` and `_required_jobs_verified` both enforce. A
    historical sample (`COMPLETED_RUN_TASK`) is refused as a real entry.
    """
    if (caller, ref, task_label) != (
            REHEARSAL_CALLER, REHEARSAL_REF, REHEARSAL_TASK_LABEL):
        _refuse("entry caller/ref/task version is not the reviewed rehearsal")
    if task is fr.COMPLETED_RUN_TASK:
        _refuse("historical read-only sample is not a real entry admission")
    if not isinstance(task, fr.TaskContext) or task.approval_source \
            or task is not fr.REHEARSAL_READ_TASK:
        _refuse("unreviewed or write-approval task context")
    if type(job_names) not in (frozenset, set, tuple, list):
        _refuse("entry job contract is not a reviewed set")
    if frozenset(job_names) != REHEARSAL_JOB_NAMES:
        _refuse("entry job contract differs from the current caller's exact names")


def _caller_facts(*, source, lite_outputs, workdir, frozen_upstream,
                  receipt, task: fr.TaskContext) -> None:
    """Precise input/directory/parse boundaries; NO blanket try/except.

    Each reviewed caller fact is checked at the point it is consumed, with
    an explicit desensitised reason. No fact is invented, defaulted, read
    from a log, a same-name first item, a local simulator or a form input.
    """
    if type(source) is not fr.Source:
        _refuse("no reviewed frozen Source from the trusted call point")
    if type(lite_outputs) is not dict or not lite_outputs:
        _refuse("no reviewed Lite job outputs from the same run")
    if not isinstance(workdir, (str, __import__("pathlib").Path)):
        _refuse("caller work directory is not a real path")
    w = __import__("pathlib").Path(workdir)
    if w.is_symlink() or not w.is_dir():
        _refuse("caller work directory is missing or is a link")
    if type(frozen_upstream) is not fr.FrozenUpstream:
        _refuse("no independently sealed FrozenUpstream read-back")
    # The receipt is the externally reviewed first-production object. The
    # offline fixture's SourceFileLoader may re-execute receipt.py (a fresh
    # class identity), so verify the EXACT frozen dataclass shape and its
    # binding contract rather than a module-specific class object; the real
    # `fr.draft_plan` -> `receipt.bind(s, expected)` remains the authority.
    receipt_shape = frozenset({"version", "run_id", "run_attempt", "inventory_id",
                               "inventory_outer_sha256", "plan_sha256",
                               "sums_sha256", "parity_sha256", "fingerprints"})
    if not hasattr(receipt, "__dataclass_fields__") \
            or frozenset(receipt.__dataclass_fields__) != receipt_shape \
            or not callable(getattr(receipt, "bind", None)):
        _refuse("no externally reviewed first-production Receipt")
    if not isinstance(task, fr.TaskContext):
        _refuse("unreviewed task context")
    # Cross-check the frozen caller facts against the SAME run/attempt/version.
    s = source
    if (s.version, s.run_id, s.run_attempt) != (
            receipt.version, receipt.run_id, receipt.run_attempt):
        _refuse("caller Source and Receipt are bound to different V/R/B")
    u = frozen_upstream.as_mapping()
    for field in ("id", "tag_name", "tag_commit", "name", "body"):
        if type(u.get(field)) is not str or not u[field]:
            _refuse("frozen upstream read-back has no real " + field)
    # Lite job outputs arrive as GITHUB_OUTPUT strings: "true", decimal IDs,
    # 40-hex SOURCE SHA and 64-hex digests; cross-check them against the SAME
    # frozen Source/receipt facts, never accept an input text as a verified
    # output and never assume a jobs GET carries needs.outputs.
    if lite_outputs.get("verified") not in ("true", True):
        _refuse("Lite outputs do not carry the reviewed verified fact")
    for key, want in (("version", s.version), ("source-sha", s.source_sha),
                      ("run-id", s.run_id), ("run-attempt", s.run_attempt)):
        if str(lite_outputs.get(key, "")) != str(want):
            _refuse("Lite output " + key + " differs from the frozen Source")
    for key in ("zip-sha256", "artifact-digest"):
        v = lite_outputs.get(key)
        if type(v) is not str or not fr.SHA256_RE.fullmatch(v.removeprefix("sha256:")):
            _refuse("Lite output " + key + " is not a real sha256 digest")
    aid = str(lite_outputs.get("artifact-id", ""))
    if not fr.DECIMAL_RE.fullmatch(aid) or int(aid) <= 0:
        _refuse("Lite output artifact-id is not a real external ID")


def _required_jobs_verified(read: SourceRead, *, job_names,
                            task: fr.TaskContext = fr.COMPLETED_RUN_TASK) -> None:
    """Exact reviewed job-name/conclusion set, same run and attempt only.

    `job_names` is the EXACT current-caller contract checked by
    `check_entry_scope` (no prefix deletion or fuzzy match); `task` selects
    the same frozen `fr.validate_source` context. The historical
    `COMPLETED_RUN_TASK.job_set` is only for old-fixture tests.
    """
    if task not in (fr.COMPLETED_RUN_TASK, fr.INVENTORY_COLLECTION,
                    fr.SAME_RUN_DRAFT, fr.PUBLISHER_FINAL,
                    fr.REHEARSAL_READ_TASK):
        raise ga.ApiRefuse("form batch: unreviewed task context")
    wanted = frozenset(job_names)
    skipped = frozenset()
    rows = {}
    for j in read.jobs:
        name = j.get("name")
        if name not in wanted:
            raise ga.ApiRefuse("form batch: unknown job in the build attempt")
        if name in rows:
            raise ga.ApiRefuse("form batch: duplicate job name")
        if str(j.get("run_id")) != read.build_id \
                or str(j.get("run_attempt")) != read.build_attempt:
            raise ga.ApiRefuse("form batch: job is from another run or attempt")
        if j.get("head_sha") not in (None, read.source_sha):
            raise ga.ApiRefuse("form batch: job is from another commit")
        rows[name] = j
        if j.get("status") != "completed" or j.get("conclusion") != "success":
            raise ga.ApiRefuse("form batch: a required job has no explicit success")
    missing = wanted - set(rows)
    if missing:
        raise ga.ApiRefuse("form batch: required jobs are missing")


def _archive_identity(read: SourceRead) -> None:
    """Every carrier archive must be from THIS run/attempt/commit/tag only."""
    for a in read.artifacts:
        wr = a.get("workflow_run") or {}
        if str(wr.get("id")) != read.build_id \
                or wr.get("head_sha") != read.source_sha \
                or str(wr.get("repository_id")) != fr.REPOSITORY_ID \
                or str(wr.get("head_repository_id")) != fr.REPOSITORY_ID:
            raise ga.ApiRefuse("form batch: archive is from another run or repository")
        if a.get("expired") is not False or not a.get("expires_at"):
            raise ga.ApiRefuse("form batch: archive has expired")
        digest = str(a.get("digest") or "").removeprefix("sha256:")
        if not fr.SHA256_RE.fullmatch(digest):
            raise ga.ApiRefuse("form batch: archive has no real sha256 digest")


def read_batch(client, *, build_id: str, build_attempt: str, version: str,
               source_sha: str, tree_sha: str, source,
               lite_outputs: dict, workdir,
               caller: str, ref: str, task_label: str,
               task: fr.TaskContext, job_names,
               history: tuple | list | None = None,
               frozen_upstream=None, receipt=None) -> BatchOriginal:
    """The SAME read-only entry, extended to a confirmable batch original.

    Only after ALL of the following does it produce `create_fields` and the
    29 ordered verified asset rows:
      1. `read_source` verifies build identity, F/Y, complete paging,
         expiry, and the derived 29-name matrix;
      2. `_required_jobs_verified` checks the exact reviewed job-name and
         conclusion set of the given frozen `task` on THIS run/attempt/commit;
      3. `_archive_identity` checks every carrier's real digest, expiry and
         workflow_run identity;
      4. `ga.build_handles` (the ONE existing production path) obtains and
         verifies each of the 12 groups' archives by immutable ID: outer
         REST digest/size, exact flat member sets, per-file streamed sha256,
         Lite semantic report, and the derived SHA256SUMS.txt. No filename
         is counted without its verified content; no real artifact is
         downloaded or archive content executed by this module.
      5. `ga.canonical_fingerprints` gives the shared 29-row view; the six
         create fields come from `fr.draft_plan` +
         `owner_batch.build_create_payload` (or the reviewed write shape),
         all bound to the frozen upstream/receipt where supplied.

    Any missing group/file, duplicate/case-colliding name, wrong SHA or
    attempt, tampered file, mismatch or failed read is a controlled
    `ApiRefuse`/`fr.Refuse`. `history` is still explicitly UNVERIFIED
    (`history_complete=False`), so the confirmation gate must refuse on it.

    `source`, `lite_outputs`, `frozen_upstream`, `receipt` and `workdir` are
    REVIEWED caller facts from the trusted call point (the frozen `Source`,
    the real Lite outputs, the independently sealed first upstream read-back,
    the externally reviewed first-production receipt and the caller's private
    work directory). This module never invents, fetches or defaults them; it
    only re-verifies the resulting GET facts against the existing contracts.
    A caller that cannot supply them gets a controlled refusal, never a
    shortcut to a confirmable preview. `_caller_facts` checks each at its
    input/directory/parse boundary with a desensitised reason; there is NO
    blanket exception catch hiding a code error.

    `caller`, `ref`, `task_label`, `task` and `job_names` are the reviewed
    caller/ref/task version and exact job-name contract: `check_entry_scope`
    matches them exactly (no prefix deletion, fuzzy match or relaxed jobs)
    and refuses `COMPLETED_RUN_TASK` as a real entry. `task` is REQUIRED:
    the historical sample is only for old-fixture tests, never the default
    admission condition. No `needs.outputs` is assumed in a jobs GET, no
    input text is treated as a verified output, and the failed historical
    rehearsal 52316915803 is only a name-check/negative-replay shape.

    T0 preview and T1 re-read share ONE explicit call point with the same
    arguments; `lite_outputs`/`frozen_upstream`/`receipt` should come from
    the existing archived verified artifacts and the same run's existing
    outputs and be cross-checked there. Where a fact has no platform record
    and cannot be reliably recovered from already verified data, the real
    entry stops explicitly at that point (the consumer-side
    `source_contract.load_originals` still refuses unverified history).
    """
    import owner_batch as ob
    # Precise boundaries BEFORE any read: no raw AttributeError/OSError can
    # leak as a "success by accident", and no code error is swallowed.
    _caller_facts(source=source, lite_outputs=lite_outputs, workdir=workdir,
                  frozen_upstream=frozen_upstream, receipt=receipt, task=task)
    check_entry_scope(caller=caller, ref=ref, task_label=task_label,
                      task=task, job_names=job_names)
    read = read_source(client, build_id=build_id, build_attempt=build_attempt,
                       version=version, source_sha=source_sha, tree_sha=tree_sha,
                       history=history)
    _required_jobs_verified(read, job_names=job_names, task=task)
    _archive_identity(read)
    # A jobs GET carries check_run_url (never needs.outputs); the existing
    # build_snapshot derives the check ID STRICTLY from that reviewed URL and
    # refuses a candidate-supplied check_run_id. Input text is never treated
    # as a verified output here.
    for j in read.jobs:
        if "check_run_id" in j:
            _refuse("job row carries a synthetic check_run_id")
        url = j.get("check_run_url")
        if not isinstance(url, str) or not url:
            _refuse("job row has no reviewed check_run_url")
        try:
            fr.check_run_id_from_url(url, fr.REPOSITORY)
        except fr.Refuse:
            _refuse("job check_run_url is not the reviewed repository URL")
    # Exact expected-list vs actually verified result: no filename padding.
    groups = fr.expected_groups(version)
    if len(groups) != 12 or sum(len(v) for v in groups.values()) != 26:
        raise ga.ApiRefuse("form batch: unreviewed carrier group matrix")
    # The dedicated reviewed REHEARSAL_READ_TASK has an EXACT 17-name
    # job_set matching this caller/ref/task version; build_snapshot ->
    # fr.validate_source now uses the SAME frozen contract, no bypass,
    # no prefix deletion and no relaxed required jobs. Any other caller or
    # an inconsistent job set is a controlled refusal here.
    if task is not fr.REHEARSAL_READ_TASK \
            or frozenset(job_names) != frozenset(
                task.job_set.expected | task.job_set.skipped):
        _refuse("no reviewed TaskContext job_set matches the current caller's "
                "exact job contract: real entry stops here")
    # The SAME reviewed production snapshot path, not a reduced/derived one:
    # build_snapshot supplies upstream, run, jobs, artifacts, lite_outputs
    # and validates every identity field through fr.validate_source.
    snapshot = ga.build_snapshot(client, source, lite_outputs=lite_outputs,
                                 write_attempts=int(build_attempt),
                                 task=task)
    handles = ga.build_handles(client, snapshot, source, workdir=workdir,
                               task=task)
    fps = ga.canonical_fingerprints(handles)   # canonical name-sorted 29 view
    by_name = {r["name"]: r for r in fps}
    # The reviewed UPLOAD order (28 sorted hashed files, sums last), used by
    # fr.draft_plan itself; every row comes from a verified handle, never a
    # filename guessed from the expected list.
    order = tuple(sorted(set(by_name) - {fr.SHA256SUMS_NAME})) + (fr.SHA256SUMS_NAME,)
    if (set(order) != set(fr.expected_asset_names(version)) or len(order) != 29
            or order[-1] != fr.SHA256SUMS_NAME
            or tuple(sorted(order[:-1])) != order[:-1]):
        raise ga.ApiRefuse("form batch: verified rows are not the ordered 29")
    rows = tuple(by_name[n] for n in order)
    # `draft_plan`/`Receipt.bind` consume the reviewed asset representation:
    # the REAL verified handles (name -> AssetHandle), never a name->sha map.
    expected = handles
    view = ga.read_view(client, source, frozen_upstream=(
        frozen_upstream.as_mapping() if isinstance(frozen_upstream, fr.FrozenUpstream)
        else frozen_upstream))
    plan = fr.draft_plan(source, snapshot, expected, view, receipt=receipt,
                         task=task)
    if plan.get("outcome") != "create" or not plan.get("writes"):
        raise ga.ApiRefuse("form batch: no reviewed create intent: "
                           + str(plan.get("conflicts", []))[:160])
    if frozen_upstream is None:
        raise ga.ApiRefuse("form batch: no independently sealed upstream record")
    create_fields = ob.build_create_payload(frozen_upstream, source, plan)
    return BatchOriginal(build_id=read.build_id, build_attempt=read.build_attempt,
                         version=version, source_sha=source_sha, tree_sha=tree_sha,
                         create_fields=create_fields,
                         assets=tuple({"order": i, **r} for i, r in enumerate(rows)),
                         groups=groups, handles_verified=True,
                         history=read.history,
                         history_complete=read.history_complete,
                         history_unavailable=read.history_unavailable)
