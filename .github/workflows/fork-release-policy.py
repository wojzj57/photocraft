#!/usr/bin/env python3
"""Pure policy for the fork's a/b release lanes and the 6-asset evidence contract.

CI jobs and offline tests call the same functions. No network, no writes outside
the paths the caller passes. Modelled on D:/Arca/orca's fork-release-policy.mjs:
a = automatic prerelease of merged, non-docs PRs; b = manual promotion of a
verified a release; tags are v<base>-<lane>N with a numeric lane counter.

The fork version never enters the products: the checked-out Cargo.toml version
(0.24.6) is the base, and the a/b lane lives only in the tag, release notes and
the evidence file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

FORK_REPOSITORY = "wojzj57/photocraft"
FORK_RELEASE_BRANCH = "release"
EVIDENCE_NAME = "fork-release-evidence.json"
RELEASE_SWITCH = "PHOTOCRAFT_FORK_RELEASE_ENABLED"

SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
BASE_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
TAG_PATTERN = re.compile(r"^v(\d+\.\d+\.\d+)-([ab])([1-9]\d*)$")

# A release has six deliverables. "cli" carries the same headless CLI on two
# platforms; the original lite ZIP is kept because lite-report.py and
# verification.json bind its exact name and SHA-256.
ASSET_NAMES = (
    "photocraft.exe",
    "photocraft-cli.exe",
    "photocraft-cli",
    "photocraft-web-{version}.zip",
    "photocraft-lite-{version}.zip",
    "photocraft-lite-cli-{version}.zip",
    "photocraft-lite-wasm-{version}.zip",
)
CLI_ASSET_NAMES = ("photocraft-cli.exe", "photocraft-cli")
SMOKE_ASSETS = {
    "photocraft.exe": "gui",
    "photocraft-cli.exe": "cli",
    "photocraft-cli": "cli",
}

DOCUMENTATION_ONLY_FILES = frozenset(
    {
        "README.md",
        "ROADMAP.md",
        "SECURITY.md",
        "LICENSE",
        "LICENSE-MIT",
        "LICENSE-APACHE",
        "NOTICE",
        "ATTRIBUTION.md",
        "AGENTS.md",
        "CLAUDE.md",
        "CONTRIBUTING.md",
        ".github/CONTRIBUTING.md",
        ".github/pull_request_template.md",
        ".github/CODEOWNERS",
        ".github/SECURITY.md",
    }
)
DOCUMENTATION_ONLY_PREFIXES = ("docs/", ".github/ISSUE_TEMPLATE/", ".notes/", "book/")
# Build inputs, not documentation: changing these must produce a release.
PACKAGED_INPUT_PREFIXES = (
    ".github/workflows/",
    "packaging/",
    "apps/",
    "crates/",
    "xtask/",
    "assets/",
    "scripts/",
    "tests/",
    "corpus/",
)


def fail(message: str) -> "None":
    raise ValueError(message)


def is_documentation_only_path(file: str) -> bool:
    if not isinstance(file, str) or not file:
        return False
    if any(file.startswith(p) for p in PACKAGED_INPUT_PREFIXES):
        return False
    if file in DOCUMENTATION_ONLY_FILES:
        return True
    if any(file.startswith(p) for p in DOCUMENTATION_ONLY_PREFIXES):
        return True
    return bool(re.match(r"^(?:.*/)?README\.[^/]+\.(?:md|mdx|txt)$", file, re.I))


def classify_pull_request_changes(changed_files: list[str]) -> dict:
    """Empty or unreadable diffs fail closed as code changes."""
    if not isinstance(changed_files, list) or not changed_files:
        return {"documentation_only": False, "code_paths": [], "documentation_paths": []}
    docs = [f for f in changed_files if is_documentation_only_path(f)]
    code = [f for f in changed_files if not is_documentation_only_path(f)]
    return {
        "documentation_only": len(code) == 0,
        "code_paths": code,
        "documentation_paths": docs,
    }


def should_build_prerelease(
    *,
    repository: str,
    event_name: str,
    action: str,
    merged: bool,
    base_ref: str,
    base_repository: str,
    prerelease_allowed: bool,
) -> bool:
    """Pull-request events never receive a release-write token."""
    if repository != FORK_REPOSITORY or base_repository != FORK_REPOSITORY:
        return False
    if event_name == "workflow_dispatch":
        return prerelease_allowed is True
    return (
        event_name == "pull_request"
        and action == "closed"
        and merged is True
        and base_ref == FORK_RELEASE_BRANCH
    )


def parse_release_tag(tag: str | None) -> dict | None:
    if not isinstance(tag, str):
        return None
    match = TAG_PATTERN.match(tag)
    if match is None:
        return None
    return {
        "tag": tag,
        "base_version": match.group(1),
        "lane": match.group(2),
        "number": int(match.group(3)),
        "version": f"{match.group(1)}-{match.group(2)}{match.group(3)}",
    }


def format_release_tag(base_version: str, lane: str, number: int) -> str:
    if not BASE_VERSION_PATTERN.match(base_version) or lane not in ("a", "b"):
        fail(f"Invalid release identity: {base_version} {lane} {number}.")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        fail(f"Invalid release number: {number}.")
    return f"v{base_version}-{lane}{number}"


def compare_release_tags(left: str, right: str) -> int:
    """Numeric lane ordering avoids lexicographic b10 < b9 mistakes."""
    a, b = parse_release_tag(left), parse_release_tag(right)
    if a is None or b is None:
        fail("Cannot compare non-lane tags.")
    av = [int(x) for x in a["base_version"].split(".")]
    bv = [int(x) for x in b["base_version"].split(".")]
    if av != bv:
        return -1 if av < bv else 1
    if a["lane"] != b["lane"]:
        return -1 if a["lane"] == "a" else 1
    return (a["number"] > b["number"]) - (a["number"] < b["number"])


def next_release_number(*, lane: str, base_version: str, releases: list[dict]) -> int:
    if lane not in ("a", "b") or not BASE_VERSION_PATTERN.match(base_version):
        fail(f"Invalid lane or base version: {lane} {base_version}.")
    numbers = []
    for release in releases:
        parsed = parse_release_tag(release.get("tag_name") or release.get("tag"))
        if parsed and parsed["base_version"] == base_version and parsed["lane"] == lane:
            numbers.append(parsed["number"])
    return max(numbers, default=0) + 1


def asset_names(version: str) -> tuple[str, ...]:
    return tuple(name.format(version=version) for name in ASSET_NAMES)


def assert_asset_set(names: list[str], version: str) -> None:
    expected = set(asset_names(version))
    actual = set(names)
    if actual != expected:
        fail(f"Release asset set differs from the 6-deliverable contract: missing={sorted(expected - actual)} extra={sorted(actual - expected)}")


def assert_event_context(
    *, repository: str, event_name: str, ref: str, server_url: str, api_url: str
) -> None:
    if repository != FORK_REPOSITORY:
        fail(f'Refusing to act for repository "{repository}"; expected {FORK_REPOSITORY}.')
    if server_url != "https://github.com" or api_url != "https://api.github.com":
        fail("Unexpected GitHub endpoint for publication.")
    if event_name not in ("pull_request", "workflow_dispatch"):
        fail(f"Unsupported publication event: {event_name}")
    if ref != f"refs/heads/{FORK_RELEASE_BRANCH}":
        fail(f"Publication must run on {FORK_RELEASE_BRANCH}.")


def assert_promotion_source(
    *, selected: dict | None, commit: str, base_version: str, prerelease_verified: bool
) -> None:
    parsed = parse_release_tag((selected or {}).get("tag_name") or (selected or {}).get("tag"))
    if parsed is None or parsed["lane"] != "a":
        fail("The promotion source must be a v<base>-aN tag.")
    if not SHA_PATTERN.match(commit):
        fail("The promotion source has no full commit SHA.")
    if not BASE_VERSION_PATTERN.match(base_version):
        fail(f'Invalid public base version "{base_version}".')
    if parsed["base_version"] != base_version:
        fail(f"Selected {parsed['tag']} does not match base version {base_version}.")
    if not selected or selected.get("draft") is not False or selected.get("prerelease") is not True:
        fail("The selected a release is not a published prerelease.")
    if not prerelease_verified:
        fail("The selected a release is not verified.")


def should_mark_latest(
    *, lane: str, base_version: str, tag: str, releases: list[dict], source_tag: str
) -> bool:
    if lane != "b" or parse_release_tag(tag) is None:
        return False
    source = parse_release_tag(source_tag)
    if source is None or source["lane"] != "a" or source["base_version"] != base_version:
        fail("A b release needs a verified a source on the same base.")
    for release in releases:
        if release.get("draft") is not False:
            continue
        parsed = parse_release_tag(release.get("tag_name") or release.get("tag"))
        if parsed and parsed["lane"] == "b" and parsed["tag"] != tag:
            if compare_release_tags(parsed["tag"], tag) > 0:
                return False
    return True


def build_release_notes(
    *, version: str, commit: str, lane: str, assets: dict, source_tag: str = "", run_url: str = ""
) -> str:
    if parse_release_tag(f"v{version}") is None:
        fail(f"Invalid fork version: {version}")
    if lane == "a":
        heading = f"PhotoCraft fork prerelease {version} (a-series, public prerelease)."
        source_line = ""
    else:
        heading = f"PhotoCraft fork stable {version} (b-series, promoted from {source_tag})."
        source_line = f"Promoted from: {source_tag}\n"
    lines = [
        heading,
        "",
        f"Source commit: {commit}",
        source_line.rstrip(),
        "Windows x64 + Linux x64, unsigned",
        "Public updates: disabled",
        "Install manually from the assets below; no automatic update feed is provided.",
        "",
        "This release contains six deliverables: the complete Windows app, the headless CLI",
        "for Windows and Linux, the complete browser site, the Lite CLI+WASM package and",
        "its two split subsets. The fork version lives in the tag; the products carry the",
        "public base version.",
        "",
        "### Verify your download",
        "",
        "| Asset | Bytes | SHA-256 |",
        "| --- | ---: | --- |",
    ]
    for name in sorted(assets):
        lines.append(f"| `{name}` | {assets[name]['bytes']} | `{assets[name]['sha256']}` |")
    if run_url:
        lines += ["", f"Build run: {run_url}"]
    return "\n".join(x for x in lines if x is not None) + "\n"


def digest_of(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def build_evidence(directory: Path, *, tag: str, version: str, base_version: str, commit: str, lane: str) -> dict:
    parsed = parse_release_tag(tag)
    if parsed is None or parsed["lane"] != lane or parsed["version"] != version:
        fail(f"Tag {tag} does not match {version} on the {lane} lane.")
    if parsed["base_version"] != base_version or not BASE_VERSION_PATTERN.match(base_version):
        fail(f"Evidence base version {base_version} does not match {tag}.")
    if not SHA_PATTERN.match(commit):
        fail("Evidence needs a full source commit SHA.")
    assets: dict[str, dict] = {}
    for name in asset_names(base_version):
        path = directory / name
        if not path.is_file():
            fail(f"Missing release asset: {name}")
        digest, size = digest_of(path)
        if not HASH_PATTERN.match(digest) or size <= 0:
            fail(f"Release asset has no credible digest or size: {name}")
        assets[name] = {"sha256": digest, "bytes": size}
    return {
        "schema": 1,
        "tag": tag,
        "version": version,
        "lane": lane,
        "base_version": base_version,
        "commit": commit,
        "assets": assets,
    }


def assert_evidence(evidence: dict, directory: Path, *, commit: str, tag: str, lane: str) -> dict:
    if not isinstance(evidence, dict) or evidence.get("schema") != 1:
        fail("Evidence has the wrong schema.")
    if evidence.get("tag") != tag or evidence.get("lane") != lane or evidence.get("commit") != commit:
        fail("Evidence tag, lane or source commit does not match this run.")
    if not SHA_PATTERN.match(commit):
        fail("Evidence needs a full source commit SHA.")
    version = evidence.get("version")
    base_version = evidence.get("base_version")
    parsed = parse_release_tag(tag)
    if parsed is None or parsed["lane"] != lane or parsed["version"] != version:
        fail(f"Evidence tag {tag} does not match {version} on the {lane} lane.")
    if parsed["base_version"] != base_version or not BASE_VERSION_PATTERN.match(base_version or ""):
        fail(f"Evidence base version {base_version} does not match {tag}.")
    assets = evidence.get("assets")
    if not isinstance(assets, dict):
        fail("Evidence has no asset record.")
    assert_asset_set(list(assets), base_version)
    # The directory itself must hold exactly the contract's assets, so an extra
    # or stale file cannot ride along with a verified evidence record.
    on_disk = sorted(p.name for p in directory.iterdir() if p.is_file())
    assert_asset_set(on_disk, base_version)
    actual: dict[str, dict] = {}
    for name in asset_names(base_version):
        record = assets[name]
        if not isinstance(record, dict) or not HASH_PATTERN.match(record.get("sha256", "")):
            fail(f"Evidence has no digest for {name}.")
        if not isinstance(record.get("bytes"), int) or record["bytes"] <= 0:
            fail(f"Evidence has no size for {name}.")
        path = directory / name
        if not path.is_file():
            fail(f"Missing release asset: {name}")
        digest, size = digest_of(path)
        if digest != record["sha256"] or size != record["bytes"]:
            fail(f"Release asset disagrees with the evidence: {name}")
        actual[name] = {"sha256": digest, "bytes": size}
    return actual


def release_api(token: str):
    """Minimal authenticated GitHub REST read/write surface for the publish job."""
    import urllib.error
    import urllib.parse
    import urllib.request

    base = "https://api.github.com"

    def request(method: str, path: str, *, body=None, raw: bool = False):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            base + path,
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "photocraft-fork-release",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                payload = response.read()
                return payload if raw else (json.loads(payload) if payload else {})
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub {method} {path} failed: {e.code} {e.reason}") from e

    def pages(path: str) -> list[dict]:
        out: list[dict] = []
        page = 1
        while True:
            chunk = request("GET", f"{path}?per_page=100&page={page}")
            if not isinstance(chunk, list):
                fail(f"GitHub returned no list for {path}")
            out.extend(chunk)
            if len(chunk) < 100:
                return out
            page += 1

    return {
        "request": request,
        "list_releases": lambda: pages(f"/repos/{FORK_REPOSITORY}/releases"),
        "get_release": lambda rid: request("GET", f"/repos/{FORK_REPOSITORY}/releases/{rid}"),
        "create_release": lambda body: request("POST", f"/repos/{FORK_REPOSITORY}/releases", body=body),
        "update_release": lambda rid, body: request("PATCH", f"/repos/{FORK_REPOSITORY}/releases/{rid}", body=body),
        "get_ref": lambda tag: request("GET", f"/repos/{FORK_REPOSITORY}/git/ref/tags/{tag}"),
        "create_ref": lambda tag, sha: request(
            "POST", f"/repos/{FORK_REPOSITORY}/git/refs", body={"ref": f"refs/tags/{tag}", "sha": sha}
        ),
    }


def resolve_tag_commit(api, tag: str) -> str | None:
    try:
        ref = api["get_ref"](tag)
    except RuntimeError as e:
        if "404" in str(e):
            return None
        raise
    obj = ref.get("object", {})
    sha = obj.get("sha", "")
    if obj.get("type") == "annotated_tag":
        tag_obj = api["request"]("GET", f"/repos/{FORK_REPOSITORY}/git/tags/{sha}")
        sha = tag_obj.get("object", {}).get("sha", "")
    return sha if SHA_PATTERN.match(sha) else fail(f"Remote tag {tag} has no commit SHA.")


def _main() -> None:
    """Self-check: `python3 fork-release-policy.py selftest`."""
    if len(sys.argv) != 2 or sys.argv[1] != "selftest":
        fail("Usage: fork-release-policy.py selftest (import this module from CI scripts)")
    releases = [
        {"tag_name": "v0.24.6-a9", "draft": False, "prerelease": True},
        {"tag_name": "v0.24.6-a10", "draft": False, "prerelease": True},
        {"tag_name": "v0.24.5-b3", "draft": False, "prerelease": False},
    ]
    assert next_release_number(lane="a", base_version="0.24.6", releases=releases) == 11
    assert compare_release_tags("v0.24.6-b10", "v0.24.6-b9") > 0
    assert format_release_tag("0.24.6", "b", 1) == "v0.24.6-b1"
    assert parse_release_tag("v0.24.6-a11")["version"] == "0.24.6-a11"
    assert classify_pull_request_changes(["docs/a.md", "README.md"])["documentation_only"]
    assert not classify_pull_request_changes(["docs/a.md", "crates/engine/src/lib.rs"])["documentation_only"]
    assert not classify_pull_request_changes([])["documentation_only"]
    assert should_build_prerelease(
        repository=FORK_REPOSITORY, event_name="pull_request", action="closed", merged=True,
        base_ref="release", base_repository=FORK_REPOSITORY, prerelease_allowed=False,
    )
    assert not should_build_prerelease(
        repository=FORK_REPOSITORY, event_name="pull_request", action="closed", merged=True,
        base_ref="main", base_repository=FORK_REPOSITORY, prerelease_allowed=False,
    )
    assert not should_build_prerelease(
        repository=FORK_REPOSITORY, event_name="push", action="", merged=False,
        base_ref="release", base_repository=FORK_REPOSITORY, prerelease_allowed=False,
    )
    assert_asset_set(list(asset_names("0.24.6")), "0.24.6")
    assert should_mark_latest(
        lane="b", base_version="0.24.6", tag="v0.24.6-b1", releases=[], source_tag="v0.24.6-a1"
    )
    print("fork-release-policy selftest: ok")


if __name__ == "__main__":
    _main()
