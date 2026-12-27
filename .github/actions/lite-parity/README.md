# lite-parity: reusable read-only two-module acceptance step

A composite action and its bounded scripts under `.github/actions/lite-parity/`.
This is CI release-gate tooling, not an app crate and not a product/packaging
tool: no workflow YAML is changed here, no generic packager depends on ag-psd,
and no network, token or third-party runtime service is used by the action. The
caller owns upstream Web/Lite artifact downloads, REST metadata, consumer
preparation, fixture checkout and the upload of the result.

Original work in this directory is MIT OR Apache-2.0, the same as the
repository's code. The seven legal PSD/font fixtures stay in the product
repository at `packaging/lite/fixtures/` with their `SHA256SUMS` and
`PROVENANCE.md`; they are never copied into this module. No external evidence
path, personal sample, old WASM, preview binary or private dependency is
checked in. The only external component is the public frozen consumer
`wojzj57/ag-psd@28abc4eda40322866b55efbfd4f17d4e26c61f5e` (MIT), prepared by
the caller with its reviewed lockfile. Provenance of the reviewed formats:
`packaging/web/package.sh` (Info-ZIP site, `photocraft-parts 1`), the Lite
workflow's four-file artifact set, `packaging/lite/compat.toml [inputFonts]`,
and the public consumer's Git blobs.

## Interface

`mode` is `production` (default) or the explicit specialized
`pr-rehearsal` entry. Production writes only `<report-out>/parity.json`;
PR rehearsal writes only `<report-out>/rehearsal.json` with
`releaseEligible: false`. The ZIP/consumer/case verification algorithm is one
shared implementation; only the identity parser and the output document differ.
Production still requires the exact `v<V>` tag, `release-web` and B=1.

| Input | Meaning |
| --- | --- |
| `mode` | `production` (default) or `pr-rehearsal` |
| `identity-json` | reviewed production F/Y/V/R/B or PR H/Y/P/V/R/B, artifact IDs, outer SHA256s and the reviewed event/branch/actor |
| `web-outer`, `lite-outer` | the two downloaded Actions outer archives, byte for byte (`skip-decompress: true`) |
| `web-metadata`, `lite-metadata` | the two REST artifact metadata rows by immutable ID |
| `consumer-dir`, `consumer-lock` | isolated built checkout of the exact pinned public consumer and its lock |
| `fixtures-dir` | the product repository's legal fixture directory |
| `fonts-dir`, `compat-toml` | optional candidate `assets/fonts` and `packaging/lite/compat.toml` for the reviewed `[inputFonts]`; must be supplied together |
| `scratch-dir`, `report-out` | two fresh isolated directories; `report-out` must contain no stale success report |

Output: `report` is `<report-out>/parity.json` (production) or
`<report-out>/rehearsal.json` (PR rehearsal), written only on a full pass.
`check_artifact_metadata` binds each REST row to this run/repo/head SHA,
branch, exact artifact name and outer digest; the outer bytes themselves are
hashed. Web outer carries exactly one flat `photocraft-web-<V>.zip`; Lite outer
carries exactly four flat files: `photocraft-lite-<V>.zip`, its `.zip.sha256`,
`ci-provenance.json` and `verification.json`. The sidecar, provenance and
verification report bind the same ZIP digest, bytes, H/Y/V/R/B and artifact
name. The six independently recomputed digests and both modules are bound
again before any success report is written.

### Minimal wiring for the workflow developer

This module does NOT edit `.github/workflows/`; a CI change is its own PR.
The caller's read-only `parity` job (`permissions: contents: read, actions: read`)
should use fixed action SHAs and do roughly:

