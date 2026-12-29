#!/usr/bin/env python3
"""TEST-SIDE offline launcher for the `-I -S -B` fixture child.

The formal test entry (`test_form_gate._sealed`) starts THIS file with
`-I -S -B`. The FIRST statements replace socket/urllib entry points with
raising stubs BEFORE any in-repository module is imported, so the child
process does not rely on the parent's block being inherited. The child is
run with a minimal, credential-free environment (see test_form_gate).

The fixture entry is loaded from the SAME repository by an exact
`__file__`-anchored path (no cwd, PYTHONPATH, sitecustomize, copied
library or external sys.path injection). `-I -S -B` is preserved and all
product/form logic and assertions are unchanged; this launcher only adds
the import-time guard and executes the real `make_fixture.main`.
"""
from __future__ import annotations

import socket as _socket
import sys as _sys
import urllib.request as _urllib_request
from pathlib import Path as _Path


def _blocked(*a, **k):
    raise AssertionError("network access is not allowed")


class _Blocked:
    def __init__(self, *a, **k):
        raise AssertionError("network access is not allowed")

    def __call__(self, *a, **k):
        raise AssertionError("network access is not allowed")


# Import-time block in THIS final process, before any in-repo import.
_socket.socket = _Blocked
_socket.create_connection = _blocked
_socket.getaddrinfo = _blocked
_urllib_request.build_opener = _blocked
_urllib_request.urlopen = _blocked

_FIX = _Path(__file__).resolve().with_name("make_fixture.py")


def main() -> int:
    # Load the exact repository test-side adapter by path, then run its real
    # CLI parser/main. No product wrapping and no success substitution.
    import runpy
    _sys.argv[0] = str(_FIX)
    try:
        runpy.run_path(str(_FIX), run_name="__main__")
    except SystemExit as e:
        return int(e.code or 0)
    return 0


if __name__ == "__main__":
    _sys.exit(main())
