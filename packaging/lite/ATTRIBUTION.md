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
  itself is shipped in the product ZIP from the input's `assets/fonts/OFL-JetBrainsMono.txt`;
  the complete copyright and OFL text also travel with the copied kit in `NOTICE`.
- Tool lockfile dependencies: the final independent `Cargo.lock` has 41 external published
  crates.io packages plus the kit itself. The previous categorical statement
  ("MIT, Apache-2.0, BSD-3-Clause/Unicode-3.0 variants and equivalent permissive terms")
  did not describe those expressions: no `BSD-3-Clause` identifier appears among them. The
  per-package table below and the "Portable kit tool lock notices" section of `NOTICE` record
  exact versions, sources, published expressions, checked graph status, use scope, licence
  paths and actual notices. `Cargo.lock` records exact checksums. This is a tool-source-copy
  notice, not a claim of linking, legal compliance or a product ZIP component.
- `fixtures/PCLite-Isolated.ttf`: the family name was changed to "LiteProbe X" in the font's
  name table; the exact original copyright and complete OFL 1.1 text from the frozen input
  `assets/fonts/OFL-JetBrainsMono.txt` are retained in the "PCLite-Isolated.ttf test fixture"
  section of the kit `NOTICE`. The product ZIP still takes its OFL text from the input source.

## Portable kit tool lock dependencies

The "Use" column distinguishes lock membership and checked `cargo tree` graph membership from
linking or distribution. "lock only" means no checked host-target graph contained the package.
The four checked host targets are x86_64-pc-windows-msvc, x86_64-unknown-linux-gnu,
aarch64-apple-darwin and x86_64-apple-darwin; `-e normal,build --frozen --offline` was used.
Published expressions are reproduced verbatim, including the old `MIT/Apache-2.0` slash
spelling, `(MIT OR Apache-2.0) AND Unicode-3.0` and `Apache-2.0 WITH LLVM-exception`.
For OR expressions either retained alternative may be used; AND requires both, WITH retains
the exception. Special terms and full notice texts are in the kit `NOTICE` section named below.