```yaml
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          artifact-ids: ${{ needs.web.outputs.artifact-id }}
          path: ${{ runner.temp }}/web-outer
          skip-decompress: true
          digest-mismatch: error
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          artifact-ids: ${{ needs.lite.outputs.artifact-id }}
          path: ${{ runner.temp }}/lite-outer
          skip-decompress: true
          digest-mismatch: error
      # REST metadata rows for each ID are fetched by the caller, read-only.
      # Isolated consumer preparation: clone the public wojzj57/ag-psd with
      # --filter=blob:none --no-checkout, checkout --detach 28abc4e..., then
      # npm ci --ignore-scripts, npm rebuild canvas,
      # ./node_modules/.bin/tsc --project tsconfig.json. No inherited token,
      # no `latest`, no path dependency, no stub.
      - uses: ./.github/actions/lite-parity
        with:
          mode: pr-rehearsal
          identity-json: ${{ runner.temp }}/identity.json
          web-outer: ${{ runner.temp }}/web-outer/<outer-file>
          lite-outer: ${{ runner.temp }}/lite-outer/<outer-file>
          web-metadata: ${{ runner.temp }}/web.json
          lite-metadata: ${{ runner.temp }}/lite.json
          consumer-dir: ${{ runner.temp }}/ag-psd
          consumer-lock: ${{ runner.temp }}/ag-psd/package-lock.json
          fixtures-dir: packaging/lite/fixtures
          fonts-dir: assets/fonts
          compat-toml: packaging/lite/compat.toml
          scratch-dir: ${{ runner.temp }}/lite-parity-scratch
          report-out: ${{ runner.temp }}/rehearsal-report
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: ${{ needs.web.outputs.evidence-artifact-name }}
          path: ${{ runner.temp }}/rehearsal-report/rehearsal.json
          if-no-files-found: error
```

Use one empty directory and one `artifact-ids` value per download, no
cross-run parameters, no guessed inner names and no double download/repackage.
A default (unpacking) download cannot provide the raw outer archive. The
exact outer file name and the REST metadata calls belong to the caller. For
production, use `mode: production`, the `release-web` / `lite-<V>-<F[:12]>-<R>-1`
names, and upload only `parity.json` as `fork-parity`. Never upload the
rehearsal result as production evidence.

### Identity JSON examples (generic placeholders)

Production (exact tag mode, B=1):

```json
{
  "version": "0.24.6", "head": "<40-hex F>", "tree": "<40-hex Y>",
  "run-id": "<decimal R>", "run-attempt": "1", "head-branch": "v0.24.6",
  "web-artifact-id": "<decimal ID>", "lite-artifact-id": "<decimal ID>",
  "web-artifact-sha256": "<64 lowercase hex outer digest>",
  "lite-artifact-sha256": "<64 lowercase hex outer digest>"
}
```

PR rehearsal (explicit specialized entry; `releaseEligible` is never an input):

```json
{
  "scope": "pr-rehearsal", "event-name": "pull_request",
  "repository": "wojzj57/photocraft", "repository-id": "1416703228",
  "actor": "wojzj57", "head-branch": "wojzj57/photocraft-lite-rehearsal-pr-2",
  "head": "<40-hex H>", "tree": "<40-hex Y>", "merge-sha": "<40-hex P>",
  "pr-number": "<decimal>", "version": "0.24.6",
  "run-id": "<decimal R>", "run-attempt": "1",
  "web-artifact-id": "<decimal ID>", "lite-artifact-id": "<decimal ID>",
  "web-artifact-sha256": "<64 lowercase hex outer digest>",
  "lite-artifact-sha256": "<64 lowercase hex outer digest>"
}
```

The strict parser derives `rehearsal-web-<V>-<H[:12]>-<R>-B`,
`lite-<V>-<H[:12]>-<R>-B`, `rehearsal-parity-<H[:12]>-<R>-B` and the two
product ZIP names, and checks H/Y/P/V/R/B, the two IDs and both outer digests
against the REST rows and real bytes. Unknown identity fields are refused.

### Tool versions

