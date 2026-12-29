#!/usr/bin/env python3
"""Read-only preview producer (r6) — T0 display and T1 re-seal.

NO network, NO credentials, NO writes outside caller-supplied temp/output,
NO execution of downloaded content, NO fixed sample / fixture fallback.
Both modes seal from the SAME reviewed-originals directory via
`form_entry.seal_from_originals`; if originals are absent the preview
does NOT display a usable confirmation code (nonzero exit).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from form_check import display  # noqa: E402
from form_entry import seal_from_originals  # noqa: E402
from source_contract import Refuse  # noqa: E402

PHRASE = "I CONFIRM THIS BATCH"


def main() -> int:
    ap = argparse.ArgumentParser(description="seal and show the real preview")
    ap.add_argument("--build-id", required=True)
    ap.add_argument("--build-attempt", required=True)
    ap.add_argument("--mode", required=True, choices=("preview", "confirm"))
    ap.add_argument("--originals-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    if a.build_attempt != "1" or not a.build_id.isdecimal() \
            or str(int(a.build_id)) != a.build_id:
        raise SystemExit("build id/attempt is not a canonical first build")
    try:
        built = seal_from_originals(Path(a.originals_dir))
    except (Refuse, ValueError, TypeError, OSError, KeyError) as e:
        raise SystemExit("refused: " + str(e)) from None
    unverified_history = built["originals"]["history_complete"] is False
    p = built["preview"]
    if p.build_id != a.build_id:
        raise SystemExit("preview is not bound to this build id")
    text = ("pc26-lite-form-v6 read-only preview (" + a.mode + " mode)\n"
            + "mode=" + a.mode + "\nbuild-run-id=" + p.build_id
            + "\nbuild-attempt=1\nH(preview)=" + p.preview_digest
            + "\nnote=" + p.note + "\nphrase=" + PHRASE
            + "\nconfirmation-id-will-be-chosen-by-you\n"
            + ("In preview mode nothing is confirmed.\n"
               if a.mode == "preview" else
               "Re-sealed the same trusted build for verification.\n")
            + ("history=UNVERIFIED: "
               + built["originals"]["history_unavailable"]
               + "\nThis is a READ-ONLY checklist; no write, draft, "
                 "approval or release authorization is granted.\n"
               if unverified_history else "")
            + "\n=== reviewed manifest ===\n" + display(p) + "\n")
    Path(a.out).write_text(text, encoding="utf-8")
    with open(a.output, "a", encoding="utf-8") as f:
        f.write("ready=yes\n")
        f.write("preview_digest=" + p.preview_digest + "\n")
        f.write("note=" + p.note + "\n")
        f.write("build_run_id=" + p.build_id + "\n")
        f.write("evidence_digest=" + p.evidence_digest + "\n")
        f.write("receipt_digest=" + p.receipt_digest + "\n")
        f.write("source_sha=" + p.source_sha + "\n")
        f.write("tree_sha=" + p.tree_sha + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
