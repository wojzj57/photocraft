#!/usr/bin/env python3
"""Synthetic record builder for the Lite #26 storage-only probe.

No network, no credentials, no GitHub API calls, no repository reads. It
writes one deterministic small JSON file into a caller-supplied directory and
prints its SHA256. The same bytes model, in order, the three states of a
create intent: NOT-SENT, UNKNOWN, CONFIRMED. This is an OFFLINE TEST DOUBLE
for the storage semantics, never proof of a real platform guarantee.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

SCHEMA = "pc26-lite-storage-probe-v1"
STATES = ("not-sent", "unknown", "confirmed")

# Decimals only: synthetic IDs, never real repository/artifact/run IDs.
def dec(value: str) -> str:
    if not value.isascii() or not value.isdecimal() or str(int(value)) != value:
        raise ValueError("not a canonical decimal: " + repr(value))
    return value


def record(batch: str, attempt: str, executor: str, state: str) -> bytes:
    if state not in STATES:
        raise ValueError("unknown state")
    obj = {
        "schema": SCHEMA,
        "batch": dec(batch),
        "attempt": dec(attempt),
        "executor": executor,
        "state": state,
    }
    if not executor.isascii() or not executor.replace("-", "").isalnum() or len(executor) > 32:
        raise ValueError("unsafe executor label")
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="offline synthetic storage record")
    ap.add_argument("--batch", required=True)
    ap.add_argument("--attempt", required=True)
    ap.add_argument("--executor", required=True)
    ap.add_argument("--state", required=True, choices=STATES)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    blob = record(args.batch, args.attempt, args.executor, args.state)
    p = Path(args.out)
    if p.is_symlink() or (p.exists() and not p.is_file()):
        raise SystemExit("unsafe output path")
    p.write_bytes(blob)
    print(hashlib.sha256(blob).hexdigest())
    return 0


if __name__ == "__main__":
    sys.exit(main())