Reviewed consumer: public `wojzj57/ag-psd@28abc4eda40322866b55efbfd4f17d4e26c61f5e`,
Git blob LF SHA256 `390b812a…c9c0` (`package.json`) and `c4da209d…7c921`
(`package-lock.json`), lockfileVersion 2, lock root version 34.2.0 (package
version 34.2.6), canvas 3.1.0. CI preparation SHOULD use the fixed Node
22.16.0, `npm ci --ignore-scripts`, `npm rebuild canvas` and
`./node_modules/.bin/tsc --project tsconfig.json`; verify that canvas really
loads and the six reviewed dist files exist. The action's own scripts need
Python 3.11+ and Node's standard library only. A local initialization check
with an existing isolated consumer copy used Node v24.22.1, npm 11.12.1,
tsc 5.9.3, canvas 3.1.0 and the real product fixtures; that is evidence of
initialization only, not of the fixed Node 22.16.0 runner or a real two-module
render. Record the runner's actual tool versions in the step summary.

## Identity, ZIP and consumer checks

- `identity.py` / `rehearsal.py`: strict SemVer/40-hex/decimal/tag (or the
  dedicated PR branch and same-repo/actor/event), distinct IDs and digests;
  `json_loads` rejects duplicate keys and trailing data. REST rows are bound
  to the fixed repository ID `1416703228`, `head_sha`, `head_branch`, run ID,
  name, size and `sha256:` digest.
- `zipio.py` / `zip.mjs`: bounded, read-only ZIP readers; local and central
  headers must agree, with CRC/size checks, no ZIP64, links, encryption,
  unsafe/absolute/backslash/traversal paths, duplicate/case-colliding names,
  unbounded expansion or trailing data. The Actions OUTER shape allows only
  flag 0x08 with zero local sizes and a real trailing data descriptor; Info-ZIP
  `zip -r` sets 0x2 for deflate's compression-level option. Inner product
  ZIPs do not allow descriptors. Web site ZIPs allow verified zero-length
  directory entries, `.htaccess`/`_headers`, one legal root boot module, app
  glue and snippets to EXIST; boot is never selected for comparison.
  `restore_web`/`restoreWeb` requires `photocraft-web-<V>/app/parts.txt`,
  `photocraft-parts 1`, one safe basename prefix and contiguous
  `.part-aa`, `.part-ab`, ... order, then ONE bounded gunzip; it checks WASM
  magic/version, valid sections and the absence of `engine_render_png`.
  `read_lite_zip`/`readLiteZip` keeps the exact 17 members (the original 13
  plus `photocraft-lite.mjs`, `photocraft-lite.cmd`, the POSIX `photocraft-lite`
  launcher and `package.json`), strict LF `SHA256SUMS` covering exactly the
  other 16, and the Lite marker. Only the root POSIX launcher has Unix
  creator-system 3 and mode `0100755`; the other 16 must have the exact
  high-16-bit file type `0100000` and mode `0100644` (creator-system DOS=0
  is allowed alongside it). Missing mode or file type is refused. The outer
  Actions ZIP and Web rules do not change, and no inner member is executed
  by verification.
- `entrypoint.py`: one composition algorithm. It hashes the two outer bytes,
  reads the Web single-member carrier and the Lite four-file carrier, binds
  sidecar/provenance/verification, restores both modules, recomputes the six
  digests, verifies the fixed consumer, runs `parity.mjs` and the mandatory
  `abi-probe.mjs`, then calls `gate.py gate`. Failure exits nonzero, writes no
  success report, and never exposes a stale pre-existing one. Nothing executes
  downloaded content except the pinned consumer's own Node driver with fixed
  argv.
- `consumer.json` and `report.py`/`entrypoint.py`: the public consumer pin is
  `28abc4eda40322866b55efbfd4f17d4e26c61f5e` with the Git blob LF hashes
  `390b812a886516e771608c2703aac4f82b566f40dde2c1bc6167db47a86bc9c0` and
  `c4da209d6efb580ef7fc4d08061a007a7d90ef8b44dc574ed9d7bc9ee797c921`.
  `entrypoint.py` rechecks the detached HEAD, both hashes, lockfileVersion 2
  and the built dist files. No adaptation of `wasmPatch.ts`, no consumer swap
  and no fallback if the fixed consumer cannot identify the full Web module.
