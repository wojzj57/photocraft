#!/usr/bin/env python3
"""Verify a COMPLETE paged `gh api` response before format conversion.

INTERNAL read-only step of the one reviewed rehearsal workflow. The caller
runs `gh api "...?per_page=100&page=N" --paginate --slurp` for artifacts and
attempt jobs; this module receives the slurped array of page objects and
refuses UNLESS every page declares `total_count`, the declared total is
CONSISTENT across pages, the concatenated `artifacts`/`jobs` length equals
that total, no page exceeds PER_PAGE, and the last page is short/absent as
REST requires. It then writes the flat array for the downstream binder.
No network, token, credential, write permission or publish path: an
incomplete or inconsistent list is a controlled nonzero refusal, never a
"15 carriers" or "20 jobs" success by truncation.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr  # noqa: E402
import github_api as ga  # noqa: E402

PER_PAGE = 100


def _refuse(reason: str):
    raise ga.ApiRefuse("rehearsal pages: " + reason)


def flatten(pages: list, key: str) -> list:
    if not isinstance(pages, list) or not pages:
        _refuse("no paged REST responses")
    total, collected, seen_last = None, [], False
    for i, page in enumerate(pages):
        if not isinstance(page, dict):
            _refuse("paged response is not an object")
        tc = page.get("total_count")
        if not isinstance(tc, int) or isinstance(tc, bool) or tc < 0:
            _refuse("paged response has no real total_count")
        if total is None:
            total = tc
        elif tc != total:
            _refuse("paged total_count changed between pages")
        items = page.get(key)
        if not isinstance(items, list):
            _refuse("paged response has no " + key + " array")
        if len(items) > PER_PAGE:
            _refuse("a page exceeds the reviewed per_page bound")
        if seen_last:
            _refuse("extra page after the last short page")
        if len(items) < PER_PAGE:
            seen_last = True
        collected.extend(items)
    if total is None or len(collected) != total:
        _refuse("paged list length differs from total_count")
    return collected


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="verify complete gh api paging")
    ap.add_argument("--slurped", required=True)
    ap.add_argument("--key", choices=("artifacts", "jobs"), required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        def no_dup(pairs):
            seen = set()
            for k, _ in pairs:
                if k in seen:
                    _refuse("duplicate key in REST response")
                seen.add(k)
            return dict(pairs)
        pages = json.loads(Path(a.slurped).read_text(encoding="utf-8"),
                         object_pairs_hook=no_dup)
        items = flatten(pages, a.key)
        out = Path(a.out)
        if out.exists() or out.is_symlink():
            _refuse("output already exists")
        out.write_text(json.dumps(items, sort_keys=True), encoding="utf-8")
    except (ga.ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    print(json.dumps({"key": a.key, "count": len(items)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
