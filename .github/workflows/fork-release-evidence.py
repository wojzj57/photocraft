#!/usr/bin/env python3
"""Build or verify the 6-deliverable evidence record for one fork release.

Usage:
  fork-release-evidence.py build <asset-dir> <out-file> <tag> <version> <base-version> <lane> <commit>
  fork-release-evidence.py verify <asset-dir> <evidence-file> <tag> <lane> <commit>
  fork-release-evidence.py notes <evidence-file> [source-tag] [run-url]

`build` runs in the verify job on a clean runner after downloading every
artifact; `verify` re-checks the exact bytes immediately before publication.
Neither command writes to GitHub.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

def _load_policy():
    import importlib.util

    spec = importlib.util.spec_from_file_location("fork_release_policy", Path(__file__).with_name("fork-release-policy.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


policy = _load_policy()


def main() -> None:
    args = sys.argv[1:]
    if not args:
        policy.fail("Usage: fork-release-evidence.py <build|verify|notes> ...")
    command = args[0]
    if command == "build" and len(args) == 8:
        directory, out, tag, version, base_version, lane, commit = Path(args[1]), Path(args[2]), *args[3:8]
        evidence = policy.build_evidence(
            directory, tag=tag, version=version, base_version=base_version, commit=commit, lane=lane
        )
        with open(out, "w", encoding="utf-8") as f:
            json.dump(evidence, f, indent=2, sort_keys=True)
            f.write("\n")
        print(f"Wrote {out} for {tag}: {len(evidence['assets'])} assets")
        return
    if command == "verify" and len(args) == 6:
        directory, path, tag, lane, commit = Path(args[1]), Path(args[2]), *args[3:6]
        with open(path, encoding="utf-8") as f:
            evidence = json.load(f)
        assets = policy.assert_evidence(evidence, directory, commit=commit, tag=tag, lane=lane)
        print(f"Evidence verified for {tag}: {len(assets)} assets match their digests and sizes")
        return
    if command == "notes" and len(args) in (2, 3, 4):
        with open(Path(args[1]), encoding="utf-8") as f:
            evidence = json.load(f)
        source_tag = args[2] if len(args) > 2 else ""
        run_url = args[3] if len(args) > 3 else ""
        sys.stdout.write(
            policy.build_release_notes(
                version=evidence["version"],
                commit=evidence["commit"],
                lane=evidence["lane"],
                assets=evidence["assets"],
                source_tag=source_tag,
                run_url=run_url,
            )
        )
        return
    policy.fail("Usage: fork-release-evidence.py <build|verify|notes> ...")


if __name__ == "__main__":
    main()