- `parity.mjs`: verifies the seven legal fixtures and the root
  `PCLite-Isolated.ttf` against the repository's `SHA256SUMS` (a `Map`, with
  duplicate lines refused); optionally verifies candidate `inputFonts` from
  `compat.toml`; loads both real raw modules with the public
  `createPhotoCraftRenderer` and the pinned `createWasmRuntime`; saves both
  PNGs case by case; compares PNG bytes, decoded RGBA (through the consumer's
  own canvas), decoded shape, `differentPixels` and `maxChannelDelta`; checks
  visibility, text replacement, text bounds, OFL font registration, invalid
  input rejection, reuse after error, isolation, compression round-trips and
  the consumer's `verify.mjs` integration smoke. Every one of the 20
  assertions is emitted as a named top-level check derived from real
  measurements; a missing, false, duplicate or non-boolean check cannot become
  a success assertion. `unavailable`, `skipped`,
  `private-Web-layout-unsupported`, a subset of the seven cases or any failed
  check makes the driver exit nonzero.
- `abi-probe.mjs` / `gate.py`: the mandatory probe's real JSON shape (pinned
  `consumerHead`, real module `sha256`, `liteMarker`/`isLiteByConsumer`, and
  both `patchWebModule.ok` and `createWasmRuntime.ok`) is checked, not merely
  its exit code. An exit-0 probe whose JSON says failure is refused; the Web
  digest is bound to this run's restored module.

## parity.json contract and e326be4 / 2ac1ab5 correspondence

This is the frozen release-side consumer contract (`68810ad` →
`e326be426910cdae31602a48387e246589e19dce` →
`2ac1ab5b39f342ad9efa88996ce6eed792c65641`):

- Required top-level: `passed: true`, `version`, `head`, `tree`, `run-id`,
  `run-attempt`, `web-artifact-id`, `lite-artifact-id`, `consumer-commit`,
  `cases`, `assertions`. `e326be4` tightened `consumer-commit` to the exact
  pinned commit; no other parity field changed. `2ac1ab5` added the six
  independently recomputed digests and strict per-case PNG SHA equality.
- `cases`: exactly `blue, red, OLD, NEW, shadow, bevel, adjustments`, each
  with `png_equal: true`, `rgba_equal: true`, `psd-sha256`,
  `lite-png-sha256`, `web-png-sha256`, `rgba-sha256`,
  `different-pixels: 0`, `max-channel-delta: 0`. Both sides' PNG SHA must be
  equal and the difference counts must be real integers (not booleans).
- `assertions`: ALL 20 names (the frozen ten `PARITY_ASSERTIONS` plus the ten
  `EXTRA_ASSERTIONS`: `public-factory-web`, `public-factory-lite`,
  `runtime-web`, `runtime-lite`, `no-lite-marker-on-web`,
  `lite-marker-on-lite`, `full-web-private-abi`, `consumer-smoke`,
  `compiled-module-web`, `compiled-module-lite`) are strict `true` and come
  from real named checks/measurements. The frozen inventory's ten-name check
  is a strict subset; no reduction for legacy compatibility. The rehearsal
  result is a separate schema and never a `parity.json`.
- Six lowercase bare-hex SHA256 fields, all independently recomputed from
  real bytes, never trusted from the report: `web-artifact-sha256`,
  `lite-artifact-sha256` (Actions outer archives), `web-zip-sha256`,
  `lite-zip-sha256` (product ZIPs), `web-wasm-sha256`,
  `lite-wasm-sha256` (the restored/extracted modules). No alias or duplicate
  semantic field is used.
- The report also records `schema: 1`, the reviewed `consumer` identity
  (commit/package/lock/dist hashes) and `web-restore` details. It contains no
  `unavailable` or `skipped` status string. `canonical_bytes` emits one
  deterministic JSON object with sorted keys; the inventory's strict JSON
  reader rejects duplicate keys.

`build_report` writes only fields recomputed from the reviewed identity, the
six real byte strings and a real pinned-consumer diagnostic result; it refuses
a kit whose module hashes differ from the restored/extracted modules. The
generation-side `verify_release_fields`, `verify_cases` and `verify_digests`
are run before the report is written; the consumer side re-runs them on the
carrier bytes plus independent real bytes.

### Non-executing standard-library parse entry

For the trusted release-side inventory (no candidate script, Node, ZIP
extraction of executable content or WASM execution):

