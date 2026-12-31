#!/usr/bin/env python3
"""Runnable offline API rehearsal: the same production logic, no real network.

The simulator is a separate injected transport (offline_simulator.py). It is
NOT the mock used to prove the adapter: `CallLog` records what the REAL
adapter constructed, tests assert against the independent endpoint table,
and the simulator rejects any request that is not a GET unless the rehearsal
explicitly supplies an offline authorization. No CLI argument here can create
a real `urllib_sender`, a real credential, or a real GitHub write request.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from dataclasses import dataclass
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

if "fork_release" in sys.modules:
    fr = sys.modules["fork_release"]
else:
    fr = SourceFileLoader("fork_release", str(Path(__file__).with_name("fork_release.py"))).load_module()
ga = SourceFileLoader("github_api", str(Path(__file__).with_name("github_api.py"))).load_module()
rc = SourceFileLoader("receipt", str(Path(__file__).with_name("receipt.py"))).load_module()
sim = SourceFileLoader("offline_simulator", str(Path(__file__).with_name("offline_simulator.py"))).load_module()


@dataclass(frozen=True)
class FileAttemptStore(ga.AttemptStore):
    """OFFLINE TEST DOUBLE ONLY: a separate process reads the file back.

    Its file lives in the rehearsal's temporary directory and is NEVER wired
    into a production `WriteTransport` as cross-attempt persistence.
    """
    path: Path = Path("unused")
    persistent: bool = True

    def _read(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def confirm(self, record):
        state = self._read()
        key = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        if key not in state:
            state[key] = {"record": {**record, "create-attempted": True},
                          "result": None}
            self.path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        return state[key]["record"]

    def complete(self, record, result):
        state = self._read()
        key = hashlib.sha256(json.dumps(
            {k: v for k, v in record.items() if k != "create-attempted"},
            sort_keys=True).encode()).hexdigest()
        if key not in state:
            raise ga.ApiRefuse("unconfirmed create attempt")
        state[key]["result"] = result
        self.path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")


def rehearsal(*, with_offline_authorization=False, fail=None,
              attempt_store_path=None, store=None, mismatch_parity_png=False,
              fixture=None, approval_gate=None, observer=None):
    """Return a compact, reproducible report of one offline rehearsal.

    ``fixture`` / ``approval_gate`` / ``observer`` are OFFLINE-ONLY hooks for
    the separately reviewed owner-batch integration.  ``fixture`` supplies an
    existing simulator ``Fixture`` so two independent executor instances can
    share the SAME simulated release/asset ledger; ``approval_gate`` is a
    callable invoked with the real plan, receipt, frozen upstream, view and
    dry-run result BEFORE any modifying request (its return value is carried
    into the report as ``approval-gate``); ``observer`` receives the real
    ``CallLog`` entries after the run.  None of them can reach the network:
    the same ``urllib_sender`` guard and the simulator's own write gate stay
    in force, and no CLI flag sets any of them.
    """
    f = fixture if fixture is not None else sim.Fixture(
        fail=fail or {}, mismatch_parity_png=mismatch_parity_png)
    if fail is not None and fail and fixture is not None:
        # Offline integration hook: a caller-supplied fixture may still take
        # additional failure labels for this one run; no workflow does this.
        f.fail = dict(f.fail, **fail)
    fail = f.fail
    # The test double lives outside the Fixture; no production path ever
    # constructs it. `attempt_store_path` is exercised only by offline tests.
    store = store or (FileAttemptStore(path=Path(attempt_store_path))
                      if attempt_store_path else None)
    # HARD GUARD: no rehearsal path may construct the real network sender.
    # Rather than trusting our own code, patch it out for the entire run.
    with patch.object(ga, "urllib_sender", side_effect=AssertionError(
            "urllib_sender must never be called in an offline rehearsal")):
        return _rehearsal(f, s=f.source(), fail=fail, store=store,
                          with_offline_authorization=with_offline_authorization,
                          mismatch_parity_png=mismatch_parity_png,
                          approval_gate=approval_gate, observer=observer)


def _rehearsal(f, *, s, fail, store=None, with_offline_authorization=False,
               mismatch_parity_png=False, approval_gate=None, observer=None):
    read = ga.Client(f.sender, credential=lambda: sim.READ_TOKEN, log=f.log,
                     label="offline-read")
    # The caller seals the FIRST independently verified upstream read-back
    # into an immutable record; no later GET can redefine it.
    frozen_upstream = fr.freeze_upstream(ga._upstream(read, s), s)
    if mismatch_parity_png:
        # Recompute the report bytes, carrier outer digest and the external
        # parity SHA from the ONE altered field; every other field stays equal.
        raw = json.dumps(f.parity).encode()
        blob = sim.zip_bytes({"parity.json": raw})
        aid = next(a["id"] for a in f.artifacts_meta if a["name"] == f.par_name)
        f.archive_bytes[aid] = blob
        for a in f.artifacts_meta:
            if a["id"] == aid:
                a["digest"] = "sha256:" + hashlib.sha256(blob).hexdigest()
                a["size_in_bytes"] = len(blob)
        f.parity_sha256 = hashlib.sha256(raw).hexdigest()
        s = fr.Source(**{**s.__dict__, "parity_sha256": f.parity_sha256})
    view = ga.read_view(read, s, trusted_record=f.trusted_record,
                        frozen_upstream=frozen_upstream)
    if view.read_errors:
        return {"offline": True, "network": False, "real-writes": 0,
                "outcome": "conflict", "read-errors": list(view.read_errors),
                "modifying-requests": len(f.log.modifying()),
                "calls": len(f.log.calls)}

    with tempfile.TemporaryDirectory(prefix="photocraft-rehearsal-") as td:
        workdir = Path(td)
        # Offline test double only; never cross-attempt production storage.
        if store is None:
            store = FileAttemptStore(path=workdir / "offline-attempts.json")
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance)
        # The SAME production logic over the same 15 real archive groups.
        first = fr.build_inventory(s, snap, f.archives(snap),
                                   parity_report=f.parity_copy(), workdir=workdir)
        plan_sha = hashlib.sha256(first["plan_bytes"]).hexdigest()
        s = fr.Source(**{**s.__dict__, "plan_sha256": plan_sha})
        f.set_inventory_receipt(first["plan_bytes"])
        s = fr.Source(**{**s.__dict__,
                         "inventory_outer_sha256": f.inventory_outer_sha256})
        snap = ga.build_snapshot(read, s, lite_outputs=f.lite_outputs,
                                 write_attempts=1, provenance=f.provenance)
        expected = first["assets"]
        receipt = f.receipt(s, expected)
        receipt.bind(s, expected)
        # Streaming handle path (B2): one archive at a time, no 4 GB in RAM.
        handles = ga.build_handles(read, snap, s, workdir=workdir)
        receipt_check = ga.verify_inventory_receipt(
            read, s, snap, workdir=workdir,
            expected_bytes=expected[fr.SHA256SUMS_NAME],
            trusted_parity=first["plan"]["parity"], handles=handles)
        streamed = tuple(sorted(({"name": n, "bytes": h.bytes, "sha256": h.sha256}
                                 for n, h in handles.items()), key=lambda x: x["name"]))
        if streamed != receipt.fingerprints:
            raise ga.ApiRefuse("streamed handles differ from the frozen receipt")

        plan = fr.draft_plan(s, snap, expected, view, receipt=receipt)
        dry = fr.apply_draft_plan(ga.ReadTransport(
            read, s, trusted_record=f.trusted_record,
            frozen_upstream=frozen_upstream),
                                  s, snap, expected, view, dry_run=True, receipt=receipt)
        result = {
            "offline": True, "network": False, "real-writes": 0,
            "source": {"tag": s.tag, "F": s.source_sha, "R": s.run_id,
                       "B": s.run_attempt},
            "calls": len(f.log.calls), "methods": f.log.methods(),
            "modifying-requests": len(f.log.modifying()),
            "read-errors": list(view.read_errors),
            "assets": len(expected), "plan": plan["outcome"],
            "writes-intended": len(plan["writes"]), "publish": plan["publish"],
            "dry-run": dry["dry_run"], "dry-writes": len(dry["executed"]),
            "inventory-id": s.inventory_id, "plan-sha256": s.plan_sha256,
            "inventory-carrier": receipt_check,
            "streamed-assets": len(handles),
            "streamed-matches-receipt": True,
        }
        # The independently reviewed owner-batch gate is checked with the REAL
        # plan, receipt, frozen upstream, view and dry-run result.  Its result
        # is REQUIRED before the first modifying request, and is carried into
        # the report; a missing or refused gate never authorises a write.
        if approval_gate is not None:
            result["approval-gate"] = approval_gate(
                plan=plan, receipt=receipt, frozen_upstream=frozen_upstream,
                view=view, dry=dry, source=s, expected=expected)
            gate = result["approval-gate"]
            if not isinstance(gate, dict) or gate.get("allowed") is not True:
                # Consume the gate's result explicitly: a truthy dict that is
                # not an explicit allow must NEVER authorise a write.
                result["offline-write-outcome"] = "approval-gate-refused"
                result["offline-executed"] = []
                result["offline-modifying-requests"] = len(f.log.modifying())
                return result
        if with_offline_authorization:
            auth = f.authorization(s)
            f.offline_write_enabled = True   # only the offline simulator's own gate
            wc = ga.Client(f.sender, credential=lambda: sim.WRITE_TOKEN, log=f.log,
                           label="offline-write")
            writer = ga.WriteTransport(read, wc, s, auth, expected, receipt,
                                       frozen_upstream=frozen_upstream)
            if store is not None:
                writer.set_attempt_store(store, offline_test_double=True)
            applied = fr.apply_draft_plan(writer, s, snap, expected, view,
                                          dry_run=False, receipt=receipt)
            result.update({"offline-write-outcome": applied["outcome"],
                           "offline-write-conflicts": applied["conflicts"],
                           "offline-executed": applied["executed"],
                           "offline-modifying-requests": len(f.log.modifying()),
                           "confirmed-draft-id": writer.draft_id,
                           "persist": writer.persist,
                           "final-assets": f.asset_count(),
                           "final-draft-id": applied.get("final-draft-id"),
                           "final-read-back": applied.get("final-assets")})
            # Identical replay, with the confirmed ID in the trusted record:
            # zero write intentions and zero new modifying requests.
            f.trusted_record["draft-id"] = writer.draft_id
            view2 = ga.read_view(read, s, trusted_record=f.trusted_record,
                                 frozen_upstream=frozen_upstream)
            replay = fr.draft_plan(s, snap, expected, view2, receipt=receipt)
            result["replay-writes"] = replay["writes"]
            result["replay-outcome"] = replay["outcome"]
            result["replay-modifying-requests"] = len(f.log.modifying())
        if observer is not None:
            observer(calls=tuple(f.log.calls), fixture=f, source=s,
                     receipt=receipt, result=result)
        return result


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="offline Fork API rehearsal (no network)")
    ap.add_argument("--offline-write-rehearsal", action="store_true",
                    help="exercise the authorized entry against the OFFLINE simulator only")
    ap.add_argument("--fail", default="", help="comma-separated offline failure labels")
    args = ap.parse_args(argv)
    fail = {x: "simulated " + x for x in args.fail.split(",") if x}
    try:
        report = rehearsal(with_offline_authorization=args.offline_write_rehearsal, fail=fail)
    except (fr.Refuse, ga.ApiRefuse, sim.OfflineRefuse) as e:
        print(json.dumps({"offline": True, "network": False, "real-writes": 0,
                          "refused": ga.redact(str(e))}, sort_keys=True))
        return 1
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
