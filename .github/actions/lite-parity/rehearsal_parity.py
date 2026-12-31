#!/usr/bin/env python3
"""Read-only rehearsal-bound parity.json producer (NO production change).

The production `.github/actions/lite-parity` composite requires a version TAG
(`identity.parse_identity`: head-branch == "v" + V) and a `pull_request`
specialized rehearsal entry that writes only `rehearsal.json`. The explicit
no-publish platform rehearsal R is a **branch push**, so neither mode can
produce the 15th internal `fork-parity-<R>-1` carrier bound to R's artifacts.

This module adds NO new permission, public API, write path or production
behaviour: it reuses the EXISTING pure `report.build_report` /
`verify_release_fields` / `verify_cases` / `verify_digests` contract with an
explicitly LABELLED read-only rehearsal identity. Its inputs are:
  * `--identity`  : reviewed R identity JSON (V/F/Y/R/B, two immutable
                     artifact IDs and two outer SHA256 digests), built by the
                     caller from the SAME-run REST metadata rows;
  * `--kit`       : the real pinned-consumer seven-case diagnostic result,
                     already produced by the reviewed `.github/actions/
                     lite-parity/parity.mjs` in this same read-only job;
  * `--digests`   : the six independently recomputed SHA256 values of the
                     real Web/Lite outer archives, product ZIPs and modules;
  * `--restore`   : the bounded ordered-parts Web restoration record;
  * `--consumer-dist-sha256` : the reviewed built consumer dist digest;
  * `--out`       : fresh file where parity.json is written ONLY on full pass.

No network, no credentials, no ZIP extraction of executable content, no
WASM/Node execution: every verification is the reviewed pure Python contract.
A missing, foreign, duplicated, tampered, expired, cross-run or incomplete
input is a controlled `report.Refuse` (nonzero exit), never a success report.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import identity  # noqa: E402  (reviewed JSON parser / Refuse)
import report  # noqa: E402  (the existing reviewed pure contract)


SCOPE = "read-only-rehearsal-parity-v1"


def _refuse(reason: str):
    raise report.Refuse("rehearsal parity: " + reason)


def _read_json(path: Path) -> dict:
    try:
        obj = identity.json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, identity.Refuse):
        _refuse("input is unreadable: " + path.name)
    if not isinstance(obj, dict):
        _refuse("input is not an object: " + path.name)
    return obj


def compose(*, identity: Path, kit_path: Path, digests_path: Path,
            restore_path: Path, consumer_dist_sha256: str, out: Path) -> dict:
    """Bind the reviewed R identity to the real consumer diagnostic."""
    ident = _read_json(identity)
    kit = _read_json(kit_path)
    digests = _read_json(digests_path)
    restore = _read_json(restore_path)
    # The identity MUST carry the exact fields report.build_report consumes.
    for k in ("version", "head", "tree", "run-id", "run-attempt",
              "web-artifact-id", "lite-artifact-id",
              "web-artifact-sha256", "lite-artifact-sha256"):
        if k not in ident:
            _refuse("identity has no " + k)
    if ident.get("scope") not in (None, SCOPE):
        _refuse("identity declares an unknown scope")
    if ident["run-attempt"] != "1":
        _refuse("only the reviewed first attempt B=1 is in scope")
    if ident["web-artifact-id"] == ident["lite-artifact-id"]:
        _refuse("Web and Lite immutable IDs must be distinct")
    # The caller-owned REST binding is checked BEFORE the pure report contract.
    for k in report.SHA256_KEYS:
        if k not in digests:
            _refuse("digest set has no " + k)
    doc = report.build_report(ident, digests, kit,
                              consumer_dist_sha256=consumer_dist_sha256,
                              web_restore=restore)
    # Independent re-verification on the produced bytes, never self-reported.
    report.verify_release_fields(doc, ident)
    report.verify_cases(doc, ident)
    report.verify_digests(doc, digests)
    canonical = report.canonical_bytes(doc)
    if out.exists() or out.is_symlink():
        _refuse("report-out already contains a success report")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as f:
        f.write(canonical)
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="read-only rehearsal parity producer")
    for k in ("identity", "kit", "digests", "restore",
              "consumer-dist-sha256", "out"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = ap.parse_args(argv)
    try:
        doc = compose(identity=Path(a.identity), kit_path=Path(a.kit),
                      digests_path=Path(a.digests),
                      restore_path=Path(a.restore),
                      consumer_dist_sha256=a.consumer_dist_sha256,
                      out=Path(a.out))
    except (report.Refuse, OSError, ValueError, TypeError, KeyError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"scope": SCOPE, "passed": doc["passed"],
                      "cases": len(doc["cases"]),
                      "assertions": len(doc["assertions"])}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
