#!/usr/bin/env python3
"""Resolve ONE single-ID by-ARTIFACT download's outer archive, by bytes.

INTERNAL read-only step of the one reviewed rehearsal workflow. Upstream fact
(actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 = v8.0.2):
with exactly ONE artifact-ids value, `skip-decompress: true` writes the outer
archive into the ROOT of `path` under the Content-Disposition basename
(fallback `artifact`), which need NOT end in `.zip`.

So a `find -name '*.zip'` is not a reliable locator. This module requires the
directory to contain exactly ONE regular, non-symlink file, no subdirectories
or extra entries, and binds that file to the reviewed REST row by real size
and recomputed outer SHA256. The basename is NEVER used as identity. It prints
the absolute file path for the caller's `--web-outer`/`--lite-outer` argv.
Any missing, duplicate, nested, symlinked, expired, foreign-ownership or
byte-mismatched input refuses with a nonzero status and prints no path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import identity  # noqa: E402


def _refuse(reason: str):
    raise identity.Refuse("single outer: " + reason)


def resolve(download_dir: Path, row: dict, *, run_id: str, head: str) -> Path:
    if download_dir.is_symlink() or not download_dir.is_dir():
        _refuse("download-dir is not a real directory")
    entries = sorted(download_dir.iterdir())
    if any(e.is_symlink() for e in entries):
        _refuse("download-dir contains a symlink")
    files = [e for e in entries if e.is_file()]
    dirs = [e for e in entries if e.is_dir()]
    if dirs or len(files) != 1 or len(entries) != 1:
        _refuse("single-ID download is not exactly one regular file")
    p = files[0]
    blob = p.read_bytes()
    bare = str(row.get("digest", "")).removeprefix("sha256:")
    if not identity.SHA256_RE.fullmatch(bare) or row.get("expired") is not False \
            or not row.get("expires_at") or not isinstance(
                row.get("size_in_bytes"), int) or row["size_in_bytes"] <= 0:
        _refuse("REST row is not a real live artifact")
    if hashlib.sha256(blob).hexdigest() != bare \
            or len(blob) != row["size_in_bytes"]:
        _refuse("downloaded bytes differ from the REST digest/size")
    wr = row.get("workflow_run") or {}
    if (str(wr.get("id")), str(wr.get("repository_id")),
            str(wr.get("head_repository_id")), wr.get("head_sha")) != (
            run_id, identity.REPOSITORY_ID, identity.REPOSITORY_ID, head):
        _refuse("REST row is from another run, repo or commit")
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="resolve one single-ID outer archive")
    for k in ("dir", "row", "run-id", "head"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = ap.parse_args(argv)
    try:
        def no_dup(pairs):
            seen = set()
            for k, _ in pairs:
                if k in seen:
                    _refuse("duplicate key in REST row")
                seen.add(k)
            return dict(pairs)
        row = json.loads(Path(a.row).read_text(encoding="utf-8"),
                        object_pairs_hook=no_dup)
        if not isinstance(row, dict):
            _refuse("REST row is not an object")
        p = resolve(Path(a.dir), row, run_id=a.run_id, head=a.head)
    except (identity.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(str(p))
    return 0


if __name__ == "__main__":
    sys.exit(main())
