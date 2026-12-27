#!/usr/bin/env python3
"""CI adapter: check the portable Lite tool's verification.json consistency.

The portable tool owns source fingerprints, compat rules, build, ZIP, sidecar
and automatic acceptance. This script only binds that record to the Fork's
checked-out Git tree, this run's artifact identity and the four deliverables.
Called by both the build and the independent verify job, so they cannot drift.

Arguments: <verification.json> <zip> <sidecar> <expected zip sha256 or ->
Environment: VERSION, ZIP_NAME, SOURCE_SHA, SOURCE_TREE
"""

import hashlib
import json
import os
import sys


def digest_of(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest(), os.path.getsize(path)


def is_sha256(value):
    return isinstance(value, str) and len(value) == 64 and \
        all(c in "0123456789abcdef" for c in value)


def main():
    report, zip_path, sidecar_path, expected_zip_sha256 = sys.argv[1:5]
    version = os.environ["VERSION"]
    zip_name = os.environ["ZIP_NAME"]
    source_sha = os.environ["SOURCE_SHA"]
    source_tree = os.environ["SOURCE_TREE"]
    with open(report, encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise SystemExit("verification.json is not an object")
    if d.get("schema") != 1 or d.get("version") != version:
        raise SystemExit("verification.json version does not match this checkout")
    if d.get("head") != source_sha or d.get("tree") != source_tree:
        raise SystemExit("verification.json head/tree do not match this checkout")
    # A public package of the same version, or a .git-less snapshot, must not
    # pass as this Fork commit. Git mode only, exactly the same commit and tree.
    source = d.get("source")
    if not isinstance(source, dict) or source.get("kind") != "git" or \
       source.get("commit") != source_sha or source.get("tree") != source_tree:
        raise SystemExit("verification.json is not the same real Git source")
    for field in ("contentSha256", "lockSha256"):
        if not is_sha256(source.get(field)):
            raise SystemExit(f"verification.json has no {field}")
    packager = d.get("packager")
    if not isinstance(packager, dict) or \
       any(not is_sha256(packager.get(k)) for k in
           ("kitSha256", "recipeSha256", "adaptedLockSha256", "adaptedSourceSha256")) or \
       not isinstance(packager.get("recipeId"), str) or not packager["recipeId"]:
        raise SystemExit("verification.json has no credible packager record")
    verification = d.get("verification")
    if not isinstance(verification, dict):
        raise SystemExit("verification.json has no acceptance record")
    summary = verification.get("summary")
    if not isinstance(summary, dict) or summary.get("failed") != 0 or \
       summary.get("total", 0) <= 0 or summary.get("passed") != summary.get("total"):
        raise SystemExit("verification.json reports failed or empty automatic acceptance")
    if verification.get("errors"):
        raise SystemExit("verification.json reports acceptance errors")
    checks = verification.get("checks")
    if not isinstance(checks, list) or not checks or \
       any(not isinstance(c, dict) or c.get("pass") is not True for c in checks):
        raise SystemExit("verification.json has a failed or empty check list")
    # cliAcceptance is a separate, mandatory top-level record of the unified
    # CLI+WASM package. It lives beside `verification`, never inside the ZIP,
    # and a missing, failed or non-integer summary must not pass this adapter.
    cli = d.get("cliAcceptance")
    if not isinstance(cli, dict) or cli.get("schema") != 1 or \
       cli.get("version") != version:
        raise SystemExit("verification.json has no bound cliAcceptance record")
    cli_checks = cli.get("checks")
    cli_summary = cli.get("summary")
    cli_cases = cli.get("cases")
    if cli.get("errors") != [] or not isinstance(cli_checks, list) or not cli_checks or \
       any(not isinstance(c, dict) or c.get("pass") is not True or
           not isinstance(c.get("name"), str) or not c["name"].strip() for c in cli_checks) or \
       len({c["name"] for c in cli_checks}) != len(cli_checks) or \
       not isinstance(cli_cases, list) or not cli_cases or \
       any(not isinstance(c, dict) or not isinstance(c.get("label"), str) or
           not c["label"].strip() or not isinstance(c.get("category"), str) or
           not c["category"].strip() or type(c.get("exit")) is not int or
           c["exit"] == 0 for c in cli_cases) or \
       len({c["label"] for c in cli_cases}) != len(cli_cases) or \
       not isinstance(cli_summary, dict) or \
       any(type(cli_summary.get(k)) is not int for k in ("total", "passed", "failed")) or \
       cli_summary["total"] <= 0 or cli_summary["total"] != len(cli_checks) or \
       cli_summary["passed"] != cli_summary["total"] or cli_summary["failed"] != 0:
        raise SystemExit("verification.json cliAcceptance is not an all-pass record")
    for field in ("wasmSha256", "packageJsonSha256", "entrySha256",
                  "cmdSha256", "launcherSha256"):
        if not is_sha256(cli.get(field)):
            raise SystemExit(f"cliAcceptance has no {field}")
    digest, size = digest_of(zip_path)
    info = d.get("zip")
    if not isinstance(info, dict) or info.get("sha256") != digest or info.get("bytes") != size:
        raise SystemExit("verification.json zip record does not match the ZIP")
    if expected_zip_sha256 != "-" and digest != expected_zip_sha256:
        raise SystemExit("ZIP digest does not match the build job's output")
    with open(sidecar_path, encoding="utf-8") as f:
        if f.read().strip() != f"{digest}  {zip_name}":
            raise SystemExit("ZIP sidecar does not match the ZIP")
    print(f"verification.json: {summary['passed']}/{summary['total']} checks, zip sha256 {digest}")


if __name__ == "__main__":
    main()
