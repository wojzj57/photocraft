# Attribution for the portable PhotoCraft Lite packaging kit

This directory is a self-contained, copyable Rust tool (`photocraft-lite-packager`) plus its
offline Node verification hosts, compatibility recipe and fixtures. Its code is original to this
repository and licensed MIT OR Apache-2.0 (`LICENSE-MIT`, `LICENSE-APACHE`). `NOTICE` is copied
from the repository's own notice and applies to the kit's code; it does not claim to be the input
project's notice.

- `src/*.rs`, `binding/lite.rs`, `binding/build.rs`, `binding/io-adapter.json`, `abi.mjs`,
  `compress.mjs`, `verify.mjs`, `compat.toml`, `tools.toml`, `README.md`, `tests/` — original
  work for the `lite-distribution-26` experiment, MIT OR Apache-2.0. `binding/lite.rs` and the
  two extracted `checked_import`/`checked_export_stages` helpers come from this repository's own
  `crates/io` source; no external application's code was read or copied.
- `fixtures/*.psd` and `fixtures/*.png` — original synthetic samples and static regression
  references; full provenance and hashes are in `fixtures/PROVENANCE.md` and
  `fixtures/SHA256SUMS`, MIT OR Apache-2.0.
- `fixtures/PCLite-Isolated.ttf` — an equal-length family-name derivative of the input's
  `assets/fonts/JetBrainsMono-Regular.ttf`, OFL-1.1; see `fixtures/PROVENANCE.md`. The OFL text
  itself is shipped in the product ZIP from the input's `assets/fonts/OFL-JetBrainsMono.txt`.
- Tool lockfile dependencies: all crates come from crates.io under their published licences
  (MIT, Apache-2.0, BSD-3-Clause/Unicode-3.0 variants and equivalent permissive terms already
  used by this repository's own lockfile). `Cargo.lock` records exact versions and checksums.

The product ZIP's code licences, notice, attribution and bundled-font OFL texts are taken from
the trusted input source root, not from this kit's copies; their content can differ between the
official source and a Fork. The kit records the actual source identity and adaptation hashes but
confers no publisher identity, release eligibility or Fork CI provenance.