```sh
py -I gate.py verify --report <carrier parity.json> --identity <identity.json> --digests <six-recomputed-sha256.json>
```

`gate.py` imports only `identity.py`, `rehearsal.py` and `report.py`;
`identity.json_loads`, `report.verify_release_fields(doc, ident)`,
`report.verify_cases(doc, ident)`, `report.verify_digests(doc, recomputed)` and
`report.canonical_bytes(doc)` are the same pure functions used by the
producer. `--identity none` skips the identity binding (intended only for
isolated control-logic tests). The `--digests` JSON maps exactly the six
`SHA256_KEYS` to `hashlib.sha256(real_bytes).hexdigest()` values supplied by
the consumer. The producer-side composition (the ABI probe is mandatory) is:

```sh
py -I gate.py gate --identity <identity.json> --mode <production|pr-rehearsal> \
  --kit <real-consumer-kit.json> --digests <six-recomputed-sha256.json> \
  --restore <web-restore.json> --consumer-dist-sha256 <hex> \
  --probe <abi-probe.json> --probe-exit <code> --web-sha256 <web-wasm-sha256> \
  --out <dir>/parity.json   # or <dir>/rehearsal.json for pr-rehearsal
```

Any missing, partial, skipped, forged or mismatched input exits 1 and writes
no success report.

## Tests actually run (offline)

From `.github/actions/lite-parity` — small enough for the caller's `validate`
job before any large build:

```sh
PYTHONPATH=.:tests py -m unittest discover -s tests -p 'test_*.py'
node --test tests/node/*.test.mjs
py -m py_compile *.py
node --check zip.mjs && node --check parity.mjs && node --check abi-probe.mjs
# optional public official Web ZIP: structure + real ABI failure use case only
LITE_PARITY_OFFICIAL_ZIP=<public official Web ZIP> \
LITE_PARITY_OFFICIAL_ABI_PROBE=<official ABI failure JSON> \
PYTHONPATH=.:tests py -m unittest discover -s tests -p 'test_external_official.py' -v
```

Expected results in this workspace: 59 Python tests, 21 Node tests, all pass;
without the optional external variables, one contract test and two official
structure/failure tests skip. With the official public ZIP and its ABI failure
JSON, 0 skips among those two and 1 skip (inventory contract). The Node
`entrypoint.test.mjs` really spawns `parity.mjs` with a bad ZIP and asserts a
nonzero exit plus a written failure kit; `test_rehearsal_e2e.py` really spawns
`entrypoint.py` on wrong ZIP, wrong ID, failed JSON and stale success report,
and asserts nonzero with no success report. Python and Node both run small
Info-ZIP directory/dotfile/boot and descriptor-outer cases with missing,
reordered, duplicated, replaced parts and wrong-ID/name negatives. The
optional external test uses a public official Web ZIP only as a structure and
real ABI failure use case: it verifies the frozen app digest and that both
`ok=false` refuse even at exit 0; it claims no Fork/PR eligibility and brings
no sample into the repository. `actionlint` was not available.

### Frozen inventory interface contract (real interface, synthetic data)

A read-only OUT-OF-REPO copy of
`2ac1ab5b39f342ad9efa88996ce6eed792c65641`'s
`.github/fork-release/{fork_release.py,parity_evidence.py}` was used; no
uncommitted code was imported, no inventory-side file was copied into the
repository or rewritten. The checked-in `tests/test_contract.py` is skipped by
default and reads that copy only when `LITE_PARITY_INVENTORY_DIR` is set. In a
same-tree checkout, set that variable explicitly and run:

```sh
LITE_PARITY_INVENTORY_DIR=<out-of-repo frozen copy> \
LITE_PARITY_REAL_WEB_ZIP=<read-only Web ZIP> \
LITE_PARITY_REAL_LITE_ZIP=<read-only Lite ZIP> \
PYTHONPATH=.:tests py -m unittest discover -s tests -p 'test_contract.py' -v
```

