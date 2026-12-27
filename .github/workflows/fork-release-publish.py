#!/usr/bin/env python3
"""Publish a verified fork release. Real publication needs an explicit authorization.

Usage:
  fork-release-publish.py verify <lane> <asset-dir> <evidence-file> <tag> <commit> [source-tag]
  fork-release-publish.py publish <lane> <asset-dir> <evidence-file> <tag> <commit> [source-tag]

`verify` only prints the release notes and identity (no network writes).
`publish` requires PHOTOCRAFT_FORK_RELEASE_AUTHORIZED=1 and a GH_TOKEN, vets
the event context, reserves the tag, stages a draft, uploads the six
deliverables, re-reads the evidence and only then makes the release public.
Idempotent: an already-published release with identical evidence is a no-op.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

def _load_policy():
    import importlib.util

    spec = importlib.util.spec_from_file_location("fork_release_policy", Path(__file__).with_name("fork-release-policy.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


policy = _load_policy()


def authorization() -> str:
    env = os.environ
    if env.get("PHOTOCRAFT_FORK_RELEASE_AUTHORIZED") != "1":
        policy.fail("Real GitHub publication is not authorized locally.")
    policy.assert_event_context(
        repository=env.get("GITHUB_REPOSITORY", ""),
        event_name=env.get("GITHUB_EVENT_NAME", ""),
        ref=env.get("GITHUB_REF", ""),
        server_url=env.get("GITHUB_SERVER_URL", ""),
        api_url=env.get("GITHUB_API_URL", ""),
    )
    token = env.get("GH_TOKEN", "")
    if not token:
        policy.fail("GH_TOKEN is required for publication.")
    return token


def load(args: list[str]):
    if len(args) not in (5, 6) or args[0] not in ("a", "b"):
        policy.fail("Usage: fork-release-publish.py <verify|publish> <lane> <dir> <evidence> <tag> <commit> [source-tag]")
    lane, directory, path, tag, commit = args[0], Path(args[1]), Path(args[2]), args[3], args[4]
    source_tag = args[5] if len(args) == 6 else ""
    if (lane == "b") != bool(source_tag):
        policy.fail("A b publication needs its a source tag; an a publication must not have one.")
    with open(path, encoding="utf-8") as f:
        evidence = json.load(f)
    assets = policy.assert_evidence(evidence, directory, commit=commit, tag=tag, lane=lane)
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = f"https://github.com/{policy.FORK_REPOSITORY}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    notes = policy.build_release_notes(
        version=evidence["version"], commit=commit, lane=lane, assets=assets,
        source_tag=source_tag, run_url=run_url,
    )
    return lane, directory, evidence, tag, commit, source_tag, notes, assets


def reserve_tag(api, tag: str, commit: str) -> str:
    current = policy.resolve_tag_commit(api, tag)
    if current == commit:
        return "existing"
    if current is not None:
        policy.fail(f"Remote tag {tag} points at another commit.")
    api["create_ref"](tag, commit)
    if policy.resolve_tag_commit(api, tag) != commit:
        policy.fail(f"Remote tag {tag} could not be reserved.")
    return "created"


def assert_release_identity(release: dict, *, tag: str, lane: str) -> None:
    if release.get("tag_name") != tag or release.get("name") != tag:
        policy.fail(f"Release {tag} has an unexpected identity.")
    if release.get("prerelease") is not (lane == "a"):
        policy.fail(f"Release {tag} has the wrong prerelease flag for its lane.")


def upload_asset(api, release_id: int, name: str, path: Path) -> None:
    """Upload one release asset through the documented uploads host."""
    import urllib.parse
    import urllib.request

    url = (
        f"https://uploads.github.com/repos/{policy.FORK_REPOSITORY}/releases/{release_id}/assets"
        f"?name={urllib.parse.quote(name)}"
    )
    req = urllib.request.Request(
        url,
        data=path.read_bytes(),
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/octet-stream",
            "User-Agent": "photocraft-fork-release",
        },
    )
    with urllib.request.urlopen(req, timeout=600) as response:
        payload = response.read()
    result = json.loads(payload)
    if result.get("name") != name:
        policy.fail(f"Release asset {name} was not uploaded.")


def main() -> None:
    args = sys.argv[1:]
    if not args:
        policy.fail("Usage: fork-release-publish.py <verify|publish> ...")
    command = args.pop(0)
    if command not in ("verify", "publish"):
        policy.fail(f"Unknown command: {command}")
    lane, directory, evidence, tag, commit, source_tag, notes, assets = load(args)
    version = evidence["version"]
    if command == "verify":
        print(json.dumps({"tag": tag, "version": version, "lane": lane, "commit": commit, "assets": len(assets), "notes": notes}, indent=2))
        return

    token = authorization()
    api = policy.release_api(token)
    before = api["list_releases"]()
    existing = next((r for r in before if r.get("tag_name") == tag), None)
    if existing:
        assert_release_identity(existing, tag=tag, lane=lane)
        if existing.get("draft") is False:
            if policy.resolve_tag_commit(api, tag) != commit:
                policy.fail(f"Remote tag {tag} changed after publication.")
            print(json.dumps({"tag": tag, "version": version, "outcome": "already-published"}))
            return

    if lane == "b":
        selected = next((r for r in before if r.get("tag_name") == source_tag), None)
        selected_commit = policy.resolve_tag_commit(api, source_tag)
        digests = {
            a.get("name"): (a.get("digest") or "").removeprefix("sha256:")
            for a in (selected or {}).get("assets", [])
        }
        verified = bool(selected and selected.get("draft") is False)
        policy.assert_promotion_source(
            selected=selected, commit=selected_commit or "",
            base_version=evidence["base_version"], prerelease_verified=verified,
        )
        for name, record in assets.items():
            if digests.get(name) != record["sha256"]:
                policy.fail(f"Selected {source_tag} has no matching digest for {name}.")

    reserved = reserve_tag(api, tag, commit)
    release = existing or api["create_release"](
        {
            "tag_name": tag,
            "target_commitish": commit,
            "name": tag,
            "body": notes,
            "draft": True,
            "prerelease": lane == "a",
            "make_latest": "false",
            "generate_release_notes": False,
        }
    )
    if release.get("tag_name") != tag or release.get("draft") is not True:
        policy.fail(f"Release {tag} was not created as a draft.")
    have = {a.get("name") for a in release.get("assets", [])}
    for name in policy.asset_names(evidence["base_version"]):
        if name not in have:
            upload_asset(api, release["id"], name, directory / name)
    staged = api["get_release"](release["id"])
    assert_release_identity(staged, tag=tag, lane=lane)
    remote_assets = {
        a.get("name"): (a.get("digest") or "").removeprefix("sha256:")
        for a in staged.get("assets", [])
    }
    for name, record in assets.items():
        if remote_assets.get(name) != record["sha256"]:
            policy.fail(f"Staged asset {name} has an unexpected digest.")
    if policy.resolve_tag_commit(api, tag) != commit:
        policy.fail(f"Remote tag {tag} changed before publication.")

    # Re-read immediately before publication so a concurrent b release cannot
    # win on a stale snapshot; GitHub's Latest is repository-wide.
    before = api["list_releases"]()
    if lane == "b" and any(
        (p := policy.parse_release_tag(r.get("tag_name")))
        and p["lane"] == "b"
        and p["tag"] != tag
        and r.get("draft") is False
        and policy.compare_release_tags(p["tag"], tag) > 0
        for r in before
    ):
        policy.fail(f"A newer b release than {tag} was published concurrently; refusing to move Latest.")
    latest = lane == "b" and policy.should_mark_latest(
        lane=lane, base_version=evidence["base_version"], tag=tag,
        releases=before, source_tag=source_tag,
    )
    staged = api["update_release"](
        release["id"],
        {"draft": False, "prerelease": lane == "a", "make_latest": "true" if latest else "false"},
    )
    assert_release_identity(staged, tag=tag, lane=lane)
    if staged.get("draft") is not False or policy.resolve_tag_commit(api, tag) != commit:
        policy.fail(f"Release {tag} is not published at the expected commit.")
    print(json.dumps({
        "tag": tag, "version": version, "lane": lane, "commit": commit,
        "latest": latest, "reservedTag": reserved, "promotedFrom": source_tag or None,
        "url": staged.get("html_url", ""),
    }, indent=2))


if __name__ == "__main__":
    main()
