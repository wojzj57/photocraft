# Portable PhotoCraft Lite packaging kit

Copy **this whole directory** into another project (for example `tools/pc-lite`). It is an
independent Cargo workspace (`publish=false`, its own `Cargo.lock`) with the single packaging
implementation, the Engine v1 binding, the exact compatibility recipe, offline Node verification
hosts, legal fixtures, licences and instructions. Nothing outside this directory is needed:
no PhotoCraft Fork clone, Git remote, GitHub, Orca, ag-psd checkout, Photoshop, preview, old
package, machine-specific path or `xtask lite`.

Provide one trusted local PhotoCraft source directory and one external output directory.

```sh
cargo +1.100.0 run --locked --manifest-path tools/pc-lite/Cargo.toml --target-dir ./host-cache -- --source "../sources/PhotoCraft 0.24.6" --out ./artifacts/lite
cargo +1.100.0 run --locked --manifest-path tools/pc-lite/Cargo.toml --target-dir ./host-cache -- --verify-only ./artifacts/lite/photocraft-lite-0.24.6.zip
cargo +1.100.0 run --locked --manifest-path tools/pc-lite/Cargo.toml --target-dir ./host-cache -- --verify-only ./artifacts/lite/photocraft-lite-0.24.6.zip --source "../sources/PhotoCraft 0.24.6" --require-report
cargo +1.100.0 run --locked --manifest-path tools/pc-lite/Cargo.toml --target-dir ./host-cache -- --source "../sources/PhotoCraft 0.24.6" --out ./artifacts/lite --plan
```

PowerShell runs each line as one command; check `$LASTEXITCODE`. `--source` is the source root,
`--out` a new or empty directory outside the kit and source, `--target-dir` only the kit's own
build cache. `--plan` prints the selected recipe, tools and output without creating a build copy
or writing outputs. Add `--offline` to force offline product compilation after warming caches.
`--verify-only` alone needs no source or report. With `--source` it is the strict CI form: it reads
and fully checks `verification.json`, so `--require-report` is implied (spelling it out is allowed
and has the same effect). Each single-value option may appear at most once. Strict verification and
`--plan` also refuse the build-changing environment overrides and parent Cargo configurations that
a build refuses; they never run a script from the external package. Strict verification also
accepts a clean checkout's LF/CRLF spellings of the audited `.cargo/config.toml` as a cwd; any
other parent Cargo configuration is refused. A host cwd with its own `.cargo/config.toml` must
use an isolated cwd.

Windows `core.autocrlf=true` is supported: `.gitattributes` fixes the kit's text resources to LF
and the tool verifies every hashed resource at startup. A snapshot export must come from
`git archive`/`cat-file` blobs, not a CRLF-converted working-tree copy.

## What the first command does

1. Checks the fixed tool list (`tools.toml`), rejects environment overrides that would change the
   product build, rejects a parent `.cargo/config.toml`, and validates the kit's own resources
   and fixture hashes.
2. In an exclusive private temporary area, takes a read-only byte-exact source snapshot: for a
   Git root, `ls-tree -rz` + `cat-file --batch` blobs (never the CRLF worktree), clean status and
   a stable HEAD/tree; for a directory without `.git`, an audited full enumeration. No parent
   Git repository is consulted. Input changes during the read abort the run.
3. Matches exactly one audited `compat.toml` recipe by the six-file structural front image,
   two anchor images and TOML layout. Only the workspace version line in root `Cargo.toml`
   and the matching version lines in every local (source-less) `Cargo.lock` package block are
   normalized to a fixed placeholder: a pure patch-version bump has the same structural image,
   so no new recipe or kit change is needed. Every other byte, including all dependency edges,
   is hashed as-is; the original full-file hashes remain in `adaptations`, `lockSha256` and
   `contentSha256`. Whole-tree content hashes and commit/tree identities are **recorded** in
   `source` and `packager`, not used as everyday gates; unrelated README/docs changes therefore
   do not block a structurally compatible build.
4. Applies the same `io-bytes-v1` recipe to **only six paths** in the private copy, with unique
   exact anchors, verified before/after images and no broad text replacement: root profile,
   `crates/io/Cargo.toml` feature/target dep, one `Cargo.lock` dependency edge, exclusive
   `crates/io/build.rs` and `crates/io/src/lite.rs`, and three exact `lib.rs` anchor edits.
   Unknown conflicts fail. Nothing is written to the input source.