| Package (version) | Source | Use | Published licence expression | Upstream | Notices |
| --- | --- | --- | --- | --- | --- |
| `bitflags 2.13.2` | crates.io (lock checksum) | graph: x86_64-unknown-linux-gnu, aarch64-apple-darwin, x86_64-apple-darwin | MIT OR Apache-2.0 | https://github.com/bitflags/bitflags | NOTICE: Portable kit tool lock notices |
| `block-buffer 0.10.4` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/RustCrypto/utils | NOTICE: Portable kit tool lock notices |
| `cfg-if 1.0.5` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/rust-lang/cfg-if | NOTICE: Portable kit tool lock notices |
| `cpufeatures 0.2.17` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/RustCrypto/utils | NOTICE: Portable kit tool lock notices |
| `crypto-common 0.1.7` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | NOTICE: Portable kit tool lock notices |
| `digest 0.10.7` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/RustCrypto/traits | NOTICE: Portable kit tool lock notices |
| `equivalent 1.0.3` | crates.io (lock checksum) | lock only (no checked host-target graph) | Apache-2.0 OR MIT | https://github.com/indexmap-rs/equivalent | NOTICE: Portable kit tool lock notices |
| `errno 0.3.15` | crates.io (lock checksum) | graph: aarch64-apple-darwin, x86_64-apple-darwin | MIT OR Apache-2.0 | https://github.com/lambda-fairy/rust-errno | NOTICE: Portable kit tool lock notices |
| `fastrand 2.5.0` | crates.io (lock checksum) | graph: all 4 host targets | Apache-2.0 OR MIT | https://github.com/smol-rs/fastrand | NOTICE: Portable kit tool lock notices |
| `generic-array 0.14.7` | crates.io (lock checksum) | graph: all 4 host targets | MIT | https://github.com/fizyk20/generic-array.git | NOTICE: Portable kit tool lock notices |
| `getrandom 0.2.17` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/rust-random/getrandom | NOTICE: Portable kit tool lock notices |
| `hashbrown 0.17.2` | crates.io (lock checksum) | lock only (no checked host-target graph) | MIT OR Apache-2.0 | https://github.com/rust-lang/hashbrown | NOTICE: Portable kit tool lock notices |
| `indexmap 2.14.2` | crates.io (lock checksum) | lock only (no checked host-target graph) | Apache-2.0 OR MIT | https://github.com/indexmap-rs/indexmap | NOTICE: Portable kit tool lock notices |
| `itoa 1.0.19` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/dtolnay/itoa | NOTICE: Portable kit tool lock notices |
| `libc 0.2.191` | crates.io (lock checksum) | graph: x86_64-unknown-linux-gnu, aarch64-apple-darwin, x86_64-apple-darwin | MIT OR Apache-2.0 | https://github.com/rust-lang/libc | NOTICE: Portable kit tool lock notices |
| `linux-raw-sys 0.12.1` | crates.io (lock checksum) | graph: x86_64-unknown-linux-gnu | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | https://github.com/sunfishcode/linux-raw-sys | NOTICE: Portable kit tool lock notices |
| `memchr 2.8.3` | crates.io (lock checksum) | graph: all 4 host targets | Unlicense OR MIT | https://github.com/BurntSushi/memchr | NOTICE: Portable kit tool lock notices |
| `once_cell 1.21.4` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/matklad/once_cell | NOTICE: Portable kit tool lock notices |
| `proc-macro2 1.0.107` | crates.io (lock checksum) | lock only (no checked host-target graph) | MIT OR Apache-2.0 | https://github.com/dtolnay/proc-macro2 | NOTICE: Portable kit tool lock notices |
| `quote 1.0.47` | crates.io (lock checksum) | lock only (no checked host-target graph) | MIT OR Apache-2.0 | https://github.com/dtolnay/quote | NOTICE: Portable kit tool lock notices |
| `rustix 1.1.6` | crates.io (lock checksum) | graph: x86_64-unknown-linux-gnu, aarch64-apple-darwin, x86_64-apple-darwin | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | https://github.com/bytecodealliance/rustix | NOTICE: Portable kit tool lock notices |
| `serde 1.0.228` | crates.io (lock checksum) | lock only (no checked host-target graph) | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | NOTICE: Portable kit tool lock notices |
| `serde_core 1.0.228` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | NOTICE: Portable kit tool lock notices |
| `serde_derive 1.0.228` | crates.io (lock checksum) | lock only (no checked host-target graph) | MIT OR Apache-2.0 | https://github.com/serde-rs/serde | NOTICE: Portable kit tool lock notices |
| `serde_json 1.0.154` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/serde-rs/json | NOTICE: Portable kit tool lock notices |
| `serde_spanned 1.1.3` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | NOTICE: Portable kit tool lock notices |
| `sha2 0.10.9` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/RustCrypto/hashes | NOTICE: Portable kit tool lock notices |
| `syn 2.0.119` | crates.io (lock checksum) | lock only (no checked host-target graph) | MIT OR Apache-2.0 | https://github.com/dtolnay/syn | NOTICE: Portable kit tool lock notices |
| `tempfile 3.27.0` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/Stebalien/tempfile | NOTICE: Portable kit tool lock notices |
| `toml 1.1.8+spec-1.1.0` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | NOTICE: Portable kit tool lock notices |
| `toml_datetime 1.1.3+spec-1.1.0` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | NOTICE: Portable kit tool lock notices |
| `toml_parser 1.1.5+spec-1.1.0` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | NOTICE: Portable kit tool lock notices |
| `toml_writer 1.2.0+spec-1.1.0` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/toml-rs/toml | NOTICE: Portable kit tool lock notices |
| `typenum 1.20.1` | crates.io (lock checksum) | graph: all 4 host targets | MIT OR Apache-2.0 | https://github.com/paholg/typenum | NOTICE: Portable kit tool lock notices |
| `unicode-ident 1.0.27` | crates.io (lock checksum) | lock only (no checked host-target graph) | (MIT OR Apache-2.0) AND Unicode-3.0 | https://github.com/dtolnay/unicode-ident | NOTICE: Portable kit tool lock notices |
| `version_check 0.9.5` | crates.io (lock checksum) | graph: all 4 host targets | MIT/Apache-2.0 | https://github.com/SergioBenitez/version_check | NOTICE: Portable kit tool lock notices |
| `wasi 0.11.1+wasi-snapshot-preview1` | crates.io (lock checksum) | lock only (no checked host-target graph) | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | https://github.com/bytecodealliance/wasi | NOTICE: Portable kit tool lock notices |
| `windows-link 0.2.1` | crates.io (lock checksum) | graph: x86_64-pc-windows-msvc | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | NOTICE: Portable kit tool lock notices |
| `windows-sys 0.61.2` | crates.io (lock checksum) | graph: x86_64-pc-windows-msvc | MIT OR Apache-2.0 | https://github.com/microsoft/windows-rs | NOTICE: Portable kit tool lock notices |
| `winnow 1.0.5` | crates.io (lock checksum) | graph: all 4 host targets | MIT | https://github.com/winnow-rs/winnow | NOTICE: Portable kit tool lock notices |
| `zmij 1.0.23` | crates.io (lock checksum) | graph: all 4 host targets | MIT | https://github.com/dtolnay/zmij | NOTICE: Portable kit tool lock notices |


The product ZIP's code licences, notice, attribution and bundled-font OFL texts are taken from
the trusted input source root, not from this kit's copies; their content can differ between the
official source and a Fork. The kit records the actual source identity and adaptation hashes but
confers no publisher identity, release eligibility or Fork CI provenance.
