#!/usr/bin/env python3
"""One read-only parity job's bounded composition.

Inputs are all absolute paths/values supplied by the caller's job. There is no
network client, no token inheritance, no product-repository write, no generic
packager dependency and no third-party runtime service. Nothing here executes
downloaded content: the real consumer's Node driver is spawned with a fixed
argv, and `gate.py` consumes only its JSON output.

There is exactly ONE composition/validation algorithm. `mode` selects the
identity parser (production exact tag or explicit PR rehearsal) and where its
result is written: production writes `<report-out>/parity.json` only, rehearsal
writes `<report-out>/rehearsal.json` only. Failure writes no success report and
never reuses a stale pre-existing one. The caller owns the upstream artifact
downloads and the report upload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import identity
import rehearsal
import report
import zipio

PRODUCTION = "production"
PR_REHEARSAL = "pr-rehearsal"


def _read(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_mode_identity(values: dict, mode: str) -> dict:
    """The only identity branch in the validation algorithm."""
    if mode == PRODUCTION:
        return identity.parse_identity(values)
    if mode == PR_REHEARSAL:
        return rehearsal.parse_identity(values)
    raise report.Refuse(f"unknown mode: {mode!r}")


def check_metadata(meta: dict, ident: dict, role: str, mode: str) -> None:
    if mode == PR_REHEARSAL:
        rehearsal.check_artifact_metadata(meta, ident, role)
    else:
        identity.check_artifact_metadata(meta, ident, role)


def _check_outer(path: Path, ident: dict, role: str, meta_path: Path | None,
                 mode: str) -> dict:
    """Bind the outer Actions archive bytes AND its REST metadata row."""
    blob = _read(path)
    got = _sha(blob)
    if got != ident[f"{role}-artifact-sha256"]:
        raise report.Refuse(f"{role} outer archive bytes do not match the trusted digest")
    if meta_path is None:
        raise report.Refuse(f"{role} artifact REST metadata is required")
    meta = identity.json_loads(_read(meta_path).decode("utf-8"))
    check_metadata(meta, ident, role, mode)
    if meta["size_in_bytes"] != len(blob):
        raise report.Refuse(f"{role} outer archive size differs from the REST row")
    return {"sha256": got, "bytes": len(blob)}


def _web_carrier(outer: Path, name: str) -> bytes:
    """Web outer archive: exactly one flat, descriptor-safe product ZIP."""
    return zipio.read_flat_carrier(_read(outer), name,
                                   max_total=zipio.MAX_GZIP_BYTES + 64 * 1024 * 1024)


def _lite_carrier(outer: Path, version: str) -> tuple[dict, dict]:
    """Lite outer archive: exactly the reviewed four descriptor-safe files."""
    members = zipio.read_named_carrier(
        _read(outer), zipio.lite_carrier_names(version),
        max_total=64 * 1024 * 1024)
    return members, {"zip-sha256": _sha(members[f"photocraft-lite-{version}.zip"])}


def _prepare_consumer(checkout: Path, lock: Path) -> dict:
    """Verify the exact public pinned consumer checkout and its lockfile."""
    with (checkout / "package.json").open("rb") as f:
        package = f.read()
    lock_bytes = _read(lock)
    if _sha(package) != identity.CONSUMER_PACKAGE_SHA256:
        raise report.Refuse("consumer package.json is not the reviewed LF Git blob")
    if _sha(lock_bytes) != identity.CONSUMER_LOCK_SHA256:
        raise report.Refuse("consumer lockfile is not the reviewed LF Git blob")
    doc = identity.json_loads(lock_bytes.decode("utf-8"))
    if doc.get("lockfileVersion") != 2:
        raise report.Refuse("consumer lockfileVersion is not the reviewed value")
    head = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=False)
    if head.returncode != 0 or head.stdout.strip() != identity.CONSUMER_COMMIT:
        raise report.Refuse("consumer checkout is not the exact pinned commit")
    # Exactly the key names the real Node driver writes (parity.mjs).
    return {"head": identity.CONSUMER_COMMIT,
            "packageSha256": _sha(package), "lockSha256": _sha(lock_bytes),
            "packageName": "ag-psd", "packageVersion": "34.2.6",
            "lockfileVersion": 2, "canvasVersion": "3.1.0"}


def _dist_sha(checkout: Path) -> str:
    """Hash the reviewed built consumer dist files, in a fixed order."""
    files = ("dist/renderer/photocraft/wasm.js",
             "dist/renderer/photocraft/wasmRuntime.js",
             "dist/renderer/photocraft/wasmPatch.js",
             "dist/index.js", "initialize-canvas.js",
             "test/photocraft-web/verify.mjs")
    h = hashlib.sha256()
    for rel in files:
        data = _read(checkout / rel)
        h.update(rel.encode("utf-8"))
        h.update(data)
    return h.hexdigest()


def _prepare_out(out: Path, mode: str) -> Path:
    """No stale success report may survive into this run's output."""
    target = out / (rehearsal.REHEARSAL_FILE if mode == PR_REHEARSAL else "parity.json")
    out.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise report.Refuse(f"report-out already contains {target.name}; use a fresh directory")
    return target


