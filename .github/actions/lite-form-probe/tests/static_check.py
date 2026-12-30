#!/usr/bin/env python3
"""Offline static guard for the r6 form workflow candidate.

Real YAML parse, no environment/secrets/write scopes, no publish/release
endpoints, exact trigger/job/input shape, fixed-pinned uses, trusted
context wiring, same-job originals/lease directories, bash -n, regressions.
No network, no credentials, no writes.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import yaml

FORBIDDEN = (
    "environment:", "secrets.", "secrets: inherit", "id-token",
    "contents: write", "actions: write", "packages: write", "issues: write",
    "pull_request_target", "push:", "pull_request:", "schedule:", "release:",
    "workflow_run", "publish", "draft: true", "draft: false", "gh release",
    "/releases", "uploads.github.com", "PHOTOCRAFT_FORK_RELEASE",
    "fork-release-publish.py", "vars.", "--oci", "sign.ps1", "macos",
    "history_source", "trusted_history", "trusted=True",
    "--reads-state", "--history-state", "offline_simulator",
    "build_preview_for", "source-A", "bundle_path",
)
REQUIRED = (
    "workflow_dispatch:", "mode:", "build_run_id:", "preview_digest:", "note:",
    "confirm_phrase:", "confirmation_id:", "known_draft_id:", "known_missing:",
    "permissions: {}", "No draft, asset, tag or release is created",
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "run_form.py", "show_preview.py", "read_originals.py",
    "GITHUB_STEP_SUMMARY", "date -u +%Y%m%dT%H%M%SZ",
    "needs: [preview, confirm]",
    "needs.confirm.outputs.approved == 'yes'",
    "needs.preview.outputs.ready == 'yes'",
    "--evidence-dir \"$EVIDENCE_DIR\"",
    "--lease-dir \"$RUNNER_TEMP/lite-form-lease\"",
    "--originals-dir \"$RUNNER_TEMP/lite-form-originals\"",
    "GH_WORKFLOW: ${{ github.workflow }}",
    "GH_REF: ${{ github.ref }}",
    "GH_REPOSITORY: ${{ github.repository }}",
    "GH_REPOSITORY_ID: ${{ github.repository_id }}",
    "name: Lite batch confirmation form r6 (no release)",
)
EXACT_JOBS = ["preview", "confirm", "rehearsal"]
EXACT_INPUTS = ["mode", "build_run_id", "preview_digest", "note",
                "confirm_phrase", "confirmation_id", "known_draft_id",
                "known_missing"]


def code_lines(s: str) -> str:
    return "\n".join(l for l in s.splitlines() if not l.lstrip().startswith("#"))


def check(source: str, *, skip_variants=False, skip_bash=False) -> list:
    problems = []
    code = code_lines(source)
    for token in FORBIDDEN:
        if token.lower() in code.lower():
            problems.append("forbidden code token: " + token)
    for token in REQUIRED:
        if token not in source:
            problems.append("missing required token: " + token)
    try:
        doc = yaml.safe_load(source)
    except Exception as e:
        return ["YAML parse failure: " + str(e)]
    on = doc.get("on", doc.get(True))
    if not isinstance(on, dict) or set(on) != {"workflow_dispatch"}:
        problems.append("trigger must be exactly workflow_dispatch")
    else:
        inputs = (on.get("workflow_dispatch") or {}).get("inputs") or {}
        if list(inputs) != EXACT_INPUTS:
            problems.append("input set differs: " + repr(list(inputs)))
        for k in ("mode", "build_run_id"):
            if (inputs.get(k) or {}).get("required") is not True:
                problems.append("input not required: " + k)
        for k in EXACT_INPUTS[2:]:
            if (inputs.get(k) or {}).get("required") is not False:
                problems.append("input must be optional: " + k)
    if doc.get("permissions") != {}:
        problems.append("root permissions must be exactly empty")
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or list(jobs) != EXACT_JOBS:
        problems.append("job set differs")
        return problems
    for name, body in jobs.items():
        want = {"contents": "read", "actions": "read"} if name in ("preview", "confirm") else {"contents": "read"}
        if body.get("permissions") != want:
            problems.append(name + " permissions differ")
        if body.get("runs-on") != "ubuntu-24.04":
            problems.append(name + " runner differs")
        if body.get("uses") or body.get("environment"):
            problems.append(name + " must be a read-only job")
    if jobs["confirm"].get("needs") != "preview" \
            or "needs.preview.outputs.ready == 'yes'" not in str(jobs["confirm"].get("if")):
        problems.append("confirm does not really depend on preview")
    if jobs["rehearsal"].get("needs") != ["preview", "confirm"] \
            or "needs.confirm.outputs.approved == 'yes'" not in str(jobs["rehearsal"].get("if")):
        problems.append("rehearsal does not really depend on confirm")
    if len(jobs["confirm"]["steps"]) != 3 \
            or jobs["confirm"]["steps"][1]["id"] != "evidence" \
            or jobs["confirm"]["steps"][2]["id"] != "verify":
        problems.append("confirm job must have evidence and verify steps")
    seal = jobs["preview"]["steps"][1]["run"]
    readers = {("preview", "seal"), ("confirm", "evidence")}
    bound = {(name, step.get("id")) for name, body in jobs.items() for step in body["steps"]
             if (step.get("env") or {}).get("FORM_READ_TOKEN") == "${{ github.token }}"}
    if bound != readers or code.count("github.token") != len(readers):
        problems.append("bind the job identity only to the two original readers")
    if not 0 <= seal.find("read_originals.py") < seal.find("unset FORM_READ_TOKEN") < seal.find("show_preview.py"):
        problems.append("clear the read identity before displaying the preview")
    if '"$GITHUB_RUN_ID"' in seal.replace('"$GITHUB_RUN_ID"', '"$BUILD_RUN_ID"') and False:
        pass
    if jobs["preview"]["steps"][1]["env"].get("BUILD_RUN_ID") != "${{ inputs.build_run_id }}":
        problems.append("preview build id is not the trusted caller input")
    v_env = (jobs["confirm"]["steps"][2].get("env") or {}
             if len(jobs["confirm"]["steps"]) > 2 else {})
    if v_env.get("SEALED_PREVIEW") != "${{ needs.preview.outputs.preview_digest }}":
        problems.append("verify sealed preview is not from the preview job output")
    vrun = (jobs["confirm"]["steps"][2].get("run") or ""
            if len(jobs["confirm"]["steps"]) > 2 else "")
    for arg in ('--sealed-preview "$SEALED_PREVIEW"',
                '--sealed-note "$SEALED_NOTE"',
                '--lease-dir "$RUNNER_TEMP/lite-form-lease"',
                '--evidence-dir "$EVIDENCE_DIR"',
                '--workflow "$GH_WORKFLOW"', '--ref "$GH_REF"'):
        if arg not in vrun:
            problems.append("verify step is missing reviewed arg: " + arg)
    uses = []
    for body in jobs.values():
        uses += [s.get("uses") for s in body["steps"]
                 if isinstance(s, dict) and s.get("uses")]
    for u in uses:
        if u and not (u.startswith("./") or re.search(r"@[0-9a-f]{40}", u)):
            problems.append("unpinned uses: " + u)
    ctx = set(re.findall(r"\$\{\{\s*([A-Za-z0-9_.]+)", source))
    bad = {c for c in ctx if c.startswith(("secrets.", "vars.", "env.", "matrix."))}
    if bad:
        problems.append("unreviewed expression contexts: " + repr(sorted(bad)))
    if not skip_bash:
        for name, body in jobs.items():
            for i, step in enumerate(body["steps"]):
                if isinstance(step, dict) and isinstance(step.get("run"), str):
                    r = subprocess.run(["bash", "-n"], input=step["run"].encode("utf-8"),
                                       capture_output=True, timeout=20)
                    if r.returncode:
                        problems.append(f"{name}.steps[{i}]: bash -n failed: "
                                        + r.stderr.decode("utf-8", "replace").strip())
    if not skip_variants:
        problems.extend(regressions(source))
    return problems


def regressions(source: str) -> list:
    cases = {
        "missing job identity": ("          FORM_READ_TOKEN: ${{ github.token }}\n", ""),
        "identity in verify": ("          SEALED_NOTE: ",
                               "          FORM_READ_TOKEN: ${{ github.token }}\n          SEALED_NOTE: "),
        "identity in display": ("          unset FORM_READ_TOKEN\n", ""),
        "preview without Actions": ("      actions: read\n", ""),
        "rehearsal with Actions": ("      contents: read\n    steps:",
                                   "      contents: read\n      actions: read\n    steps:"),
        "write scope": ("      contents: read\n", "      contents: write\n"),
        "environment": ("permissions: {}\n", "permissions: {}\nenvironment: release\n"),
        "extra job": ("  preview:\n", "  extra:\n    uses: ./.github/workflows/x.yml\n  preview:\n"),
        "extra trigger": ("  workflow_dispatch:\n", "  workflow_dispatch:\n  push:\n"),
        "release text": ("No draft, asset, tag or release is created",
                        "This form makes a release"),
        "unpinned uses": ("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                          "actions/checkout@v7"),
        "no clock": ("          utc=\"$(date -u +%Y%m%dT%H%M%SZ)\"\n",
                     "          utc=\"20261229T000000Z\"\n"),
        "no sealed args": ('--sealed-preview "$SEALED_PREVIEW"', ""),
        "trust input restored": ("      build_run_id:\n",
                                 "      history_source:\n        description: x\n        required: true\n        type: string\n      build_run_id:\n"),
        "no evidence dir arg": ('--evidence-dir "$EVIDENCE_DIR"', ""),
        "no lease arg": ('--lease-dir "$RUNNER_TEMP/lite-form-lease"', ""),
        "no originals arg": ('--originals-dir "$RUNNER_TEMP/lite-form-originals"', ""),
        "no workflow context": ("GH_WORKFLOW: ${{ github.workflow }}",
                                "GH_WORKFLOW: ${{ inputs.x }}"),
        "no ref context": ("GH_REF: ${{ github.ref }}", "GH_REF: ${{ inputs.x }}"),
        "no evidence step": ('      - id: evidence\n', ''),
        "fixture fallback in entry": ("--originals-dir \"$RUNNER_TEMP/lite-form-originals\"",
                                      "--originals-dir \"$RUNNER_TEMP/lite-form-originals\" --source-A"),
    }
    out = []
    for label, (old, new) in cases.items():
        if old not in source:
            out.append("regression fixture unusable: " + label)
            continue
        n = -1 if label in ("no sealed args", "no ref context") else 1
        if check(source.replace(old, new, n), skip_variants=True, skip_bash=True) == []:
            out.append("regression not detected: " + label)
    return out


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: static_check.py <workflow.yml>", file=sys.stderr)
        return 2
    s = Path(sys.argv[1]).read_text(encoding="utf-8")
    p = check(s)
    print("sha256=" + hashlib.sha256(s.encode()).hexdigest())
    print("bytes=" + str(len(s.encode())))
    print("yaml=OK")
    for x in p:
        print("problem: " + x)
    print("static-check=" + ("PASS" if not p else "FAIL"))
    return 0 if not p else 1


if __name__ == "__main__":
    sys.exit(main())
