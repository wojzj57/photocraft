# Fork release control logic and HTTP adapter (offline, default OFF)

The Fork's read-only rehearsal uses the inventory and source checks here.
The Lite ZIP is data only. The core packager remains independently copyable.
Production writing stays disabled. The checks do not grant approval or enable
a release workflow.

## Read-only tag dispatch

The existing manual tag dispatch adds two report jobs after the platform
builds and independent Lite verification. Both have only contents and
Actions read permissions. The confirmation form grants those same reads
to its preview and confirmation jobs. Its final job retains contents
read alone. The read identity is scoped to direct Fork Actions GETs.

* **Comparison.** The pinned shared credits job, two local workflow calls,
  exact tag, run, caller, source trailers and upstream release must agree.
  At parity, 18 prerequisites must have succeeded and parity alone must
  be running. The production parity entry checks the two immutable inputs,
  pinned consumer, ABI probe, seven cases and 20 assertions. The original
  LF report is passed independently as Base64 in a job output and stored
  in the 15th Actions artifact.
* **Collection.** All 19 prerequisite jobs must have succeeded. Inventory
  alone is running. The 14 local platform jobs expand under the caller ID,
  for example `platforms / platforms / version`. All 20 actual roles are
  required, with no skipped roles, Mac runner or draft. Attempt one only.
  Verify the contributor snapshot and stream the other 14 inputs. Derive
  six product digests, compare the report bytes, generate global sums from
  28 verified assets and seal the 29 ordered fingerprints. The two files
  in artifact 16 are `plan.json` and `SHA256SUMS.txt`. Before leaving this
  job, verify the actual upload ID and digest against REST and compare
  both members and all 29 local files with the sealed first pass.
* **Completed read.** The form separately requires success of all 20 roles
  and the run. Cross-job outputs are no longer available. Check the original
  parity bytes against the separate inventory digest, regenerate both
  files from the products, compare every byte, and bind the receipt.
  History remains unverified. The read-only tag contexts cannot supply a
  draft plan, an approval or a retry record.

The previous caller layout stays pinned separately for old fixtures.
The main anchor is checked against the reviewed shared layout or the new
integrated layout. Only the new layout at the exact tag commit enters
these read-only jobs. The cloud job-name expansion, artifact transport and
effective permissions still need validation on a real run.

## Shared workflow provenance

The plan's existing `source.shared-pin` is the reviewed commit of
`storytold/craft-common-actions` for the shared reusable workflows.
The same commit must cover every applicable shared role. Review the
whole LF definition and its role mapping together when either changes.

| Evidence | Credits | Platforms | Lite |
|---|---|---|---|
| Main declaration at M, read during rehearsal | shared refresh-contributors.yml | shared release.yml | local |
| Branch rehearsal at F | shared refresh-contributors.yml | local fork-platforms.yml at F | local lite.yml at F |
| Reviewed tag declaration and dispatch at F | shared refresh-contributors.yml | local fork-platforms.yml at F | local lite.yml at F |

The main file describes the release definition at the request anchor. It
does not establish that the rehearsal ran the shared platform workflow.
Step-level actions are separate from these three reusable workflows.

The inventory job reads its own run with the existing Actions read access.
Only the same run and first attempt in progress with a null conclusion can
supply collection evidence. A completed read obtains the successful run
again. Both require the exact three `referenced_workflows` entries, including
the repository, file, full revision, resolved SHA and each local ref.
Absent or incomplete observations stop collection or readback. A rerun
cannot substitute for the original rehearsal. The internal source view
carries the validated call list and workflow file fields for a second
check before generating the plan. Neither is copied into the plan.

Tag validation reads the tag commit's own release definition and checks
the current attempt's references separately. Approval also requires the
actual calls for its independently supplied policy and attempt. Neither
check grants write access. Older plans with a stale pin remain immutable
byte evidence with a provenance exception and fail new source admission.
A change to either approved file digest, callee layout or response shape
requires review. Never fill a missing call from a declaration.

## What is in this directory