With real ZIP inputs, `Ran 3 tests ... OK`, three `ok` and no skips: the
synthetic canonical report passes the frozen `_json`, `_check_sha256`,
`check_cases`, ten `PARITY_ASSERTIONS`, `CONSUMER_COMMIT` and identity field
checks; the 20 true generation-side assertions are accepted; the frozen
`verify_digests` recomputation agrees with `zipio.restore_web` /
`zipio.read_lite_zip` on all six values, and a forged `web-wasm-sha256` is
refused with `parity report disagrees with the real input on
web-wasm-sha256`. No interface conflict was found; no truth check was
weakened. `DIGEST_FIELDS`, `PARITY_CASE_NAMES`, `PARITY_CASE_FIELDS` and
`PARITY_ASSERTIONS` match the generation-side constants exactly. The
inventory's ten assertions are a strict subset of the generation side's 20;
an inventory-only acceptance is not proof of the full generation-side contract.

### Offline real-byte checks and evidence level

Two legal, pre-existing, read-only, OUT-OF-REPO same-experiment ZIPs were used
only to exercise the bounded readers and the digest interface. They are NOT a
formal candidate pair and NOT a same-commit success claim:

| ZIP | Source mapping | ZIP SHA256 / size | Module SHA256 / size |
| --- | --- | --- | --- |
| `restore-test/release-web3.zip` | Web restore test archive recorded by a diagnostics JSON; three synthetic parts under `photocraft-web-0.24.6/app/parts.txt`; restored module is the E `e58adf4f` preoptimized full Web (no Lite marker). Not this candidate's `release-web`. | `9cba570c…` / 43,845,004 B | `4c81c489…` / 207,147,470 B |
| `build/F/photocraft-lite-0.24.6.zip` | Lite product ZIP; its `manifest.json` `source` maps commit `151f3952…`. | `db4982aa…` / 8,724,437 B | `ff8009b5…` / 8,632,984 B |

These two ZIPs have different source commits and snapshots: their pairing is
a **cross-source synthetic pairing** used only for parser/interface
verification. In the contract test, the identity, seven cases, consumer,
assertions and two outer-archive digests are synthetic fixtures; only the two
product ZIP bytes and the two extracted module digests are real independent
bytes. The conservative conclusion is: bounded parsing, ordered-parts Web
restoration, Lite ZIP member/SHA256SUMS validation, strict JSON/report field
types and frozen-inventory digest recomputation are verified. No claim is
made of a formal archive success, seven real-consumer pixel comparisons,
integration smoke, or consumer ABI identification for these bytes.

A public official Web product ZIP was also read only as structure evidence
and a real fixed-consumer ABI failure use case (restored app
`7ea95e08…`, 86,378,101 B; both probe `ok`s false). It must not be used to
substitute a Fork module or to claim PR eligibility. Negative offline checks
against real diagnostics (also read-only, out of repo): a 0/7 Web-private-ABI
unsupported diagnostic is refused by `cases_from_kit` and
`assertions_from_kit`; an `export defaults (0 matches)` probe is refused by
the probe-JSON gate even though a minimal probe can exit 0. An old 7/7
diagnostic is only a control-logic shape check, never a candidate result.

**Simulation boundaries.** All checked-in Python/Node tests use small
synthetic in-memory archives, identities, reports and diagnostics; the
contract test uses two real but cross-source ZIP bytes only. No real Ubuntu
clean runner, real artifact download/REST fetch, real same-run/head candidate
ZIP pair, fixed-consumer public factory/runtime execution on two final
modules, seven real PNG/RGBA comparisons, `verify.mjs` integration smoke,
cloud CI, parity carrier upload, publish, tag, draft or full release-side
`build_inventory` was run here. A local isolated consumer copy with real
fixtures initialized and loaded its dist modules (Node v24.22.1, npm 11.12.1,
tsc 5.9.3, canvas 3.1.0), but that is initialization evidence only — never a
two-module acceptance claim. The formal action path reads only the caller's
supplied paths in the job's own checkout/scratch; it never reads an external
temporary evidence path and never depends on a test fixture. `gate.py verify`
is the pure parse/verify entry the release-side inventory can reuse without
executing a candidate script.
