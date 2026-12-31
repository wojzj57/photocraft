#!/usr/bin/env python3
"""Offline SHA256 of a downloaded record (stdout only).

The probe uses this to compare `actions/download-artifact`'s bytes against the
`artifact-digest` output of the winning upload step. No network, no API.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(description="offline SHA256 of one file")
    ap.add_argument("path")
    p = Path(ap.parse_args().path)
    if p.is_symlink() or not p.is_file():
        raise SystemExit("downloaded record is missing or a link")
    blob = p.read_bytes()
    if len(blob) > 4096:
        raise SystemExit("downloaded record is too large")
    print(hashlib.sha256(blob).hexdigest())


if __name__ == "__main__":
    main()
