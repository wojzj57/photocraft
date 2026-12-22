#!/usr/bin/env python3
"""Vet the merged source (or a verified a release) and reserve the next lane number.

Usage:
  fork-release-plan.py prerelease <out-file>
  fork-release-plan.py promotion <out-file>

Both commands write key=value lines to <out-file> (GITHUB_OUTPUT) and print them.
The a-series vets the merged PR, classifies docs-only changes and reads the base
version from the checked-out Cargo.toml. The b-series resolves the exact commit
behind a selected, published a release and checks its asset digests.

Read-only token: GH_TOKEN is used for GET /releases and GET /git/ref only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

def _load_policy():
    """The scripts are hyphen-named; load the policy module by file path."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("fork_release_policy", Path(__file__).with_name("fork-release-policy.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


policy = _load_policy()
ROOT = Path(__file__).resolve().parents[2]


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def output(out_file: Path, name: str, value: str) -> None:
    line = f"{name}={value}\n"
    with open(out_file, "a", encoding="utf-8") as f:
        f.write(line)
    sys.stdout.write(line)


def base_version_from_checkout() -> str:
    with open(ROOT / "Cargo.toml", "rb") as f:
        version = tomllib.load(f)["workspace"]["package"]["version"]
    if not policy.BASE_VERSION_PATTERN.match(version):
        policy.fail(f"Cargo.toml version {version} is not a plain public version.")
    return version


def env_bool(name: str) -> bool:
    return os.environ.get(name, "") == "true"


def plan_prerelease(out_file: Path) -> None:
    env = os.environ
    commit = env.get("PR_MERGE_SHA") or env.get("REQUESTED_SHA") or ""
    if not policy.SHA_PATTERN.match(commit):
        policy.fail("The merged (or requested) commit must be a full 40-character SHA.")
    if git("rev-parse", "HEAD") != commit:
        policy.fail("Checkout HEAD does not match the merged commit SHA.")
    decision = policy.should_build_prerelease(
        repository=env.get("GITHUB_REPOSITORY", ""),
        event_name=env.get("EVENT_NAME", ""),
        action=env.get("PR_ACTION", ""),
        merged=env_bool("PR_MERGED"),
        base_ref=env.get("PR_BASE_REF", ""),
        base_repository=env.get("BASE_REPO", ""),
        prerelease_allowed=env.get("EVENT_NAME") == "workflow_dispatch",
    )
    if not decision:
        for key in ("commit", "tag", "version", "base_version", "should_build"):
            output(out_file, key, commit if key == "commit" else ("false" if key == "should_build" else ""))
        return
    head_repo = env.get("HEAD_REPO", "")
    if head_repo and head_repo != policy.FORK_REPOSITORY:
        policy.fail("PRs from other forks cannot trigger a release.")
    base_version = base_version_from_checkout()

    if env.get("EVENT_NAME") == "pull_request":
        # The merge commit's first parent is the base tip; fail closed if the diff cannot be read.
        base = git("rev-parse", f"{commit}^1")
        changed = [
            line
            for line in git("diff", "--name-only", "--no-renames", "--diff-filter=ACDMR", base, commit).splitlines()
            if line
        ]
    else:
        changed = [".github/workflows/fork-release-plan.py"]
    classification = policy.classify_pull_request_changes(changed)
    if classification["documentation_only"]:
        for key, value in (
            ("commit", commit),
            ("tag", ""),
            ("version", ""),
            ("base_version", base_version),
            ("should_build", "false"),
        ):
            output(out_file, key, value)
        print("::notice::Documentation-only PR; no a-series release is produced.")
        return

    token = env.get("GH_TOKEN", "")
    if not token:
        policy.fail("GH_TOKEN is required to read the release list.")
    api = policy.release_api(token)
    releases = api["list_releases"]()
    number = policy.next_release_number(lane="a", base_version=base_version, releases=releases)
    tag = policy.format_release_tag(base_version, "a", number)
    for key, value in (
        ("commit", commit),
        ("tag", tag),
        ("version", f"{base_version}-a{number}"),
        ("base_version", base_version),
        ("should_build", "true"),
    ):
        output(out_file, key, value)


def plan_promotion(out_file: Path) -> None:
    env = os.environ
    source_tag = env.get("SOURCE_TAG", "")
    parsed = policy.parse_release_tag(source_tag)
    if parsed is None or parsed["lane"] != "a":
        policy.fail("The promotion source must be a v<base>-aN tag.")
    token = env.get("GH_TOKEN", "")
    if not token:
        policy.fail("GH_TOKEN is required to resolve the selected a release.")
    api = policy.release_api(token)
    releases = api["list_releases"]()
    selected = next((r for r in releases if r.get("tag_name") == source_tag), None)
    commit = policy.resolve_tag_commit(api, source_tag)
    if commit is None:
        policy.fail(f"No published commit found for {source_tag}.")
    digests = {
        a.get("name"): (a.get("digest") or "").removeprefix("sha256:")
        for a in (selected or {}).get("assets", [])
    }
    names = policy.asset_names(parsed["base_version"])
    verified = bool(
        selected
        and selected.get("draft") is False
        and all(policy.HASH_PATTERN.match(digests.get(name, "")) for name in names)
    )
    policy.assert_promotion_source(
        selected=selected, commit=commit, base_version=parsed["base_version"], prerelease_verified=verified
    )
    number = policy.next_release_number(lane="b", base_version=parsed["base_version"], releases=releases)
    tag = policy.format_release_tag(parsed["base_version"], "b", number)
    # The a release's digests are the contract for the b release's assets.
    out = Path(env.get("DIGESTS_FILE", "")) if env.get("DIGESTS_FILE") else None
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump({name: digests[name] for name in names}, f, indent=2, sort_keys=True)
            f.write("\n")
    for key, value in (
        ("commit", commit),
        ("tag", tag),
        ("version", f"{parsed['base_version']}-b{number}"),
        ("base_version", parsed["base_version"]),
        ("source_tag", source_tag),
        ("should_build", "true"),
    ):
        output(out_file, key, value)


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] not in ("prerelease", "promotion"):
        policy.fail("Usage: fork-release-plan.py <prerelease|promotion> <out-file>")
    out_file = Path(sys.argv[2])
    if out_file.exists():
        out_file.unlink()
    if sys.argv[1] == "prerelease":
        plan_prerelease(out_file)
    else:
        plan_promotion(out_file)


if __name__ == "__main__":
    main()
