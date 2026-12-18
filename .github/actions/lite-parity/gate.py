#!/usr/bin/env python3
"""Non-executing standard-library entry point for the parity release gate.

`verify` is what a trusted release-side inventory can import/run on carrier
`parity.json` bytes: it uses only `identity.json_loads`, `report.*` and six
independently recomputed digests. It never runs a candidate script, Node, a
ZIP extractor of executable content or a WASM module.

`gate` is the producer-side composition used inside the read-only parity job.
It binds the reviewed identity, checks the real ABI-probe JSON (not merely its
exit code), checks the pinned consumer diagnostic, then writes the one
canonical `parity.json`. Any missing, skipped, unavailable, partial, forged or
mismatched input refuses with a nonzero status and writes no success report.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import identity
import rehearsal
import report

CONSUMER_COMMIT = identity.CONSUMER_COMMIT


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _json(path: str) -> dict:
    return identity.json_loads(_read(path).decode("utf-8"))


def _load_identity(path: str, mode: str = "production") -> dict:
    if path == "none":
        return {}
    values = _json(path)
    if mode == "production":
        return identity.parse_identity(values)
    if mode == "pr-rehearsal":
        return rehearsal.parse_identity(values)
    raise report.Refuse(f"unknown mode: {mode!r}")


def _check_probe(doc: dict, exit_code: str, web_sha256: str | None = None) -> None:
    """An exit-0 probe with failed JSON must still stop the release gate.

    The real fixed-consumer probe (`scripts/abi-probe.mjs`) writes one Web
    module record with `patchWebModule.ok` and `createWasmRuntime.ok`, plus
    `consumerHead`, `sha256`, `liteMarker` and `isLiteByConsumer`. Success is
    never inferred from the process exit code alone.
    """
    if exit_code != "0":
        raise report.Refuse(f"ABI probe exit {exit_code} is not zero")
    if not isinstance(doc, dict) or doc.get("schema") != 1:
        raise report.Refuse("ABI probe is not the reviewed JSON shape")
    if doc.get("consumerHead") != CONSUMER_COMMIT:
        raise report.Refuse("ABI probe is not from the pinned consumer commit")
    for field in ("patchWebModule", "createWasmRuntime"):
        rec = doc.get(field)
        if not isinstance(rec, dict) or rec.get("ok") is not True:
            raise report.Refuse(f"ABI probe {field} did not really identify the module")
    if doc.get("liteMarker") is not False or doc.get("isLiteByConsumer") is not False:
        raise report.Refuse("ABI probe did not classify the full Web as non-Lite")
    if not isinstance(doc.get("sha256"), str) or len(doc["sha256"]) != 64:
        raise report.Refuse("ABI probe does not bind the real Web module digest")
    if web_sha256 is not None and doc["sha256"] != web_sha256:
        raise report.Refuse("ABI probe is not from this run's restored Web module")
    if not isinstance(doc.get("bytes"), int) or doc["bytes"] <= 8:
        raise report.Refuse("ABI probe did not read a real Web module")


def cmd_verify_probe(args) -> None:
    _check_probe(_json(args.probe), args.probe_exit, args.web_sha256)
    print("ABI probe passed")


def cmd_verify(args) -> None:
    ident = _load_identity(args.identity, args.mode)
    doc = _json(args.report)
    recomputed = _json(args.digests)
    report.verify_release_fields(doc, ident)
    report.verify_cases(doc, ident)
    report.verify_digests(doc, recomputed)


def cmd_gate(args) -> None:
    # The ABI probe is a mandatory step of the real composition. A missing or
    # exit-0-but-failed probe cannot reach the report writer.
    if not args.probe:
        raise report.Refuse("gate requires the real ABI probe JSON")
    _check_probe(_json(args.probe), args.probe_exit, args.web_sha256)
    ident = _load_identity(args.identity, args.mode)
    if not ident:
        raise report.Refuse("gate requires the reviewed candidate identity")
    if not args.kit or not args.digests or not args.restore or not args.out:
        raise report.Refuse("gate requires a real kit result, digests, restore record and output")
    kit = _json(args.kit)
    digests = _json(args.digests)
    restore = _json(args.restore)
    if not isinstance(restore, dict) or "format" not in restore:
        raise report.Refuse("Web restore record is not a real ordered-parts success")
    web_restore = {
        "format": restore.get("format"),
        "parts": restore.get("parts"),
        "lite-marker": restore.get("lite-marker"),
        "wasm-sha256": restore.get("wasm-sha256"),
    }
    # The SAME report validation algorithm runs for both modes; only the
    # identity parser and the output document differ.
    doc = report.build_report(ident, digests, kit,
                              consumer_dist_sha256=args.consumer_dist_sha256,
                              web_restore=web_restore)
    if args.mode == "pr-rehearsal":
        out_doc = rehearsal.build_rehearsal(
            _json(args.identity),
            {"passed": True, "assertions": len(report.REQUIRED_ASSERTIONS),
             "cases": len(report.CASE_NAMES), "probe": "passed"}, digests)
        data = rehearsal.canonical_bytes(out_doc)
        if os.path.basename(args.out) != rehearsal.REHEARSAL_FILE:
            raise report.Refuse("rehearsal writes only rehearsal.json")
    else:
        if os.path.basename(args.out) != "parity.json":
            raise report.Refuse("production writes only parity.json")
        data = report.canonical_bytes(doc)
    # Only the one canonical result is written, after every check passed.
    tmp = args.out + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, args.out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print("parity gate passed")


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--report", required=True)
    v.add_argument("--identity", default="none")
    v.add_argument("--digests", required=True)
    v.add_argument("--mode", choices=("production", "pr-rehearsal"),
                   default="production")
    vp = sub.add_parser("verify-probe")
    vp.add_argument("--probe", required=True)
    vp.add_argument("--probe-exit", default="0")
    vp.add_argument("--web-sha256")
    g = sub.add_parser("gate")
    g.add_argument("--mode", choices=("production", "pr-rehearsal"),
                   default="production")
    g.add_argument("--probe")
    g.add_argument("--probe-exit", default="0")
    g.add_argument("--web-sha256")
    g.add_argument("--identity", default="none")
    g.add_argument("--kit")
    g.add_argument("--digests")
    g.add_argument("--restore")
    g.add_argument("--consumer-dist-sha256", default="")
    g.add_argument("--out")
    args = p.parse_args(argv)
    try:
        {"verify": cmd_verify, "verify-probe": cmd_verify_probe,
         "gate": cmd_gate}[args.cmd](args)
    except (identity.Refuse, report.Refuse, OSError, ValueError) as exc:
        print(f"parity gate refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
