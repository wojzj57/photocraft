# PhotoCraft Lite — single-command product

Root entry (Windows and Unix, no bash required):

```sh
cargo run --locked -p xtask --no-default-features -- lite
```

It preflights the fixed tools, builds the Lite WASM from this checkout, optimizes it, packages
`dist/lite/photocraft-lite-<workspace version>.zip` plus a `.zip.sha256` sidecar (the sidecar
checks only the ZIP file name), and writes `dist/lite/verification.json` — the machine-readable
record of the automatic and independent acceptance checks. No publishing, pushing, tagging,
branch work or workflow changes. The command refuses `PHOTOCRAFT_VERSION`,
`PHOTOCRAFT_BUILD_SHA`, `PHOTOCRAFT_BUILD_DATE` and `RUSTFLAGS` overrides, and refuses a dirty
working tree.

```sh
cargo run --locked -p xtask --no-default-features -- lite --plan
cargo run --locked -p xtask --no-default-features -- lite --verify-only dist/lite/photocraft-lite-0.24.6.zip
cargo run --locked -p xtask --no-default-features -- lite --out <empty directory>
```

`--plan` prints the asset operation table without writing. `--verify-only` re-checks an existing
ZIP offline: sidecar, ZIP CRCs/paths, SHA256SUMS, manifest and the final module's ABI through
Node. `--out` must name an empty directory (the default `dist/lite` is reused for re-runs).

## Fixed tools and installation

| Tool | Fixed version | Install |
| --- | --- | --- |
| Rust + cargo | `1.100.0` (`rust-toolchain.toml`) | `rustup toolchain install 1.100.0` |
| target | `wasm32-unknown-unknown` | `rustup target add wasm32-unknown-unknown --toolchain 1.100.0` |
| wasm-bindgen-cli | `0.2.130` (matches `Cargo.lock`) | `cargo install wasm-bindgen-cli --version 0.2.130 --locked` |
| wasm-opt (Binaryen) | `version 123` | Binaryen 123 release, put `wasm-opt` on `PATH` |
| Node.js | offline verification host only | any installed Node with `zlib.brotliCompressSync`; record its version in `verification.json` |
| trunk | `0.21.14` (CI pin) | needed only for the independent same-commit full-Web comparison; the root command reports the comparison as unavailable when trunk is missing |

A mismatch or missing tool fails with the exact install command, never a silent `latest`.
Tool preflight is separate from product downloads: the command never fetches a tool or a fixture.
The first build needs Cargo's crate cache (the workspace `Cargo.lock` is committed); no network
access is required by the command itself.

## What the command builds

```text
cargo rustc --locked -p photocraft-io --lib --crate-type cdylib \
  --target wasm32-unknown-unknown --profile lite --features lite-bindings \
  --message-format=json --target-dir <dist/lite/.target> -- --cfg photocraft_lite_entry
wasm-bindgen <compiler-artifact> --target web --out-name ag-psd-photocraft --out-dir <stage>
wasm-opt <stage>/ag-psd-photocraft_bg.wasm -Oz --enable-bulk-memory \
  --enable-nontrapping-float-to-int --enable-sign-ext --enable-multivalue \
  --enable-reference-types --strip-debug --strip-producers -o <stage>/final.wasm
```

Only `final.wasm` is shipped, under `ag-psd-photocraft_bg.wasm`; intermediates stay in the
private stage. The `--out-name` is fixed by the real consumer's import namespace
`./ag-psd-photocraft_bg.js`. The complete Web app (`wasm-release` profile, `heif` feature,
`trunk build --release`) is never modified and never carries the `engine_render_png` Lite marker.

## Verification boundary

Automatic: tool preflight, clean-tree check, isolated cdylib build, generated glue/types,
optimized final ABI (imports, exports, externref table length, interface/Engine versions),
generated-glue `initSync` and async init, seven local legal PSD samples' PNG bytes and decoded
RGBA, font/text/visibility/error/disable behaviour, gzip/Brotli round-trip, ZIP hashes and
manifest. Everything is recorded in `dist/lite/verification.json` and the package's
`manifest.json`.

`verification.json` is written only when every automatic step succeeds: fixed tool preflight, a
clean tree with no version/`RUSTFLAGS` overrides, isolated `cargo rustc`, generated glue/types,
`wasm-opt`, final ABI, `initSync`/async init, seven fixtures' PNG bytes and RGBA, font/text/
visibility/error/disable behaviour, gzip/Brotli round-trip, and the ZIP's `SHA256SUMS` fixed
point. Its success condition is `verification.summary = {total: 46, passed: 46, failed: 0}` and
`verification.errors = []`; a nonzero host exit aborts the command instead of writing a record.
`acceptance.automatic` lists the steps; `acceptance.independent` lists what the root command does
**not** claim.

Required tool versions: rustc/cargo `1.100.0`, wasm-bindgen-cli `0.2.130`, wasm-opt
`version 123`, and a Node.js with `WebAssembly`, `zlib.brotliCompressSync` and ES modules (tested
with `v24.22.1`). Exact installed version strings are recorded in `acceptance.tools` and in the
package's `manifest.json`. `--verify-only` performs no tool preflight other than Node.

Independent (not silently claimed as passing): the same-commit complete Web build and its
PNG/RGBA comparison, the real `ag-psd` consumer at
`28abc4eda40322866b55efbfd4f17d4e26c61f5e`, the workspace's `cargo test`/clippy/layers/wasm/
test-corpus checks, and a clean-checkout repeat build on another platform. The root command
lists these explicitly under `acceptance.independent`.

Node scripts here (`verify.mjs`, `compress.mjs`, `abi.mjs`) are offline test/verification hosts
and ZIP/compression helpers, not product runtime code or handwritten JS in an app.