| File | Role |
| --- | --- |
| `fork_release.py` | Pure production decision logic: validate, inventory, draft plan, apply/recheck. No HTTP, no subprocess, no dependency install and no execution of artifact content. |
| `receipt.py` | Externally reviewed first-production `Receipt`: V/R/B, inventory ID/outer SHA, plan SHA, sums SHA, parity SHA and 29 canonical asset fingerprints. |
| `github_api.py` | Strictly bounded real REST adapter: read endpoints, read view, streaming handles, an explicitly authorized write entry, and the credential/log policy. Its `urllib_sender` is for a future pinned writer only; **no CLI here constructs it**. |
| `offline_simulator.py` | Independent offline transport whose response SHAPES were read-only checked against `gh api` on run 48695652290 and WIRING-26. It has its own write gate, never opens a socket, and never imports `urllib_sender`. |
| `rehearse_api.py` | Runnable rehearsal that uses the same production logic and patches `urllib_sender` out for the entire run. Its `FileAttemptStore` is an isolated offline test double, NOT cross-attempt production storage. Three OFFLINE-ONLY hooks (`fixture`, `approval_gate`, `observer`) let the separately reviewed owner-batch gate drive the SAME real chain; no CLI flag sets them. |
| `parity_evidence.py` | Std-lib-only inventory-side parity parser: six reviewed top-level digest fields, strict case equality and a bounded single-gzip `app/parts.txt` reader for the real Web module. |
| `test_fork_release.py` | Behaviour tests of the pure logic. |
| `test_github_api.py` | Adapter, receipt, streaming, three-checkpoint, publisher-final, parts.txt, persistence, write-boundary and rehearsal tests. |
| `approval.py` | Pure, offline per-round approval judgement: one `necessary-condition-only` verdict from six trust slots, no socket, CLI, sender, credential or file access. |
| `test_approval.py` | Offline std-lib-only tests of the approval judgement with synthetic data and a socket test double during execution. |
| `owner_batch.py` | `pc26-owner-batch-v2` approval gate for the #26 owner-approval / first-batch flow. It delegates to the ONE real offline execution chain and adds an independent fixed owner identity, one human approval per attempt, an independent first-verdict anchor, an external cross-instance atomic lease and fail-closed rechecks. Historical v1 in-memory fixtures are retained only as read-only regression objects. |
| `test_owner_batch.py` | Offline integration tests of the real chain with synthetic data; consumes (never weakens) `approval.py` and the real `expected_asset_names` matrix. |

## Approval module: offline necessary condition only

`approval.py` verifies ONE necessary condition for a later, separately reviewed
state machine. It checks the fixed early challenge, pending snapshot, publisher
facts, commitments, independently supplied GET returns, the appended review
appendix and the stage observation; the writer stage additionally depends on
the immutable FIRST successful review verdict and a success-output anchor
independently sealed by the trusted caller from that fixed review job's real
output. Stable verdict fields are recomputed from this round and compared
through a canonical projection; seal order and explicit job timing relations
are verified by event relations, with same-second boundaries allowed. The
returned verdict is one digest-bound condition: no verdict authorises a write,
grants a lease, or claims a release may be published. The atomic one-time
lease, writer DAG dependency, pre-POST recheck, real write token, read-back and
exclusive consumption all remain `requires` or external proofs.

Replay and consumption boundary: the pure judgement is replayable — verifying
the same inputs again returns the same digest and never consumes the verdict or
proves external execution. It does not decide the reviewer, self-review policy
or batch/attempt strategy, and it does not choose a handoff/environment
strategy. The approval and mutation adapters remain offline.

Local offline test command (Python 3.11+, isolated mode): the cases are pure
offline tests with synthetic data; `test_approval.py` imports `approval` first
and replaces `socket.socket` with a test double in `setUp` for the duration of
each case. Do not read `-I` as a pre-import network block, and no global patch
is installed here.

```sh
python -I -S -B -m unittest discover -s .github/fork-release -p "test_approval.py" -v
```

## Owner approval and first-batch flow: offline integration (v2/v3)

The #26 decision is that GitHub Actions creates the draft and uploads the
attachments, the fixed original owner approves by hand, and the owner may both
initiate and approve. The decision itself authorises no real write; this
directory develops and verifies the flow **only offline**.

`owner_batch.py` is the approval gate of the ONE real offline execution path.
`run_attempt` delegates to `rehearse_api.rehearsal(fixture=..., approval_gate=...,
observer=..., store=..., with_offline_authorization=True)`, which calls
`fr.draft_plan` / `fr.apply_draft_plan(dry_run=False)` ->
`ga.WriteTransport` / `ga.WriteAuthorization.check_authorization` ->
`ga.Client.build/_send/json_call` -> `offline_simulator.Fixture.sender`.  Every
modifying request asserted by `test_owner_batch.py` is a real `CallLog` row
from that chain; the historical v1 `SimulatedLedger` and in-memory
`AttemptLedger` are retained ONLY as read-only regression fixtures and are
never an execution path. `rehearse_api.py` gained three offline-only hooks;
its CLI entry and the `urllib_sender` guard are unchanged. The gate's result
is CONSUMED: `rehearsal` returns early with `approval-gate-refused` unless it
is an explicit `{"allowed": True, ...}` dict.

The independent caller holds, before any write, an immutable
`CallerEvidence`: the `fr.FrozenUpstream` first-source record, the
`rc.Receipt`/29 fingerprints and plan SHA, the real `fr.draft_plan` intent,
the FIRST successful `approval.ApprovalVerdict` plus its
`IndependentAnchor`, the pc26-v5 short note, and the caller-sealed complete
ordered 29-row payload (name/size/sha256, global sums last) computed by
`seal_ordered_batch` from the real `fr.build_inventory` bytes.
`verify_owner_decision` calls the reviewed `ap.verify_approval` with the
caller's real trust slots; `recheck` compares the REAL `expected` bytes and
every real upload intent against those sealed rows, plus the receipt, plan,
frozen upstream, anchor, writer verdict and note, before the first POST. The
approval preview, its note, the `BatchApproval` digest and the exclusive lease
all bind the same batch digest; no post-approval resealing and no synthetic
constant byte map. The writer CANNOT rebuild a trusted anchor or batch from
inputs still awaiting verification. The owner policy is version-isolated as
`pc26-owner-batch-v2` (`pc26-v5`'s `scope`, `SCHEMA` and four `REQUIRES` are
untouched); the old `pc26-owner-batch-v1` objects remain historical fixtures.

