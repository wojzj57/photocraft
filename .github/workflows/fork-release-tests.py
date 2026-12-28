#!/usr/bin/env python3
"""Offline end-to-end tests for the fork release scripts (no network, no GitHub writes).

Exercises the exact commands the workflows run: policy selftest, plan with a
fake release list, evidence build/verify/notes, publish verify, and the
promotion digest check. Run with `python3 .github/workflows/fork-release-tests.py`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
import importlib.util

_spec = importlib.util.spec_from_file_location("fork_release_policy", HERE / "fork-release-policy.py")
policy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(policy)

PYTHON = sys.executable


def run(*args: str, env: dict | None = None, cwd: Path | None = None, quiet: bool = False) -> str:
    e = dict(os.environ)
    e.update(env or {})
    kw = {} if quiet else {}
    if quiet:
        kw["stderr"] = subprocess.DEVNULL
    return subprocess.check_output([PYTHON, *map(str, args)], text=True, env=e, cwd=cwd or HERE, **kw)


def main() -> None:
    version = "0.24.6"
    base = version
    a_version, b_version = f"{base}-a11", f"{base}-b2"
    a_tag, b_tag = f"v{a_version}", f"v{b_version}"
    commit = "a" * 40
    run(HERE / "fork-release-policy.py", "selftest")
    run(HERE / "fork-release-lite-tests.py")

    # Publishing requires the merged PR ref or a manual promotion on release.
    for event in ("pull_request", "workflow_dispatch"):
        context = dict(
            repository=policy.FORK_REPOSITORY, event_name=event,
            server_url="https://github.com", api_url="https://api.github.com",
        )
        policy.assert_event_context(**context, ref="refs/heads/release")
        for ref in ("refs/heads/main", "refs/pull/13/merge", "refs/tags/v0.24.6"):
            try:
                policy.assert_event_context(**context, ref=ref)
            except ValueError:
                pass
            else:
                raise AssertionError(f"{event} allowed publication from {ref}")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        assets = root / "assets"
        assets.mkdir()
        for name in policy.asset_names(version):
            (assets / name).write_bytes(f"content of {name}".encode() * 7)
        evidence = root / "evidence.json"
        out = run(
            HERE / "fork-release-evidence.py", "build", assets, evidence, a_tag, a_version, version, "a", commit
        )
        assert "7 assets" in out, out
        data = json.loads(evidence.read_text())
        assert data["tag"] == a_tag and data["lane"] == "a" and data["commit"] == commit
        assert set(data["assets"]) == set(policy.asset_names(version))

        # --verify-only-equivalent: evidence verify and publish verify (no writes).
        out = run(HERE / "fork-release-evidence.py", "verify", assets, evidence, a_tag, "a", commit)
        assert "7 assets match" in out, out
        out = run(HERE / "fork-release-publish.py", "verify", "a", assets, evidence, a_tag, commit)
        assert json.loads(out)["tag"] == a_tag

        notes = run(HERE / "fork-release-evidence.py", "notes", evidence, "", "https://example.test/run/1")
        assert a_version in notes and commit in notes and "Build run:" in notes
        assert "| `photocraft.exe` |" in notes

        # A changed byte must fail verification (the a/b digest contract).
        original = (assets / "photocraft.exe").read_bytes()
        (assets / "photocraft.exe").write_bytes(original + b"x")
        try:
            run(HERE / "fork-release-evidence.py", "verify", assets, evidence, a_tag, "a", commit)
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("a changed asset passed evidence verification")
        (assets / "photocraft.exe").write_bytes(original)

        # An extra asset must fail publish verification; evidence verify alone
        # only checks the contract members, so the exact-set check belongs here.
        (assets / "extra.txt").write_text("surprise")
        try:
            run(HERE / "fork-release-publish.py", "verify", "a", assets, evidence, a_tag, commit)
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("an extra asset passed the publish verification")
        (assets / "extra.txt").unlink()

        # b-series: same bytes, new tag/lane, and an a source tag in the notes.
        b_evidence = root / "b-evidence.json"
        run(HERE / "fork-release-evidence.py", "build", assets, b_evidence, b_tag, b_version, version, "b", commit)
        b_notes = run(HERE / "fork-release-evidence.py", "notes", b_evidence, a_tag)
        assert a_tag in b_notes and b_version in b_notes
        out = run(HERE / "fork-release-publish.py", "verify", "b", assets, b_evidence, b_tag, commit, a_tag)
        assert json.loads(out)["lane"] == "b"

        # Publication without authorization is refused.
        try:
            run(
                HERE / "fork-release-publish.py", "publish", "a", assets, evidence, a_tag, commit,
                env={"PHOTOCRAFT_FORK_RELEASE_AUTHORIZED": ""},
            )
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("publish ran without authorization")

    # Pure policy relations the CI relies on.
    releases = [
        {"tag_name": f"v{base}-a9", "draft": False, "prerelease": True},
        {"tag_name": f"v{base}-a10", "draft": False, "prerelease": True},
    ]
    assert policy.next_release_number(lane="a", base_version=base, releases=releases) == 11
    assert policy.next_release_number(lane="b", base_version=base, releases=releases) == 1
    assert policy.should_mark_latest(
        lane="b", base_version=base, tag=b_tag, releases=[], source_tag=a_tag
    )
    assert not policy.should_mark_latest(
        lane="b", base_version=base, tag=b_tag,
        releases=[{"tag_name": f"v{base}-b3", "draft": False}], source_tag=a_tag,
    )
    policy.assert_promotion_source(
        selected={"tag_name": a_tag, "draft": False, "prerelease": True},
        commit=commit, base_version=base, prerelease_verified=True,
    )
    try:
        policy.assert_promotion_source(
            selected={"tag_name": a_tag, "draft": True, "prerelease": True},
            commit=commit, base_version=base, prerelease_verified=False,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("a draft a release passed the promotion gate")
    print("fork-release-tests: ok")


if __name__ == "__main__":
    main()
