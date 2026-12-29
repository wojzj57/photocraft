#!/usr/bin/env python3
"""Strict local binder for the reviewed v8.0.2 by-ID multi-download layout.

INTERNAL read-only step of the one reviewed rehearsal workflow. Upstream fact
(actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 = v8.0.2,
src/download-artifact.ts:94-182, dist/index.js:126610-126660,129618-129620):
with `artifact-ids` finding MORE THAN ONE artifact and merge-multiple=false,
each outer archive is at `<download-dir>/<artifact.name>/<basename-from-
Content-Disposition>`; the basename is decoded from the response header and
falls back to `artifact`, so it is NOT a fixed `<id>.zip` or `<name>.zip`.
Only exactly one found artifact (or merge-multiple=true) lands in the root.

This module therefore walks ONE reviewed directory per exact artifact name,
requires exactly one regular non-symlink file in it, and binds that file to
its EXACT same-run REST row by immutable ID, real size, outer SHA256 and
workflow_run ownership. The file NAME never serves as identity. It copies
into a fresh --out-dir under the immutable ID for the downstream byte
checks. It refuses duplicate names/IDs, extra or missing directories, extra
or missing files, nested paths, symlinks, wrong bytes or expired rows. No
network, token, credential, write permission, production task or publish
path; never a same-name-first item.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal carriers: " + reason)


def bind(rows: list, download_dir: Path, out_dir: Path) -> dict:
    if not isinstance(rows, list) or len(rows) != 15:
        _refuse("REST metadata is not exactly 15 carriers")
    ids = [str(r.get("id")) for r in rows]
    names = [r.get("name") for r in rows]
    if len(set(ids)) != 15 or len(set(names)) != 15 \
            or any(not isinstance(n, str) or not n or "/" in n for n in names):
        _refuse("carrier IDs or names are not distinct and safe")
    if out_dir.exists() or out_dir.is_symlink():
        _refuse("out-dir must be fresh")
    # The reviewed action creates exactly one named subdirectory per artifact
    # for a >1 by-ID download; nothing else may be present.
    if download_dir.is_symlink() or not download_dir.is_dir():
        _refuse("download-dir is not a real directory")
    entries = sorted(download_dir.iterdir())
    if any(e.is_symlink() for e in entries):
        _refuse("download-dir contains a symlink")
    dirs = [e for e in entries if e.is_dir()]
    root_files = [e for e in entries if e.is_file()]
    if root_files or len(dirs) != 15:
        _refuse("download-dir is not exactly 15 named artifact directories")
    if {d.name for d in dirs} != set(names):
        _refuse("download directory names are not the reviewed artifact names")
    if len({d.name for d in dirs}) != 15:
        _refuse("download directory names are not unique")
    out_dir.mkdir(parents=True)
    mapping = {}
    for r in rows:
        bare = str(r.get("digest", "")).removeprefix("sha256:")
        aid, name = str(r["id"]), r["name"]
        if not fr.DECIMAL_RE.fullmatch(aid) or not fr.SHA256_RE.fullmatch(bare) \
                or r.get("expired") is not False:
            _refuse("carrier REST row is not a real live artifact")
        # workflow_run ownership is fully checked by rehearsal_originals.build
        # against this exact R; no name or basename is used as identity here.
        d = download_dir / name
        inside = sorted(d.iterdir())
        if any(p.is_symlink() for p in inside):
            _refuse("artifact directory contains a symlink: " + name)
        files = [p for p in inside if p.is_file()]
        subdirs = [p for p in inside if p.is_dir()]
        if subdirs or len(files) != 1:
            _refuse("artifact directory is not exactly one regular file: " + name)
        p = files[0]
        blob = p.read_bytes()
        got = hashlib.sha256(blob).hexdigest()
        if got != bare or len(blob) != r["size_in_bytes"]:
            _refuse("downloaded bytes differ from the REST digest/size: " + name)
        dest = out_dir / (aid + ".zip")
        with dest.open("xb") as f:
            f.write(blob)
        mapping[aid] = name
    return mapping


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="strict local carrier binder")
    for k in ("rows", "download-dir", "out-dir"):
        ap.add_argument("--" + k, dest=k.replace("-", "_"), required=True)
    a = ap.parse_args(argv)
    try:
        def no_dup(pairs):
            seen = set()
            for k, _ in pairs:
                if k in seen:
                    _refuse("duplicate key in REST rows")
                seen.add(k)
            return dict(pairs)
        rows = json.loads(Path(a.rows).read_text(encoding="utf-8"),
                         object_pairs_hook=no_dup)
        m = bind(rows, Path(a.download_dir), Path(a.out_dir))
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"carriers": len(m)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
