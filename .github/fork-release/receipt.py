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


def first_pass_evidence(inv: dict) -> dict:
    """Pure, deterministic evidence from a real first-pass inventory result.

    No inventory ID or outer SHA is invented here: those belong to the
    OFFLINE simulated 16th carrier only, recorded after its exclusive upload.
    This produces only the plan/sums bytes and their real SHA256 values, a
    29-row fingerprint set and the real parity raw-byte SHA, ready for an
    independent publisher to seal. It is NOT a write authorization.
    """
    if not isinstance(inv, dict):
        raise fr.Refuse("first-pass evidence needs a real inventory result")
    plan_bytes, sums = inv.get("plan_bytes"), inv.get("sums")
    if not isinstance(plan_bytes, bytes) or not isinstance(sums, bytes):
        raise fr.Refuse("first-pass result lacks real plan/sums bytes")
    plan = fr._json(plan_bytes.decode("utf-8"))
    rows = plan.get("assets")
    fps = canonical_fingerprints(inv["assets"])
    if not isinstance(rows, list) or len(rows) != 29 \
            or tuple(sorted(rows, key=lambda r: r["name"])) != fps:
        raise fr.Refuse("first-pass plan does not reproduce the 29 fingerprints")
    if sums != fr.sums_from_fingerprints(
            {n: hashlib.sha256(b).hexdigest()
             for n, b in inv["assets"].items() if n != fr.SHA256SUMS_NAME}):
        raise fr.Refuse("first-pass sums are not the reviewed 28-line matrix")
    return {"plan-bytes": plan_bytes, "sums-bytes": sums,
            "plan-sha256": _sha(plan_bytes), "sums-sha256": _sha(sums),
            "fingerprints": fps,
            "parity-sha256": inv["parity-sha256"]}


def seal_first_pass_carrier(evidence: dict, *, inventory_id: str,
                            inventory_outer_sha256: str) -> dict:
    """OFFLINE SIMULATION ONLY: record the 16th carrier's real immutable ID.

    `inventory_outer_sha256` must be the digest of a ZIP holding exactly the
    first-pass plan.json and SHA256SUMS.txt bytes. This is a local test-double
    record for independent sealing; it grants no write authority, approval or
    external trust. A real production carrier needs its own reviewed path.
    """
    fr._check_decimal(inventory_id)
    fr._check_sha256(inventory_outer_sha256)
    if not isinstance(evidence, dict) or "plan-bytes" not in evidence \
            or "sums-bytes" not in evidence:
        raise fr.Refuse("cannot seal a carrier without first-pass evidence")
    import io, zipfile
    if _sha(evidence["plan-bytes"]) != evidence["plan-sha256"] \
            or _sha(evidence["sums-bytes"]) != evidence["sums-sha256"]:
        raise fr.Refuse("first-pass evidence is not internally consistent")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in (("plan.json", evidence["plan-bytes"]),
                           ("SHA256SUMS.txt", evidence["sums-bytes"])):
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 20, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o100644 << 16
            zf.writestr(zi, data)
    blob = buf.getvalue()
    if _sha(blob) != inventory_outer_sha256:
        raise fr.Refuse("16th carrier bytes differ from the recorded outer SHA")
    return {"inventory-id": inventory_id,
            "inventory-outer-sha256": inventory_outer_sha256,
            "carrier-bytes": blob, "members": {"plan.json": evidence["plan-bytes"],
                                               "SHA256SUMS.txt": evidence["sums-bytes"]},
            "evidence": evidence}