def _clean_out(out: Path, mode: str) -> None:
    """Remove ONLY this run's own success report, never user/caller files."""
    name = rehearsal.REHEARSAL_FILE if mode == PR_REHEARSAL else "parity.json"
    target = out / name
    if target.is_file():
        target.unlink()


def compose(a, mode: str) -> dict:
    """The single production/rehearsal composition and validation path."""
    values = identity.json_loads(_read(Path(a.identity)).decode("utf-8"))
    ident = parse_mode_identity(values, mode)
    web_outer, lite_outer = Path(a.web_outer), Path(a.lite_outer)
    web_meta_path, lite_meta_path = Path(a.web_metadata), Path(a.lite_metadata)
    consumer, fixtures = Path(a.consumer), Path(a.fixtures)
    scratch, out = Path(a.scratch), Path(a.report_out)
    target = _prepare_out(out, mode)
    try:
        _check_outer(web_outer, ident, "web", web_meta_path, mode)
        _check_outer(lite_outer, ident, "lite", lite_meta_path, mode)
        web_zip = _web_carrier(web_outer, ident["web-zip-name"])
        lite_members, lite_carrier = _lite_carrier(lite_outer, ident["version"])
        lite_zip = lite_members[f"photocraft-lite-{ident['version']}.zip"]
        carrier = identity.check_lite_carrier(
            lite_members, ident["version"], ident["head"], ident["tree"],
            ident.get("merge-sha", ident["head"]), ident["run-id"],
            ident["run-attempt"], ident["lite-artifact-name"])
        if carrier["zip-sha256"] != lite_carrier["zip-sha256"]:
            raise report.Refuse("Lite carrier digest chain is inconsistent")
        web_wasm, web_info = zipio.restore_web(web_zip, ident["version"],
                                               max_wasm=zipio.MAX_GZIP_BYTES)
        lite_wasm, lite_info = zipio.read_lite_zip(lite_zip, ident["version"])
        identity.check_cli_acceptance(
            identity.json_loads(lite_members["verification.json"].decode("utf-8")),
            lite_zip, ident["version"])
        consumer_id = _prepare_consumer(consumer, Path(a.consumer_lock))
        dist_sha = _dist_sha(consumer)
        digests = {
            "web-artifact-sha256": ident["web-artifact-sha256"],
            "lite-artifact-sha256": ident["lite-artifact-sha256"],
            "web-zip-sha256": _sha(web_zip),
            "lite-zip-sha256": _sha(lite_zip),
            "web-wasm-sha256": _sha(web_wasm),
            "lite-wasm-sha256": _sha(lite_wasm),
        }
        if digests["lite-zip-sha256"] != carrier["zip-sha256"] or \
                digests["lite-wasm-sha256"] != lite_info["wasm-sha256"]:
            raise report.Refuse("Lite product ZIP/module is not its verified carrier")
        if digests["web-wasm-sha256"] != web_info["wasm-sha256"]:
            raise report.Refuse("restored Web module differs from the digest chain")
        # The caller supplies the isolated work/scratch directories.
        scratch.mkdir(parents=True, exist_ok=True)
        kit_json = scratch / "kit.json"
        probe_json = scratch / "abi-probe.json"
        cmd = ["node",
               os.path.join(os.path.dirname(os.path.abspath(__file__)), "parity.mjs"),
               "--web-zip", str(scratch / "web.zip"),
               "--lite-zip", str(scratch / "lite.zip"),
               "--consumer", str(consumer),
               "--inputs", str(fixtures),
               "--out", str(scratch),
               "--version", ident["version"],
               "--expected-web-sha256", digests["web-wasm-sha256"],
               "--expected-lite-sha256", digests["lite-wasm-sha256"],
               "--json", str(kit_json)]
        if a.fonts_dir:
            cmd += ["--fonts-dir", str(Path(a.fonts_dir)),
                    "--compat-toml", str(Path(a.compat_toml))]
        # Write only the two bounded product ZIPs to the caller's scratch dir.
        (scratch / "web.zip").write_bytes(web_zip)
        (scratch / "lite.zip").write_bytes(lite_zip)
        run = subprocess.run(cmd, capture_output=True, text=True, check=False,
                             timeout=60 * 60)
        (scratch / "parity-stdout.txt").write_text(run.stdout, encoding="utf-8")
        (scratch / "parity-stderr.txt").write_text(run.stderr, encoding="utf-8")
        if run.returncode != 0:
            raise report.Refuse(f"real consumer driver exited {run.returncode}: {run.stderr[-2000:]}")
        kit = identity.json_loads(_read(kit_json).decode("utf-8"))
        kit_consumer = kit.get("consumer")
        if not isinstance(kit_consumer, dict) or any(
                kit_consumer.get(k) != v for k, v in consumer_id.items()):
            raise report.Refuse("kit consumer identity differs from the prepared checkout")
        if kit.get("assertionNames") != list(report.REQUIRED_ASSERTIONS):
            raise report.Refuse("kit does not declare the exact 20 real assertions")
        checks = kit.get("checks")
        if not isinstance(checks, list) or any(
                not isinstance(c, dict) or c.get("pass") is not True for c in checks):
            raise report.Refuse("real consumer diagnostic has a failed check")
        names = [c.get("name") for c in checks]
        if any(n not in names for n in report.REQUIRED_ASSERTIONS):
            raise report.Refuse("real consumer diagnostic lacks an assertion check")
        restore = {"format": web_info["format"], "parts": len(web_info["parts"]),
                   "lite-marker": web_info["lite-marker"],
                   "wasm-sha256": web_info["wasm-sha256"],
                   "gzip-sha256": web_info["gzip-sha256"],
                   "parts-file": web_info["parts-file"]}
        (scratch / "digests.json").write_bytes(report.canonical_bytes(digests))
        (scratch / "restore.json").write_bytes(report.canonical_bytes(restore))
        # The fixed-consumer ABI probe MUST really run; its two `ok`s, input
        # digest and consumer HEAD are checked from JSON, never its exit alone.
        probe = ["node",
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "abi-probe.mjs"),
                 "--consumer", str(consumer),
                 "--web-wasm", str(scratch / "web.wasm"),
                 "--json", str(probe_json)]
        (scratch / "web.wasm").write_bytes(web_wasm)
        pr = subprocess.run(probe, capture_output=True, text=True, check=False,
                            timeout=20 * 60)
        gate = [sys.executable,
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "gate.py"),
                "gate", "--identity", str(Path(a.identity).resolve()),
                "--mode", mode,
                "--kit", str(kit_json),
                "--digests", str(scratch / "digests.json"),
                "--restore", str(scratch / "restore.json"),
                "--consumer-dist-sha256", dist_sha,
                "--probe", str(probe_json),
                "--probe-exit", str(pr.returncode),
                "--web-sha256", digests["web-wasm-sha256"],
                "--out", str(target)]
        g = subprocess.run(gate, capture_output=True, text=True, check=False)
        if g.returncode != 0:
            raise report.Refuse(f"parity gate refused: {g.stderr.strip()}")
        return {"mode": mode, "target": str(target), "digests": digests,
                "carrier": carrier, "algorithm": {"passed": True}}
    except BaseException:
        _clean_out(out, mode)
        raise


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=(PRODUCTION, PR_REHEARSAL), default=PRODUCTION)
    p.add_argument("--identity", required=True)
    p.add_argument("--web-outer", required=True)
    p.add_argument("--lite-outer", required=True)
    p.add_argument("--web-metadata", required=True)
    p.add_argument("--lite-metadata", required=True)
    p.add_argument("--consumer", required=True)
    p.add_argument("--consumer-lock", required=True)
    p.add_argument("--fixtures", required=True)
    p.add_argument("--fonts-dir")
    p.add_argument("--compat-toml")
    p.add_argument("--scratch", required=True)
    p.add_argument("--report-out", required=True)
    a = p.parse_args(argv)
    if bool(a.fonts_dir) != bool(a.compat_toml):
        print("lite parity acceptance refused: --fonts-dir and --compat-toml go together",
              file=sys.stderr)
        return 1
    try:
        result = compose(a, a.mode)
        print(f"lite parity acceptance passed ({result['mode']})")
        return 0
    except (identity.Refuse, rehearsal.Refuse, report.Refuse, zipio.Refuse,
            OSError, ValueError, KeyError, TypeError, UnicodeError) as exc:
        print(f"lite parity acceptance refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
