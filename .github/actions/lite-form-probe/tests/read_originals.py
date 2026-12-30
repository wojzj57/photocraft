#!/usr/bin/env python3
"""The ONE formal read step for T0 preview and T1 confirmation (no release).

Both dispatch entries call THIS module with their own job-private --dir.
It constructs the SAME reviewed read-only caller (`form_source.read_batch`)
on the real `ga.urllib_sender` / `ga.Client(READ_ENDPOINTS)` and writes the
verified `BatchOriginal.object()` as `originals.json` plus the SAME
`history` record set as `history.json`. There is NO hand-filled JSON, NO
test-ready flag, NO fixture fallback, NO `source.json` test premise, and NO
stub of any production verification function.

The GET transport is ALWAYS `ga.urllib_sender` (the real sender). Offline
rehearsal substitutes ONLY at the test-side transport boundary by injecting
a LOCAL TEST SUBSTITUTE for `ga.urllib_sender` in the harness process; the
workflow cannot choose a test sender and no CLI flag selects one.

The caller facts (`source`, `lite_outputs`, `frozen_upstream`, `receipt`) are
NOT form inputs: they are recovered HERE from the same run's already
verified artifacts and existing reviewed outputs, and cross-checked by
`form_source._caller_facts`. If any cannot be reliably recovered, the entry
stops with a controlled refusal; nothing is invented or defaulted.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
FROZEN = REPO_ROOT / ".github/fork-release"
PROBE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FROZEN))
sys.path.insert(0, str(PROBE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fork_release as fr          # noqa: E402
import github_api as ga            # noqa: E402
import form_source as fs           # noqa: E402
import form_producer as fp         # noqa: E402
import form_rehearsal as fre       # noqa: E402
import rehearsal_readback as rr    # noqa: E402
from source_contract import Refuse  # noqa: E402


_WORKDIR = None


def _refuse(reason: str):
    raise Refuse("reviewed originals: " + reason)


def build_client():
    """The ONE reviewed real GET transport; test side injects a substitute."""
    token = os.environ.pop("FORM_READ_TOKEN", "")
    if not token.strip():
        _refuse("missing read-only job identity")
    return ga.ActionsReader(ga.urllib_sender, credential=lambda: token, label="read-only-get")


def caller_facts(client, *, build_id: str, build_attempt: str):
    """Recover the reviewed caller facts from the SAME run's verified bytes.

    The BUILD-TIME internal evidence record is produced HERE by
    `form_producer.build_callers` from the reviewed caller identity
    (`github.repository`/actor and the exact build run/attempt from the
    workflow's sealed inputs) - NEVER from the confirmation run's checkout,
    `github.ref` (main), a form input, a log, a same-name first item or a
    hand-typed digest. `form_producer.recover_callers` then fetches the
    first-pass inventory/Lite/parity carriers by immutable ID through the
    same restricted GET surface, READS V/F/Y from the verified carrier
    plan.json, reconstructs the frozen Source, Lite outputs, FrozenUpstream
    and Receipt with EXISTING reviewed constructors, and cross-checks every
    field against the run read-back. No verification function is stubbed.
    """
    env = os.environ
    keys = ("GH_REPOSITORY", "GH_RUN_ID", "GH_RUN_ATTEMPT",
            "GH_ACTOR", "GH_ACTOR_ID")
    if any(not env.get(k) for k in keys):
        _refuse("reviewed caller context is incomplete")
    # INTERNAL adapter dispatch on the REAL build-run GET identity, never a
    # CLI flag, a test switch or a fallback. The one reviewed branch-push
    # rehearsal R is routed to its OWN strict read-only chain; the production
    # replay adapter keeps its workflow_dispatch / "v"+V tag strictness and
    # is used only for the production-shape caller. There is NO either/or
    # relaxation and NO retry through the other path after a failure.
    run = client.get(f"{ga.REPO}/actions/runs/{build_id}", "entry-run-identity")
    is_rehearsal = (
        isinstance(run, dict)
        and str(run.get("event", "")) == rr.EVENT
        and str(run.get("path", "")) == rr.WORKFLOW_PATH
        and str(run.get("name", "")) == rr.WORKFLOW_NAME
        and str(run.get("workflow_id", "")) == rr.WORKFLOW_ID
        and str(run.get("head_branch", "")) == rr.HEAD_BRANCH
        and str(run.get("id", "")) == build_id)
    if isinstance(run, dict) and run.get("name") == fr.TAG_WORKFLOW:
        import tag_inventory
        if (env["GH_RUN_ID"], env["GH_RUN_ATTEMPT"], env.get("GH_REPOSITORY_ID"),
                env["GH_REPOSITORY"], env["GH_ACTOR"], env["GH_ACTOR_ID"]) != (
                build_id, build_attempt, fr.REPOSITORY_ID, fr.REPOSITORY, fr.ACTOR, fr.ACTOR_ID):
            _refuse("tag form context differs from the requested run")
        return tag_inventory.read_completed(
            client, run, build_id, build_attempt, _WORKDIR), True
    internal = fp.build_callers(
        caller=env["GH_REPOSITORY"],
        run_id=env["GH_RUN_ID"], run_attempt=env["GH_RUN_ATTEMPT"],
        actor=env["GH_ACTOR"], actor_id=env["GH_ACTOR_ID"],
        task_label=fp.REHEARSAL_TASK_LABEL)
    if is_rehearsal:
        return fre.read_rehearsal(
            client, build_id=build_id, build_attempt=build_attempt,
            caller=env["GH_REPOSITORY"], ref=rr.REHEARSAL_REF,
            task_label=fr.REHEARSAL_JOB_SET.label, workdir=_WORKDIR), True
    # This READ-ONLY rehearsal needs NO ga.WriteAuthorization config: the
    # producer derives an explicitly labelled read-only validation bound from
    # verified carrier bytes. The external reviewed write config governs ONLY
    # the write side, which this entry never invokes.
    return fp.recover_callers(client, build_id=build_id,
                              build_attempt=build_attempt,
                              internal=internal,
                              workdir=_WORKDIR), False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="produce the reviewed batch originals")
    for k in ("build_id", "build_attempt", "dir", "output"):
        ap.add_argument("--" + k.replace("_", "-"), dest=k, required=True)
    a = ap.parse_args(argv)
    d = Path(a.dir)
    if d.is_symlink() or not d.is_dir():
        _refuse("job-private originals directory is missing")
    try:
        client = build_client()
        global _WORKDIR
        _WORKDIR = d
        facts, already_verified = caller_facts(
            client, build_id=a.build_id, build_attempt=a.build_attempt)
        # The SAME formal read entry as T0/T1; no test flags, no stubs.
        # Both live readers return verified originals. The previous four-job
        # layout remains confined to its existing read_batch adapter.
        batch = facts if already_verified else fs.read_batch(client, **facts)
        o = batch.object()
        (d / "originals.json").write_text(
            json.dumps(o, sort_keys=True), encoding="utf-8")
        (d / "history.json").write_text(
            json.dumps([dict(r) for r in o["history"]], sort_keys=True),
            encoding="utf-8")
    except (Refuse, fr.Refuse, ga.ApiRefuse, OSError, ValueError, TypeError,
            KeyError) as e:
        print("refused: " + str(e), file=sys.stderr)
        return 1
    with open(a.output, "a", encoding="utf-8") as f:
        f.write("evidence_dir=" + str(d) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