`ApprovalPreview.display()` is what the human sees and binds before approving:
repository, version, source (F/Y), run/attempt, inventory, the exact create
request and its digest, the complete ordered 29 names from
`fr.expected_asset_names` with each size/sha256, and the H(policy)/H(create)/
H(source)/H(manifest)/H(batch)/H(preview) summaries. Lite ZIP and its sidecar
are included; `SHA256SUMS.txt` is last. No draft number is known or invented
before the create. `record_human_approval` separates the observed *initiator*
from the *actual approver*: only the frozen official owner identity is accepted
— there is no general self-review switch that would let another account in,
even though the owner may initiate and approve the same attempt. The preview
`create_request` is not a policy display copy: it is the caller-sealed FULL
create POST payload (title, body, tag, target commit, `draft`, `prerelease`)
built before approval with the product's own `ga._body` and unique
`fr.marker(s)` flag from the real `fr.draft_plan`. `recheck` canonically
compares it with the real create intent and the independent approval original,
and refuses before the first POST on any conflict. `OwnerPolicy.create_body`
remains only a static policy field; `WriteTransport._create` still builds and
reads back the payload itself.

`seal_independent_anchor` accepts ONLY a real `approval.ApprovalVerdict` from
the first successful review judgement. `check_rerun_order` requires a new
attempt's approval to be strictly later than every earlier approval AND every
earlier attempt's EXTERNAL lease to be settled (except an unresolved create
intent, which is blocked at the gate instead). `fr.apply_draft_plan` itself
re-reads the state and re-runs `draft_plan` before EVERY POST; a read error
stops all writes.

One-time consumption uses an `ExternalAttemptStore` implementing the reviewed
`ga.AttemptStore` contract with exclusive file creation (`O_CREAT | O_EXCL`)
in a dedicated temporary directory. It is SHARED by independent executor
instances and also gates `ga.WriteTransport._create` through the same record;
a new object with an empty in-memory dict cannot reset it. The immutable
production batch `B` (`ga._attempt_record`, fixed at 1) is distinct from the
current authorization attempt `J`: `bind_authorization_attempt` binds J, and
`confirm` checks the claim's R/attempt against J, never against B. `confirm`
also records the shared create intent before the POST; after a lost create
response NO new approval (even in a reopened executor with an empty release
list) may resend create — only a proven, confirmed draft may continue with
uploads. A read error that stopped the chain before the gate, with zero
modifying requests, settles the attempt so a later newly-approved J may run.
The in-repo `test_owner_batch.py` is the reproducible suite: it covers two
instances, reopening the same ledger, simultaneous competition (one winner),
legitimate settled J2, and a lost 201 where a new approval must NOT resend
create (`test_unknown_create_result_never_recreates`,
`test_unresolved_create_intent_blocks_a_new_approval`). An already confirmed
draft may only receive missing uploads, but the "server created the draft then
lost the 201" case is a SAFE STOP in the real chain (the draft identity cannot
be proven to the gate), NOT an automatic recovery; the only "fill the
confirmed draft" reconstruction of that shape is an out-of-repo synthetic
probe, which readers are not required to have. The in-memory
`SimulatedLedger`/`AttemptLedger` are historical v1 test fixtures only; the
real ledger here is the local `ExternalAttemptStore` temporary directory, and
the payloads come from the simulated REST fixture
`offline_simulator.Fixture`. Local exclusive creation is proven; **cloud
durable/cross-host exclusion is not**.

`run_attempt` never writes without that attempt's own approval. The first
attempt sends ONE create request; `ga.WriteTransport._create` reads back by
the **actual** 201 ID and verifies author/tag/repository/F/marker, then the
SAME approval uploads the whole ordered 29-asset batch — no pre-made ID and no
second approval. `publish` stays 0. Replaying the same attempt adds zero
modifications; a second NEW approval also legitimately completes with zero
new writes when the same confirmed draft is already complete (the result
reason text still names the approved 1+29 intent). After a partial failure a NEW attempt needs a NEW approval and
fills only the missing items of the SAME confirmed draft; it never recreates,
overwrites or publishes. Old approvals, a missing/replaced/self-computed
anchor, a changed manifest/target/source or wrong batch, a wrong short note,
the wrong person and no approval all stop with zero modifying requests.

