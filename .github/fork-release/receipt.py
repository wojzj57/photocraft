#!/usr/bin/env python3
"""Fork-side first-production receipt: the frozen 29-asset fingerprint set.

A1 / B3 / B5: the writer may only apply intent for bytes whose 29 fingerprints
were produced by `build_inventory` from the first-production inventory and
bound to the externally reviewed plan SHA, sums SHA, inventory ID and outer
SHA. This is a Fork integration-side record; portable Lite packaging does not
depend on it. No `enabled`/`test`/`dry-run` switch lives here.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from dataclasses import dataclass
from pathlib import Path
import sys

# Share the one `fork_release` module object so `Refuse` is a single class
# across the logic, adapter, simulator, receipt and tests (no duplicate class
# identities when several SourceFileLoaders are used in one process).
if "fork_release" in sys.modules:
    fr = sys.modules["fork_release"]
else:
    _spec = importlib.util.spec_from_file_location(
        "fork_release", Path(__file__).with_name("fork_release.py"))
    fr = importlib.util.module_from_spec(_spec)
    sys.modules["fork_release"] = fr
    _spec.loader.exec_module(fr)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def canonical_fingerprints(expected: dict) -> tuple:
    """The SAME canonical 29-fingerprint view as the streaming adapter."""
    return fr.asset_fingerprints(expected)


@dataclass(frozen=True)
class Receipt:
    """Externally reviewed handoff; never self-reported by the candidate."""
    version: str
    run_id: str
    run_attempt: str
    inventory_id: str
    inventory_outer_sha256: str
    plan_sha256: str
    sums_sha256: str
    parity_sha256: str
    fingerprints: tuple

    def bind(self, s, expected: dict) -> None:
        """Bind the 29 bytes, the plan SHA and the inventory identity together."""
        if (s.version, s.run_id, s.run_attempt) != (self.version, self.run_id, self.run_attempt):
            raise fr.Refuse("receipt is for a different V/R/B")
        fr._check_sha256(self.plan_sha256)
        if self.plan_sha256 == "0" * 64:
            raise fr.Refuse("all-zero plan SHA cannot be a trusted receipt")
        if (s.inventory_id, s.inventory_outer_sha256, s.plan_sha256,
                s.sums_sha256, s.parity_sha256) != (
                self.inventory_id, self.inventory_outer_sha256, self.plan_sha256,
                self.sums_sha256, self.parity_sha256):
            raise fr.Refuse("Source fingerprints differ from the trusted receipt")
        fps = canonical_fingerprints(expected)
        if _sha(json.dumps(fps, sort_keys=True, separators=(",", ":")).encode()) \
                != _sha(json.dumps(tuple(sorted(self.fingerprints, key=lambda x: x["name"])),
                                   sort_keys=True, separators=(",", ":")).encode()):
            raise fr.Refuse("asset bytes differ from the first-production inventory")
        rows = {r["name"]: r["sha256"] for r in fps if r["name"] != fr.SHA256SUMS_NAME}
        sums_row = next(r for r in fps if r["name"] == fr.SHA256SUMS_NAME)
        if _sha(fr.sums_from_fingerprints(rows)) != sums_row["sha256"] \
                or sums_row["sha256"] != self.sums_sha256:
            raise fr.Refuse("global sums do not match the trusted receipt")


def receipt_from_inventory(s, inv: dict) -> Receipt:
    """Make the receipt from a first-pass `build_inventory` result only.

    `plan_sha256` names the SHA256 of the carrier's real `plan.json` bytes;
    those bytes must reproduce the same canonical 29 fingerprint rows.
    """
    fps = canonical_fingerprints(inv["assets"])
    if s.plan_sha256 is None or s.plan_sha256 == "0" * 64 \
            or s.plan_sha256 != _sha(inv["plan_bytes"]):
        raise fr.Refuse("no externally reviewed plan SHA for a receipt")
    fr._check_sha256(s.plan_sha256)
    carrier = fr._json(inv["plan_bytes"].decode("utf-8"))
    rows = carrier.get("assets")
    if not isinstance(rows, list) or len(rows) != len(fr.expected_asset_names(s.version)) \
            or len(rows) != 29 \
            or tuple(sorted(rows, key=lambda x: x["name"])) != fps:
        raise fr.Refuse("carrier plan.json does not reproduce the receipt")
    return Receipt(s.version, s.run_id, s.run_attempt, s.inventory_id,
                   s.inventory_outer_sha256, s.plan_sha256, s.sums_sha256,
                   s.parity_sha256, fps)
