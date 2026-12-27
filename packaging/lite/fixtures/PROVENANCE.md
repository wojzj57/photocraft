# Fixtures provenance (self-contained)

All content in this `fixtures/` directory is either original synthetic material made for the
local `lite-distribution-26` experiment, or a byte-identified derivative of an OFL-licensed font
that the audited PhotoCraft source itself ships. No business, user or third-party imagery, no
proprietary application, no system font, no network download and no old experiment binary was
used to make or validate the kit.

## Synthetic samples

`{blue,red,OLD,NEW,shadow,bevel,adjustments}.psd` are original synthetic PSD samples generated
for this experiment. Their matching `.png` files are **static regression references**: they were
produced by an independent same-version v1 binding over the same source crates and checked
against decoded RGBA, input hashes, text bounds, font families and error strings. They are not a
claim that a same-commit full-Web comparison ran, and are never regenerated or learned at build
time. The seven-sample byte/RGBA check is an automatic regression; the independent full-Web and
real-consumer acceptance belongs to a separate run.

License for the synthetic samples and the exact fixture hashes: MIT OR Apache-2.0, same as this
repository's code. The complete list of SHA-256 values is `fixtures/SHA256SUMS`, which the kit
verifies at startup. Relative paths and LF line endings are fixed; do not convert line endings or
substitute files.

## Non-builtin font probe

`PCLite-Isolated.ttf` is a minimal derivative of the source's `assets/fonts/JetBrainsMono-Regular.ttf`
(OFL-1.1, see the licence text shipped from the input root in the product ZIP as
`licenses/OFL-JetBrainsMono.txt`). Only two `name` table records were changed, in place and with
equal byte length, to rename the family from `JetBrains Mono` to `LiteProbe X   `; the `name`
table checksum was recomputed. No glyph, metric, cmap or outline data was changed. Its purpose is
to make the Engine v1 font-isolation assertion meaningful: a built-in family name would be present
on both Engines and could not distinguish isolation from global state. The kit registers it on one
Engine, asserts the other Engine cannot see the family, re-checks after an ordinary import error
and after a successful import on the second Engine, and records the file's SHA-256 in
`fixtures/SHA256SUMS`.

## Attribution and clean-room boundary

The kit's own code (`src/`, `binding/lite.rs`, `binding/io-adapter.json`, `binding/build.rs`,
`*.mjs`) is original to this repository (MIT OR Apache-2.0); `binding/lite.rs` is the same Engine
v1 binding that was previously the temporary `crates/io/src/lite.rs`, and `io-adapter.json` holds
only the exact anchors and small helper extraction shared by the audited source's
`crates/io/src/lib.rs`. The product ZIP's `LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`,
`ATTRIBUTION.md` and the two OFL texts are read from the **input source root** and
`assets/fonts/`, never from the kit's copies. The kit's own licence copies, `NOTICE` and
`ATTRIBUTION.md` cover the tool itself. No other company's code, assets or wording was copied.