**Not verified / not claimed:** real GitHub/Actions manual approvals and
protected-environment comment round-trips, hidden settings, the writer DAG
and real success-output anchor, `WriteAuthorization`/`WriteTransport` against
a real sender, a real 201/read-back, artifact durability, cloud field
availability, token scope, cross-host durable exclusion, cross-request
transactionality, and publication. No workflow, CI, YAML, permission,
environment, ruleset, tag, draft, upload, signature, PR, merge, push or
release was created or changed; nothing is wired into a workflow or enabled
for production. Local synthetic bytes, a simulated REST fixture, replayable
pure functions and a temporary-directory ledger are offline evidence only.

```sh
python -I -S -B -m unittest discover -s .github/fork-release -p "test_owner_batch.py" -v
python -I -S -B -m unittest discover -s .github/fork-release -p 'test_*.py' -v
python -I -S -B .github/fork-release/rehearse_api.py
python -I -S -B .github/fork-release/rehearse_api.py --offline-write-rehearsal
python -I -S -B -m py_compile .github/fork-release/*.py
```

## Read and write endpoint shapes

`READ_ENDPOINTS` has 18 GET entries and `WRITE_ENDPOINTS` exactly two POST
entries: `POST /repos/{repo}/releases` (create draft) and
`POST /repos/{repo}/releases/{release}/assets` (upload one missing asset).
A single asset is read with `GET /repos/{repo}/releases/assets/{asset}`;
`/releases/{D}/assets/{A}` is not a real endpoint. There is no publish,
patch, delete, tag, dispatch, merge, clobber or rename entry. API hosts are
limited to `api.github.com` and `uploads.github.com`; a bounded GET-only
redirect may reach `objects.githubusercontent.com` or an Azure Blob host
matching `^productionresultssa[0-9]+\.blob\.core\.windows\.net$` (the real
artifact 302). Signed hosts are read-only and unauthenticated; a query/signature
is never logged, and after a signed hop `Authorization` is never restored,
even on the same host. POST/create/upload never follow a redirect.
`CallLog` stores only redacted URLs (`<query-redacted>`), non-secret headers
(`Authorization` becomes `<bearer-present>`) and `<signed-download-host>` as
a host CLASS, so an observer can prove a credential was sent without holding
its value. Network disconnects, other transport failures and malformed JSON
bodies are explicit `ApiRefuse` with tokens redacted, never absence.

The write entry is **default OFF**. `WriteTransport` requires an externally
supplied `WriteAuthorization`, a separate write-scoped `Client`, the frozen
receipt, the exact 29-name matrix and a `persistent=True` `AttemptStore`
before a create POST. `WriteAuthorization` has no `enabled`, `test` or
`dry_run` field; there is no special test switch that can bypass authorization
in a real environment. Every write rechecks authorization, creates/uploads
only reviewed intentions, reads back the created draft and each uploaded
asset, persists the real draft ID into the trusted handoff record, and does
one final full read-back after the loop. A failed or unknown write result
stops all writes. The old publisher remains the sole publisher; `publish` is
always 0.

## Confirmed fixed matrix, streaming and bounded memory

`expected_groups(V)` expands the reviewed finite `{A}` = `x86_64`,`aarch64`
and `{W}` = `x64`,`arm64` sets into exactly **12 non-Mac groups / 26 platform files**:
`release-windows-{W}` (3 each), `release-linux-{A}` (5 each),
`release-flatpak-{A}`, `release-arch-{A}`, `release-freebsd-{A}` (1 each),
`release-linux-riscv64` (3) and `release-web` (1). No `release-macos` group
or macOS asset belongs to the reviewed inventory. With the Lite ZIP and its
`.zip.sha256` sidecar that is **28 hashed files**; the globally computed
`SHA256SUMS.txt` is the **29th asset**. `expected_asset_names`
is the exact reviewed name set. Each group must have exactly its listed flat
members — no directories, links, encryption, duplicate or case-colliding
names, absolute/traversal paths, zero-byte entries, bad CRC or local/central
mismatch. A wrong total count never substitutes for the per-name check.
`contributor-snapshot`, verification/provenance JSON, parity JSON, inventory
carriers and any extra `release-*` are never published.

The inner product ZIP has a **different** reader (`root=photocraft-lite-<V>/`,
`subdirs=("licenses",)`): 17 ordinary files (the 13 legacy files plus four
plain CLI members), `manifest.json` with an exact `cli` contract and
product/schema/interface/version/target/source.commit/source.tree/limits and
an inner `SHA256SUMS` over the other 16 root-relative names. The outer Actions
artifact ZIP reader stays flat. Both stream members in bounded chunks; the
HTTP adapter writes archives to a temporary directory and produces 29
`AssetHandle` objects (`path`, `bytes`, `sha256`) rather than holding multi-GB
data in memory. `MAX_UPLOAD_READ` caps a single `AssetHandle.read()` to
512 MiB, and the upload step reads exactly one bounded asset.
`canonical_fingerprints` and `sums_from_fingerprints` produce the 29th asset
from **already verified** digests: no aggregate asset read, no second
download of a carrier and no duplicate fingerprint implementation.
`sums_bytes` is a fixture-only helper. Every archive's REST metadata (ID,
name, outer `sha256:` digest, size, expiry, `workflow_run` R/F/tag/repo IDs)
must equal the downloaded bytes. The global `SHA256SUMS.txt` is generated in
strict ASCII name order and never covers itself. The carrier's real
`plan.json` bytes and `SHA256SUMS.txt` are bound to `s.plan_sha256` and the
frozen 31st asset by `verify_inventory_receipt`.

