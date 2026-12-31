#!/usr/bin/env python3
"""Offline verifier: bind a claimed record to the exact expected bytes.

Used by the probe's independent reader job AFTER a download by artifact ID.
It never fetches anything: the caller supplies the downloaded file. A missing,
unreadable, expired-substitute, wrong-shape or wrong-digest record is a hard
failure (exit 1), so an unreadable record can never be treated as first.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

SCHEMA = "pc26-lite-storage-probe-v1"


def verify(path: Path, *, batch: str, attempt: str, executor: str,
           state: str, digest: str) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("record is missing or a link")
    blob = path.read_bytes()
    if len(blob) > 4096:
        raise ValueError("record is too large")
    if hashlib.sha256(blob).hexdigest() != digest:
        raise ValueError("record digest differs from the uploader's digest")
    obj = json.loads(blob.decode("utf-8"))
    if not isinstance(obj, dict) or set(obj) != {
            "schema", "batch", "attempt", "executor", "state"}:
        raise ValueError("unexpected record shape")
    if obj["schema"] != SCHEMA:
        raise ValueError("unreviewed record schema")
    for key, want in (("batch", batch), ("attempt", attempt),
                      ("executor", executor), ("state", state)):
        if obj[key] != want:
            raise ValueError(f"record {key} differs from the approved round")
    return obj


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="offline synthetic record verifier")
    for name in ("batch", "attempt", "executor", "state", "digest", "record"):
        ap.add_argument("--" + name, required=True)
    args = ap.parse_args(argv)
    try:
        obj = verify(Path(args.record), batch=args.batch, attempt=args.attempt,
                     executor=args.executor, state=args.state, digest=args.digest)
    except (ValueError, OSError, UnicodeDecodeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps(obj, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