5. Builds one cdylib from the private copy (`cargo rustc --locked ... -- --cfg
   photocraft_lite_entry`), binds web ESM glue with wasm-bindgen 0.2.130, optimizes with
   wasm-opt `-Oz`, runs ABI, compression and offline behaviour hosts, then builds a canonical
   store-only ZIP, external `.zip.sha256` sidecar and `verification.json`. Results move to
   `--out` only after a full read-back; the private area is released.

Output: `photocraft-lite-<V>.zip`, `photocraft-lite-<V>.zip.sha256`, `verification.json`. `<V>`
comes only from the input's `[workspace.package] version`. Same-version packages from different
sources go to different `--out` directories; an existing non-empty output is refused.

## Verification boundary

`verification.json` is written only when the automatic checks are non-empty, complete and entirely
passing: `verification.summary.total > 0`, `total == passed == checks.length`, `failed == 0`,
`errors == []`, every `check.pass === true`, plus cross-checks of `artifacts.wasm.sha256` against
this build's final WASM and ABI interface/Engine/arity/externref values. A nonzero host exit
aborts the command. It records the seven synthetic sample pairs' PNG bytes and decoded RGBA,
text bounds, visibility and changed-pixel relations, font registration and **real isolation**
with an OFL-derived non-built-in family, damaged-input errors, reuse and `disable()`. The static
reference PNGs are regression fixtures, not a same-commit full-Web comparison.

`--verify-only` checks the external sidecar, the canonical ZIP byte format (duplicates, extra
entries, path traversal, CRC, central directory, tail data), the exact 13-file whitelist,
`SHA256SUMS` in both directions, manifest schema/version/product/recipe, final WASM hash and the
ABI measured from those WASM bytes through Node. It **does not** replay the seven fixtures, prove
the publisher's identity or confirm a same-commit full-Web comparison; it reports `scope`
accordingly. With `--source` (or `--require-report`) it additionally binds `verification.json` to
the ZIP/manifest and to the real package WASM: hash and byte length, the measured ABI, ZIP
hash/bytes, version, head/tree, source/packager, `kitSha256`, `recipeId`, `recipeSha256`, a
non-empty complete passing acceptance set, and the original source's content/lock digests. The
same environment/path protections as a build apply. Integrity of a self-consistent package is not
proof of a trusted external digest: the sidecar/report must come from the publisher's own channel.

Independent, explicitly not claimed: unadapted same-commit full-Web PNG/RGBA comparison through
the real consumer, isolated real `ag-psd` consumer test, the product's `cargo test`/clippy/
layers/wasm/test-corpus checks, a second-platform clean rebuild, and publisher/release
eligibility. `acceptance.independent` lists these.

## Fixed tools and install

| Tool | Fixed version | Install |
| --- | --- | --- |
| Rust + cargo | `1.100.0` | `rustup toolchain install 1.100.0` |
| target | `wasm32-unknown-unknown` | `rustup target add wasm32-unknown-unknown --toolchain 1.100.0` |
| wasm-bindgen-cli | `0.2.130` | `cargo install wasm-bindgen-cli --version 0.2.130 --locked` |
| wasm-opt (Binaryen) | `version 123` | Binaryen 123 release, put `wasm-opt` on `PATH` |
| Node.js | >= 22 (tested `v24.22.1`) | any Node with `WebAssembly`, `zlib.brotliCompressSync`, ES modules |
| Git | >= 2.40 (tested `2.51.0.windows.1`) | only for Git-mode source identification |

A missing/mismatched tool fails with its install hint, never a silent `latest`. The kit never
downloads a tool, fixture or product source at runtime.

### Kit self-tests in any host project

`cargo +1.100.0 test --locked --offline` checks the kit's ZIP, report, recipe and resource
contracts with a self-contained temporary Git fixture. It does not need a PhotoCraft checkout,
does not write to the host project or the input source, and does not invoke `cargo` recursively.
The fixture covers HEAD-tree blobs with `core.autocrlf=true`, exact snapshot bytes, a pure patch
version change, dirty-tree refusal, and a read-only `--plan`. A separate regression rejects
README-only Git hosts, unrelated Rust hosts with `Cargo.toml`/`Cargo.lock`, and hosts that commit
a copy of the kit; in a real audited product tree it additionally checks that tree's HEAD blobs
and `--plan` (or its dirty-tree refusal) instead. Both outcomes are printed with `--nocapture`.
Give each copied kit its own `CARGO_TARGET_DIR`: `env!("CARGO_MANIFEST_DIR")` is compiled into the
test binary, so sharing a cache between different copies can run another copy's binary and hide a
host-specific regression.