The real `verification.json` has its `summary`/`checks`/`errors` under the
inner `verification` object, while the top level carries `schema`, `version`,
`head`, `tree`, `source.kind`/`commit`/`tree`, `packager.version`/`sha256`,
`zip.sha256`/`bytes`, `abi.interfaceVersion`/`engineVersion`/`hasLiteMarker`
and `finalWasm.sha256`/`bytes`. All checks must pass with zero errors; the
final Wasm fingerprint must equal the real inner ZIP member;
`ci-provenance.json`'s `source-tree` must equal Y. The parity report pins the
fixed consumer commit `28abc4eda40322866b55efbfd4f17d4e26c61f5e` instead of
accepting any 40-hex string.

## Parity report: another team's real result

This directory does **not** build Lite, the full Web, or the consumer test and
fabricates no formal evidence. `parity.json` arrives in the non-`release-*`
`fork-parity-<R>-1` carrier and is bound to the candidate: `passed` must be
boolean `true`; `version`, `head`, `tree`, `run-id` and `run-attempt` must
equal V/F/Y/R/B; `web-artifact-id` must be the real `release-web` ID and
`lite-artifact-id` the real Lite ID; `consumer-commit` must be the pinned
consumer commit and all twenty reviewed assertions (the producing side's
`PARITY_ASSERTIONS` plus `EXTRA_ASSERTIONS`) must be boolean `true`; missing,
false, `unavailable`/`skipped`, rehearsal-scope or `releaseEligible` markers
and fields contradicting the pass claim are refused. All seven named
cases (`blue`, `red`, `OLD`, `NEW`, `shadow`, `bevel`, `adjustments`) must
carry boolean `true` for `png_equal`/`rgba_equal`, compliant bare lowercase
hex `psd-sha256`/`lite-png-sha256`/`web-png-sha256`/`rgba-sha256`, strict
non-negative integers `different-pixels: 0`/`max-channel-delta: 0`, and
`lite-png-sha256 == web-png-sha256` on EVERY case. A true-sounding
`png_equal` with different PNG digests is refused. Six top-level fields —
`web-artifact-sha256`, `lite-artifact-sha256` (Action outer archives),
`web-zip-sha256`, `lite-zip-sha256` (product ZIPs), `web-wasm-sha256`,
`lite-wasm-sha256` (actual modules) — must be exact lowercase hex SHA256
and equal the inventory's independently recomputed values. `parity_evidence.py`
recovers the Web module from `photocraft-web-<V>/app/parts.txt` as ONE
continuous gzip stream over ordered, safe, contiguous `.part-aa`… slices,
bounded to 256 MiB, checks Wasm magic/version and refuses boot, path escapes,
gaps, extra streams or out-of-order parts. ONLY the Web PRODUCT ZIP admits the
fixed packager's zero-length Info-ZIP directory entries, `.htaccess`,
`_headers`, docs, root boot, glue and snippets as ordinary non-executable
files; links, aliases, encryption, duplicates, traversal, zero-length file
placeholders and surprising sizes are still refused. Lite/Actions outer layers
keep their flat strict member rules. The Lite module is read from the product
ZIP; no downloaded content is executed. Both the in-memory inventory and the
real streaming handle path recompute the same six digests. No duplicate JSON keys; the independent raw
`parity.json` SHA256 must equal the trusted `parity_sha256`. Any
`unavailable`/`skipped`, missing case, only-pixel equality, static expected
PNG, copied old Web or self-reported pass refuses the inventory. The
producing team owns the real PNG-byte/RGBA, consumer-ABI, font and text
assertions; this tool refuses a report that is not bound and complete. No
parity file becomes a release asset.

## Three fixed call points and exact job names

`build_snapshot(client, s, *, lite_outputs, write_attempts=1, provenance=None,
task=..., trusted_record=...)` is the one GET-only identity assembly point.
`J` (`write_attempts`) is the **real `github.run_attempt`**, not a write
count; attempts `1..J` of the jobs endpoint are enumerated. `B=1` is fixed for
production. `HISTORICAL_JOB_SET` is the 20-name, read-only sample of completed
run 48695652290; `NEW_TASK_JOB_SET` is the strict 21-name contract for a
future, separately reviewed write workflow. The read-only tag dispatch above uses its own job set.
The historical `lite` name is replaced by the exact expanded
`lite / Build Lite ZIP (read-only)` and
`lite / Verify downloaded artifact (independent)`; no broad `lite` prefix,
unlisted expanded `platforms / ...` name or extra job is accepted. The
skipped names (including `platforms / Server Linux ${{ matrix.arch }}`) are
exact. REST `check_run_url` numeric tails are retained so `job.check_run_id`
can be compared to a unique check-run role offline.

