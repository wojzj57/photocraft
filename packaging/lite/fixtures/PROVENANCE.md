# Lite verification fixtures — provenance

These are **test fixtures only**; none is shipped in the Lite ZIP. `cargo xtask lite`'s Node
verification host reads them from `packaging/lite/fixtures/` in this checkout (or from
`--samples`), so a clean environment needs no preview, old artifact or external local path.

| Files | Author | Source | Licence |
| --- | --- | --- | --- |
| `blue.psd`, `red.psd`, `OLD.psd`, `NEW.psd`, `shadow.psd`, `bevel.psd`, `adjustments.psd` | PhotoCraft contributors | Original synthetic PSD samples generated for the local lite-distribution-26 experiment; no business, user or third-party imagery and no proprietary app was used. Introduced here from that same task's own evidence directory (`D:/PhotoCraft/candidate-evidence/lite-distribution-26/baseline/inputs/`). | MIT OR Apache-2.0 |
| `blue.png`, `red.png`, `OLD.png`, `NEW.png`, `shadow.png`, `bevel.png`, `adjustments.png` | PhotoCraft contributors | Flat PNGs produced by the **same-version independent behaviour baseline** in this task (`baseline/logs/REPORT.md`, `baseline/json/baseline-results.json`, `baseline/png/*.baseline.png`), by rendering the above PSDs through this worktree's `photocraft-io` v1 binding. They agree byte-for-byte with the same-version full Web reference records (`baseline/json/reference-comparison.json`) and are not old preview artifacts. | MIT OR Apache-2.0 |

Exact SHA-256 values are recorded in `baseline/logs/fixture-sha256.txt`, in
`baseline/json/baseline-results.json`, and again at verification time in
`dist/lite/verification.json` (`verification.samples`). Fonts used for registration checks
come from this checkout's `assets/fonts/` (Inter and JetBrains Mono, SIL OFL 1.1; see
`ATTRIBUTION.md` and the licence files in that directory). No system font, external download or
network access is involved.