### Build-time path protection

A new build now injects one target-cfg `--config` array of `--remap-path-prefix` flags into the isolated product Cargo subprocess, keeping the audited triple/cfg flags, entry cfg and `--target-dir`/`--offline` adjacent. It also refuses build-changing environment and Cargo config overrides early; the one byte-identical audited `.cargo/config.toml` in the private copy is allowed by its exact path and hash, and every other config layer keeps the full key, include and remap checks. Before any external output is created, the exact 13 package bytes and the two serialized external buffers are scanned for the build machine's private roots in raw, escaped, JSON and unaligned UTF-16 spellings. The scan compares whole absolute component sequences and bounds every start by the shortest non-empty needle, so a preceding binary length byte cannot hide a complete root, empty or short buffers are safe, and a sibling directory name is not mistaken for one. Filename punctuation continuing the last component (`R2/x`, `R_copy/x`, `R-copy/x`, `R.copy/x`) stays clean when only `R` is private, while a private parent root, a real separator, quote, control byte, escape or binary byte after `R` still counts; only fixed member/root categories appear in failures. The root list lives in memory only and never enters the recipe, report, plan or source copy. Subprocess and parser diagnostics are reduced to fixed categories. `--plan`, bare `--verify-only` and strict report verification keep their original boundaries and are not subject to the build-machine gate. Each copied kit should still use its own `CARGO_TARGET_DIR` for the self-tests.

### Offline warm-up (optional)

The first `cargo run --locked` may download the kit's own locked crates. The product's lock has
Git-pinned dependencies; a cold runner cannot build offline with only a source tree. In a trusted
environment, warm both caches with `cargo fetch --locked --manifest-path <kit>/Cargo.toml` and
`cargo fetch --locked --manifest-path <source>/Cargo.toml`, or use `cargo vendor` with a reviewed
source replacement at an independent location. Different Git pins need separate preparation.
Then `--offline` forces `--offline --locked` for the product build; a cache miss reports the
target and lock digest instead of falling back to `latest`. No other working tree needs to be
modified.

## Recipes, licences and clean-room boundary

`compat.toml` currently registers two audited layout families: the official v0.24.6 source and
the pre-Lite Fork shape. Both use the same exact `io-bytes-v1` adaptation. `inputsVersion` and
`[inputs].version` document the audited baseline only; `--plan` prints the matching
`recipeVersion` beside the real `version`, and neither field gates the input. Their recipe entries
are version-independent: only the workspace version string changes for a pure patch bump, and
`<V>` in output names comes from the real input version. `recipeSha256` is SHA-256 of
`compat.toml` with both `kitSha256` and `recipeSha256` lines replaced by `""`; the two
`anchor*Sha256` values are SHA-256 of `binding/io-adapter.json`'s exact `import`/`export` edit
`before` strings. All are recomputed at startup and recorded in the manifest/report. A real
upstream change to any of the six front files' other bytes, the three `lib.rs` anchors, the
`wasm-bindgen` lock edge, the toolchain/target config, fonts/licences or ABI needs a new audited
data entry after an independent run — never a runtime fallback or a version guess.
`binding/lite.rs` is the repository's own Engine v1 binding; `binding/io-adapter.json` holds only
the exact anchors and small helper extraction shared by the audited `crates/io/src/lib.rs`.
The product ZIP's `LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`, `ATTRIBUTION.md` and two OFL texts
come from the **input source** (root and `assets/fonts/`), never the kit's copies. Fixture
provenance is in `fixtures/PROVENANCE.md` and `fixtures/SHA256SUMS`. The kit's own code and
licences are described in `ATTRIBUTION.md`.

The kit records actual source kind, commit/tree (or `null` for a snapshot), content/lock digests,
tool versions and adaptation hashes. It does not forge a Git identity, treat a public package as
an official release, or grant Fork CI/release qualification; those remain with the calling
publisher's independent checks. Node `*.mjs` files are offline test/verification hosts and
compression helpers, not product runtime code.