There are exactly three allowed `TaskContext` call points:
`INVENTORY_COLLECTION`, `SAME_RUN_DRAFT` and `PUBLISHER_FINAL` (completed-run
post-hoc inspection). A same-run trusted write task requires an
`in_progress` run with null conclusion, `run_attempt == J`, the reviewed
`approval-source`/`phase`/dispatch-actor/actor-ID/workflow-path/workflow-ID/
repository/repository-ID/B/J and draft-author model in the external trusted
record, exact `status`/`check_run_id` job rows, exactly ONE in-progress job
(the fixed current checkpoint), successful listed prerequisites, and a
draft-only retry history. Unknown/skipped/queued states, extra tasks,
unfinished predecessors, another attempt, a mixed rerun or a completed-run
context cannot be relaxed into an arbitrary `in_progress` write. Final names
must be independently reconciled with the final YAML before any dispatch.
The three identities are distinct: original human operator
`wojzj57` (`run.actor`/`triggering_actor`, ID 44139210, `User`), the
installation token used by the workflow (which cannot call `/user`), and the
draft author `github-actions[bot]` (ID 41898282, `Bot`) checked against the
Release read-back. There is no `/user` endpoint or operator self-report.

The real run API does not have `repository_id`, `head_repository_id`,
`tree_sha`, `workflow_sha`, `trailers`, `ref_type`, `upstream_release_id` or
`prerelease`; `TRUSTED_RUN_FIELDS` labels those derived facts and each is
read from a real endpoint or the external handoff record: repo IDs/head
SHA/branch from `run.repository.id`, `run.head_repository.id` and the
already verified Lite artifact `workflow_run`, tree from
`git/commits/{F}`, workflow SHA from the `contents` blob SHA, trailers from
the commit message, `prerelease` from the upstream Release, `ref_type` and
`upstream_release_id` from the externally reviewed record. The inventory
collection phase has **no inventory self-dependency**: its 15 artifacts are
the 12 non-Mac groups, Lite, parity and contributor snapshot; `s.lite_artifact_id`
supplies the identity cross-check. Draft entry has 16 (inventory carrier
added). Exact control-record names are allowed only for a
`proven-write-attempt` and never by prefix.

| Step | What the Fork integration must supply and call |
| --- | --- |
| `validate` | Exact tag ref, upstream Release by ID, recursive tag dereference, `git/commits/{F}` for tree/trailers, `contents` for workflow SHA, repo ID, run/jobs/artifacts paging, enable UTC and historical exclusion. Derive `Source` and call `build_snapshot` → `fr.validate_source` (returns the derived verdicts). `lite_outputs` are the 12 reviewed `needs.lite.outputs` fields, checked as strings. |
| `parity` | Read the non-`release-*` parity carrier by artifact ID, supply its independent `_raw_bytes`; `build_inventory` checks the seven named cases, assertions, SHAs, artifact IDs and fixed consumer commit. |
| `inventory` | First checkpoint with `fr.INVENTORY_COLLECTION` and no inventory ID. Download 12 non-Mac groups + Lite + parity carriers by ID, call `fr.build_inventory(s, snap, archives, parity_report=<independent _raw_bytes copy>, workdir=<dedicated temp>)` (the independent raw copy and bounded workdir are REQUIRED), then `hashlib.sha256(plan_bytes)` → `s.plan_sha256`; roll the reviewed `plan.json`/`SHA256SUMS.txt` into the carrier, rebuild the snapshot, call `ga.build_handles`, then `ga.verify_inventory_receipt(..., trusted_parity=first["plan"]["parity"], handles=handles)` — `build_handles` comes FIRST. `receipt_from_inventory` binds only the 29 fingerprints, inventory/plan/sums/parity SHAs, not the six parity digests; a complete `carrier-verified` result requires the frozen plan's independent parity and all 29 intact DISK handles, from which the six digests are recomputed. A metadata-only preliminary read (`metadata_only=True`) reports `carrier-verified: False` and never claims completion. Omission, `None`, empty or carrier-sourced evidence is refused. The 29 streamed fingerprints must equal the receipt. |
| `draft` | `ga.read_view` (complete releases/assets/release-by-id plus upstream/tag/authorization/concurrency rechecks) → `fr.draft_plan(..., receipt=..., task=fr.SAME_RUN_DRAFT)` → `fr.apply_draft_plan` with `ga.ReadTransport` and `dry_run=True` by default. Only a separately reviewed, externally authorized writer job may construct `ga.WriteAuthorization`, `ga.WriteTransport`, a durable `AttemptStore` and `dry_run=False`. |

The default CLI is unconditionally a dry-run:

```sh
python3 .github/fork-release/fork_release.py <offline-fixture-dir>
python3 .github/fork-release/rehearse_api.py
python3 .github/fork-release/rehearse_api.py --offline-write-rehearsal
python3 .github/fork-release/rehearse_api.py --fail run-http-502
python3 -m unittest discover -s .github/fork-release -p 'test_*.py' -v
python3 -m py_compile .github/fork-release/*.py
```

`fork_release.py` reads only `snapshot.json`, `source.json` and `view.json`.
`rehearse_api.py --offline-write-rehearsal` enables **only the simulator's own
gate** with an offline token and patches `github_api.urllib_sender` with an
asserting guard; it cannot reach GitHub. `--fail` takes comma-separated
labels named after a request purpose stage (`run-http-502`,
`releases-timeout`, `artifacts-read-disconnect`, `attempt-jobs-http-403`,
`page-2-failure`, `create-502`, `create-disconnect`, `upload-422`,
`upload-disconnect`, `artifact-redirect`).

## First-production checklist, operator and enablement limits

1. The original publisher independently reviews the exact tag and its
   recursive ref, T/M/F/Y, the upstream Release by ID, the four trailers, the
   approved workflow bytes and the writer's fixed **full commit SHA** plus the
   SHA256 of `fork_release.py`, `github_api.py` and `parity_evidence.py`
   (exact committed LF blob bytes, never CRLF working-tree bytes); `receipt.py`
   is loaded by the same fixed writer commit but has no separate file digest.
   That record is bound to R before any production dispatch. No event input,
   tag constant, artifact or report can self-report authorization.
2. `WriteAuthorization` must come from an externally reviewed Fork-side
   configuration: `repository`, `repository_id`, `actor`, `tag`, `version`,
   `enabled_since` UTC, `excluded_history`, `writer_commit`,
   `writer_logic_sha256`, `writer_adapter_sha256`, `writer_evidence_sha256`
   and `trusted_record`. The
   **expected operator** is the human dispatch actor `wojzj57`; the
   installation token cannot call `/user` and cannot claim to be a personal
   operator. The draft author is the `github-actions[bot]` identity.
3. `check_authorization` requires a real read client (no `client=None`
   self-reported fallback) and uses the upstream API's `published_at` as the
   only enable-time source, compares parsed UTC instants (never timestamp
   strings), refuses `version <= 0.24.6`, walks a bounded parent chain from
   the writer commit to refuse one equal to or descended from the candidate F,
   and matches all three file digests byte for byte. The first-production
   restriction therefore lives here on the Fork integration side: only a
   **new version strictly after the approved enable time** is in scope,
   historical tags/IDs stay excluded, and Lite packaging never depends on
   this tool.
4. Historical candidates, old YAML, old Runs and the Orca automation stay
   disabled and are never re-dispatched, re-run or adopted. The draft's
   eventual publication is a separate decision of the original publisher.

## Create-intent persistence and draft recovery (B2/B3)

A create POST is sent only after a `persistent=True` `AttemptStore` confirms
an `_attempt_record` bound to R/B/U/tag/F/workflow path/SHA/ID/repository/
repository-ID/inventory ID/outer SHA/plan SHA/sums SHA and the unique marker,
and returns `create-attempted: True`. The abstract store is a closed
contract, not a new service, permission or invented GitHub field; a temporary
disk file or in-process dict is not cross-attempt persistence. The offline
`FileAttemptStore` test double is isolated from production, needs the explicit
`offline_test_double=True` flag from the rehearsal module and is never wired
into a real writer job. A missing or conflicting record keeps the writer OFF.
On a lost create response the attempt record is deliberately not cleared;
recovery is read-only, never a blind resend.

A unique machine-readable body flag (`schema`, repo ID, U/tag/T/M/F/Y, R/B,
inventory ID and outer SHA, plan SHA, sums SHA, parity SHA) plus exact tag,
`draft=true`, trusted bot author, `GET /releases/{id}` read-back and the
external handoff record form the **only** recovery anchor. `ga.WriteTransport._create`
persists the real create-response ID after read-back; no test-side placeholder
ID is accepted. If the create response was lost but the handoff record says a
create was attempted, the unique flag is a read-only discovery path: the
confirmed ID is returned as `persist`, no draft is recreated, and no
unknown/marker-less/manual/historical/published draft is adopted. An empty
release list with a recorded attempt stops for publisher review; it never
retries create. Zero or multiple candidates, an author or fingerprint
mismatch, a changed frozen plan, a read error, or a published Release means
zero writes and a conflict for the original publisher. Recovery never uses
"latest same-name archive", `updated_at`, a reconstructed plan or job `needs`
outputs. Upload ownership of A by D is proven from D's own fully paged asset
list before `GET /releases/assets/{A}`; the real 201 may omit `digest`, so the
ownership row and the single-asset read-back provide the byte identity.

Before any write the complete asset list is scanned. Unknown assets, duplicate
or case-colliding names, `starter`/non-`uploaded` state, zero or wrong size,
`digest=None` and digest conflicts, and assets belonging to another Release
stop **all** writes, even when only the last item is wrong. Only
`29 - present` assets are uploaded in fixed order with the global sums last;
no `--clobber`, delete, rename, rebuild, tag creation or publish.

## Reproducible checks made (offline)

```sh
python3 -m unittest discover -s .github/fork-release -p 'test_*.py' -v
python3 -m py_compile .github/fork-release/*.py
python3 .github/fork-release/rehearse_api.py
python3 .github/fork-release/rehearse_api.py --offline-write-rehearsal
python3 .github/fork-release/rehearse_api.py --fail <label>
sha256sum .github/fork-release/*.py
```

Run the discovery above to see the current test set rather than relying on a
fixed count: one pre-existing skip remains when the old real product ZIP is
absent from this machine, and the two original rehearsals and all old
regressions are kept unchanged. The descriptions below cover the reviewed
matrix, real-archive grouping, source and Lite-output binding, sidecar/inner
verification/provenance/ABI/packager/finalWasm, fixed consumer commit, parity
negatives, `B=1`/`J=2` retries, exact job names, three-checkpoint contracts
and their strict negative set, create/partial/complete/published/conflict
paths, B2 recovery and real-ID persistence, dry-run zero-write enforcement,
write-interruption (403/404/429/502/504, disconnects, page-2 failure,
create-502, upload-422), recheck-before-each-write, final read-back,
no-overwrite boundaries, cross-Release assets, `digest=None`, UTC enable
bounds, wrong writer bytes, bounded streaming handles with a reproducible
memory contract, no duplicate downloads or aggregate asset reads, real REST
shapes, exact endpoint/method/header contracts, Azure Blob signed redirect
host CLASS/query redaction, POST redirect refusal and credential redaction.
The coordinator's counterexample (one case's two PNG digests differ, all
`ok`/`true`, difference counts and the report/carrier/external SHA
consistently recomputed) is refused before any write intent, in both the
in-memory inventory and the authorized offline rehearsal; the offline
attempt-store file is never created. A separate offline rehearsal with
`--fail create-disconnect` leaves a durable
attempt record readable by a second process; a temporary positive test reads
the real product `photocraft-lite-0.24.6.zip` (e58adf4f) central directory
and hashes only — its `licenses/` subdirectory is accepted; its contents are
never run, copied into source, or used as a dependency. Flat outer and
inner-Lite readers are separately tested with extra/tampered/traversal/
literal-backslash negatives. All other data is local fake data; no real
workflow was triggered and no real Release state was read or written.

## Deliberately NOT here (remaining integration, separate review)

* No draft job, release asset upload, signing, repository mutation,
  trusted write configuration, protected environment or approval change.
  The only new outputs are internal Actions reports. Offline transfer
  tests cannot verify actual service responses or permissions.
* WIRING-26 §3's protected environment and trusted publisher handoff have no
  decided real strategy here: only a closed `AttemptStore` interface and an
  isolated offline test double exist. No new service, policy, token, GitHub
  field or permission was invented; a temporary disk or in-memory store is
  explicitly not accepted as cross-attempt production persistence. Codex must
  still verify the CI trusted inputs and the real recovery landing point.
* `PUBLISHER_FINAL` is a separate completed-run read-only contract on the
  exact `NEW_TASK_JOB_SET` (21 expected successful names and two required
  skipped rows; the shared `platforms / macOS universal` completed/skipped
  placeholder is optional, four derived verdicts, successful run conclusion);
  `COMPLETED_RUN_TASK` remains the historical 48695652290
  sample only. First attempt and a legitimate draft-only J=2 completion are
  accepted; missing Lite, extra job, mixed retry, wrong identity, wrong
  status/conclusion and wrong job IDs are refused. No authorization was
  relaxed. GET-probe wiring belongs to another change; the production paging
  limit is unchanged.
* The independent synthetic storage probe is only a no-publish observation, not a production write basis. In the first ordinary push's real run (52299154565) both same-name claim artifacts succeeded, so the exactly-one-winner check correctly failed: Actions artifacts did NOT demonstrate exclusive creation. The winner threshold is unchanged, no winner is chosen by hand, and the probe's trigger path is untouched. Neither that mechanism nor its `not-sent` record authorizes a create request; cross-machine/cross-attempt persistence, deletion and expiry windows remain unproven.
* The Fork does not build, sign or release macOS packages, so no real
  no-publish macOS run or 180-minute budget check is part of this scope.
  A real `workflow_call` cross-job output check, and a real clean-snapshot
  parity report with two real modules and the consumer ABI are still pending
  from their own work streams. The producing team's pure parser is not
  imported here: reuse of `json_loads`/`verify_digests(...)` is possible only
  after an independent freeze review at a trusted version. No candidate commit's or
  downloaded archive's script is available to the writer executor. No end-to-end success, real publish ability or
  permission to enable the writer is claimed.
