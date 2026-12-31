#!/usr/bin/env python3
"""Pure, offline-first data checks for the Fork's all-platform release.

Fork-release-specific CI tooling, not a packaging tool: it never builds, packs,
installs dependencies, executes untrusted content, or opens a network. Standard
library only (Python 3.11+). Three separate, pure responsibilities:

  validate_source(s, snapshot)   bind U/tag/T/M/F/Y, repository, R/B/J, job
                                 verdicts and Lite outputs to one approved
                                 production attempt; read only.
  build_inventory(s, snapshot, archives, parity_report=None)
                                 check the 12 non-Mac archive groups against the
                                 reviewed fixed 28-file matrix, build the global
                                 SHA256SUMS.txt and a reproducible plan.json.
  draft_plan(s, read_view, assets)
                                 from a *complete* read view of the Release
                                 list and assets, decide the minimal writes:
                                 zero for a complete draft, only missing assets
                                 for a partial one, zero plus a conflict for
                                 anything unknown, published or ambiguous.

`draft_plan` returns intentions only. `apply_draft_plan` is the sole function
that may call the injected transport's write methods; the default CLI path is
dry-run and never constructs a transport with write ability. No real HTTP
adapter is defined in this file. See test_fork_release.py and README.md.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import importlib.util as _ilu

# One std-lib-only inventory-side parity parser; never imports candidate code.
_spec = _ilu.spec_from_file_location(
    "parity_evidence", Path(__file__).with_name("parity_evidence.py"))
pe = _ilu.module_from_spec(_spec)
sys.modules["parity_evidence"] = pe
_spec.loader.exec_module(pe)

# ---------------------------------------------------------------------------
# Reviewed, fixed Fork release policy (never product/packaging policy).
# ---------------------------------------------------------------------------

REPOSITORY = "wojzj57/photocraft"
REPOSITORY_ID = "1416703228"
UPSTREAM_REPOSITORY = "storytold/photocraft"
WORKFLOW_PATH = ".github/workflows/fork-release.yml"
WORKFLOW_ID = "429831061"
ACTOR = "wojzj57"                 # original human operator (dispatch/trigger)
ACTOR_ID = "44139210"             # read-only checked with gh
ACTOR_TYPE = "User"
DRAFT_AUTHOR = "github-actions[bot]"  # GITHUB_TOKEN installation identity
DRAFT_AUTHOR_ID = "41898282"
DRAFT_AUTHOR_TYPE = "Bot"
CONSUMER_COMMIT = "28abc4eda40322866b55efbfd4f17d4e26c61f5e"
# Reviewed craft-common-actions workflow revision. It does not identify
# the two local callees, which resolve to the caller's own commit.
SHARED_PIN = "88148a57ef09ef407d73c0f385e04cc7f4c2720a"
SHARED_WORKFLOWS = "storytold/craft-common-actions/.github/workflows/"
# Separate reviewed LF definitions for the rehearsal's main anchor and
# the tag's own caller. A move of either file needs a new review.
MAIN_SHARED_LAYOUT = "50fca23391caf8adb8e575d605cfd2c1067fdb5200be9c19da34d3944b288ee9"
LOCAL_PLATFORM_LAYOUT = "a395a5bdba58da2ac7ee99de3f7834ff77d1871018de24dcfe26703a2547fd09"
TAG_LAYOUT = "345efa87847121a523deec9b123d31904bca3f6246564331d1a9d147d72a5723"
TAG_WORKFLOW = "Fork release artifacts"
PRODUCTION_ATTEMPT = "1"  # B is always 1; retries may only repeat the draft job
EVENT = "workflow_dispatch"

SHA256SUMS_NAME = "SHA256SUMS.txt"
MARKER_PREFIX = "<!-- fork-release-v1 "
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)$")
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
TAG_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$")

ARCHES_A = ("x86_64", "aarch64")
ARCHES_W = ("x64", "arm64")
_ARCH_GROUPS = {
    "release-windows-{W}": ("photocraft-{V}-windows-{W}.msi",
                            "photocraft-{V}-windows-{W}-portable.zip",
                            "photocraft-{V}-windows-{W}-symbols.zip"),
    "release-linux-{A}": ("photocraft-{V}-linux-{A}.AppImage",
                          "photocraft-{V}-linux-{A}.AppImage.zsync",
                          "photocraft-{V}-linux-{A}.deb",
                          "photocraft-{V}-linux-{A}.rpm",
                          "photocraft-{V}-linux-{A}.tar.gz"),
    "release-flatpak-{A}": ("photocraft-{V}-linux-{A}.flatpak",),
    "release-arch-{A}": ("photocraft-{V}-linux-{A}.pkg.tar.zst",),
    "release-freebsd-{A}": ("photocraft-{V}-freebsd-{A}.tar.gz",),
}
@dataclass(frozen=True)
class JobSet:
    """One explicit, exact job-name contract. No prefixes, no substrings.

    `expected` is the exact set of production job names in attempt B;
    `skipped` are exact names allowed to skip; `verdicts` are the required
    explicit successes; `write_job` is the LAST draft task of the same run;
    `upstream` are the jobs that must already be successful when that write
    task is running. An expanded workflow_call name is a literal string here.
    """
    label: str
    expected: frozenset
    skipped: frozenset
    verdicts: tuple
    write_job: str = "draft"
    upstream: frozenset = frozenset()


# HISTORICAL READ-ONLY SAMPLE ONLY. The 21 non-Mac attempt-1 names of completed
# run 48695652290, read-only checked with gh. Its `macos` was cancelled and
# `draft` skipped, so it is a sample for post-run inspection, never a write
# contract. The Fork now excludes the cancelled Fork macOS job entirely.
HISTORICAL_JOB_SET = JobSet(
    label="historical-48695652290-readonly",
    expected=frozenset({
        "validate", "credits / refresh", "parity", "inventory", "draft", "lite",
        "platforms / Git dependencies come from storytold", "platforms / version",
        "platforms / FreeBSD aarch64", "platforms / Linux riscv64", "platforms / Windows x64",
        "platforms / Web (wasm)", "platforms / Windows arm64", "platforms / FreeBSD x86_64",
        "platforms / Linux aarch64", "platforms / Linux x86_64", "platforms / Flatpak aarch64",
        "platforms / Flatpak x86_64", "platforms / Arch Linux x86_64",
        "platforms / Arch Linux aarch64",
    }),
    # The shared upstream workflow itself may still return its macOS universal
    # placeholder, but only as an exact completed/skipped row. It is never
    # required, never upstream of a write job and never accepted as a success.
    skipped=frozenset({
        "platforms / Server Linux ${{ matrix.arch }}", "platforms / macOS universal",
        "platforms / Draft GitHub Release",
    }),
    verdicts=("validate:success", "inventory:success", "parity:success"),
    write_job="draft",
    upstream=frozenset({"validate", "parity", "inventory", "lite"}),
)

# PROPOSED NEW-TASK CONTRACT, for the future separately reviewed workflow.
# The write job is NOT wired, so these expanded names are a strict
# offline contract to be independently reconciled with the final YAML before
# any dispatch. The Lite workflow_call jobs are expanded like the shared
# `platforms / ...` jobs; no broad `lite` prefix is ever accepted.
NEW_TASK_JOB_SET = JobSet(
    label="new-workflow-task-contract-v1",
    expected=frozenset({
        "validate", "credits / refresh", "parity", "inventory", "draft",
        "lite / Build Lite ZIP (read-only)",
        "lite / Verify downloaded artifact (independent)",
        "platforms / Git dependencies come from storytold", "platforms / version",
        "platforms / FreeBSD aarch64", "platforms / Linux riscv64", "platforms / Windows x64",
        "platforms / Web (wasm)", "platforms / Windows arm64", "platforms / FreeBSD x86_64",
        "platforms / Linux aarch64", "platforms / Linux x86_64", "platforms / Flatpak aarch64",
        "platforms / Flatpak x86_64", "platforms / Arch Linux x86_64",
        "platforms / Arch Linux aarch64",
    }),
    skipped=frozenset({
        "platforms / Server Linux ${{ matrix.arch }}", "platforms / macOS universal",
        "platforms / Draft GitHub Release",
    }),
    verdicts=("validate:success",
              "lite / Verify downloaded artifact (independent):success",
              "parity:success", "inventory:success"),
    write_job="draft",
    upstream=frozenset({"validate", "lite / Build Lite ZIP (read-only)",
                        "lite / Verify downloaded artifact (independent)", "parity",
                        "inventory", "credits / refresh"}),
)

# Historical aliases: the offline fixture and its 33 pure tests only.
EXPECTED_PRODUCTION_JOBS = HISTORICAL_JOB_SET.expected
EXPECTED_SKIPPED_JOBS = HISTORICAL_JOB_SET.skipped
REQUIRED_VERDICTS = HISTORICAL_JOB_SET.verdicts


@dataclass(frozen=True)
class TaskContext:
    """STRICT separation of a completed-run post-hoc check from a same-run task.

    `completed-run-readonly` inspects a finished run from another process.
    `same-run-write` is a trusted job of R itself; it requires an external,
    reviewed `approval_source` from the handoff record (never a GitHub API
    field) and an exact in-progress task. `phase` names the job's fixed
    checkpoint (inventory collection / draft / publisher final).
    """
    mode: str = "completed-run-readonly"
    job_set: JobSet = HISTORICAL_JOB_SET
    approval_source: str = ""
    phase: str = "publisher-final"

    @property
    def phase_job(self) -> str:
        return {"inventory-collection": "inventory",
                "inventory-readback": "inventory",
                "draft-entry": "draft"}.get(self.phase, "")



# The local callee itself names its jobs "platforms / ...". GitHub also
# prefixes each with the caller ID. This dispatch has no draft or skip rows.
TAG_JOBS = JobSet(
    label="fork-tag-read-only-v1", write_job="", skipped=frozenset(),
    expected=frozenset({
        "validate", "credits / refresh", "parity", "inventory",
        "lite / Build Lite ZIP (read-only)",
        "lite / Verify downloaded artifact (independent)",
        *("platforms / platforms / " + role for role in (
            "version", "Git dependencies come from storytold", "Windows x64",
            "Windows arm64", "Linux x86_64", "Linux aarch64", "Linux riscv64",
            "Web (wasm)", "FreeBSD x86_64", "FreeBSD aarch64", "Arch Linux x86_64",
            "Arch Linux aarch64", "Flatpak x86_64", "Flatpak aarch64")),
    }),
    # Only these upstream results go into the report. All 20 roles are
    # independently checked, including inventory after the run finishes.
    verdicts=("validate:success", "credits / refresh:success",
              "lite / Verify downloaded artifact (independent):success",
              "parity:success"))
TAG_COLLECTION = TaskContext("same-run-readonly", TAG_JOBS, phase="inventory-collection")
TAG_READBACK = TaskContext("same-run-readonly", TAG_JOBS, phase="inventory-readback")
TAG_COMPLETE = TaskContext("completed-run-readonly", TAG_JOBS, phase="tag-completed")


def is_tag_reader(task) -> bool:
    return task is TAG_COLLECTION or task is TAG_READBACK or task is TAG_COMPLETE


# Three FIXED call points, never an input-supplied relaxed mode. The phase is
# supplied by the reviewed caller's fixed checkpoint, not by the run/candidate.
INVENTORY_COLLECTION = TaskContext(mode="same-run-write",
                                   job_set=NEW_TASK_JOB_SET,
                                   approval_source="inventory-collection",
                                   phase="inventory-collection")
SAME_RUN_DRAFT = TaskContext(mode="same-run-write", job_set=NEW_TASK_JOB_SET,
                             approval_source="same-run-draft", phase="draft-entry")
# Publisher final: a NEW completed flow's post-run read-only check. It uses
# the exact future contract and four verdicts, never the historical 48695652290
# sample. A completed run can only have a legitimately FAILED first draft when
# a real draft-only retry at J>1 superseded it; mixed retries are refused by
# validate_source. No approval source: this is a post-run read-only check.
PUBLISHER_FINAL = TaskContext(mode="completed-run-readonly",
                              job_set=NEW_TASK_JOB_SET,
                              phase="publisher-final")


# EXPLICIT NO-PUBLISH REHEARSAL, for the exact caller/ref in
# fork-platforms-rehearsal.yml only. GitHub expands workflow_call job names
# with the caller's job name, so the 17 names below are exact expanded
# strings, never prefixes to strip. This is a completed-run READ-ONLY
# inspection contract: it creates/adopts/releases NOTHING and is NEVER a
# production publish source. All other callers keep their own admission.
REHEARSAL_JOB_SET = JobSet(
    label="fork-platforms-rehearsal-explicit-no-release-v1",
    expected=frozenset({
        "Verify rehearsal scope and human selection",
        "Refresh contributor snapshot (read-only) / refresh",
        "Read-only platform build (explicit rehearsal) / platforms / version",
        "Read-only platform build (explicit rehearsal) / platforms / Git dependencies come from storytold",
        "Read-only platform build (explicit rehearsal) / platforms / Windows x64",
        "Read-only platform build (explicit rehearsal) / platforms / Windows arm64",
        "Read-only platform build (explicit rehearsal) / platforms / Linux x86_64",
        "Read-only platform build (explicit rehearsal) / platforms / Linux aarch64",
        "Read-only platform build (explicit rehearsal) / platforms / Linux riscv64",
        "Read-only platform build (explicit rehearsal) / platforms / Web (wasm)",
        "Read-only platform build (explicit rehearsal) / platforms / FreeBSD x86_64",
        "Read-only platform build (explicit rehearsal) / platforms / FreeBSD aarch64",
        "Read-only platform build (explicit rehearsal) / platforms / Arch Linux x86_64",
        "Read-only platform build (explicit rehearsal) / platforms / Arch Linux aarch64",
        "Read-only platform build (explicit rehearsal) / platforms / Flatpak x86_64",
        "Read-only platform build (explicit rehearsal) / platforms / Flatpak aarch64",
        "Lite read-only build (independent) / Build Lite ZIP (read-only)",
        "Lite read-only build (independent) / Verify downloaded artifact (independent)",
        "Compare full Web and Lite (read-only)",
        "Collect inventory carrier (read-only)",
    }),
    skipped=frozenset(),
    # Five explicit successes derived from the real jobs snapshot; the gate
    # name and one Lite verify job are among them. No draft/write job exists.
    verdicts=("Verify rehearsal scope and human selection:success",
              "Refresh contributor snapshot (read-only) / refresh:success",
              "Lite read-only build (independent) / Verify downloaded artifact (independent):success",
              "Read-only platform build (explicit rehearsal) / platforms / version:success",
              "Read-only platform build (explicit rehearsal) / platforms / Git dependencies come from storytold:success"),
    write_job="",           # NO write task in this no-publish rehearsal
    upstream=frozenset(),
)
assert len(REHEARSAL_JOB_SET.expected) == 20
assert all(v.split(":")[0] in REHEARSAL_JOB_SET.expected for v in REHEARSAL_JOB_SET.verdicts)

# Dedicated READ-ONLY rehearsal context; never a publish/same-run-write task.
REHEARSAL_READ_TASK = TaskContext(mode="completed-run-readonly",
                                  job_set=REHEARSAL_JOB_SET,
                                  phase="publisher-final")


COMPLETED_RUN_TASK = TaskContext()  # historical read-only sample ONLY
SAME_RUN_WRITE_JOB_SET = NEW_TASK_JOB_SET
# The seven named PSD cases owned by the product's verify.mjs, and the
# consumer/ABI assertions a real parity.json must record per case.
PARITY_CASE_NAMES = ("blue", "red", "OLD", "NEW", "shadow", "bevel", "adjustments")
PARITY_CASE_FIELDS = ("psd-sha256", "lite-png-sha256", "web-png-sha256",
                      "rgba-sha256", "different-pixels", "max-channel-delta")
PARITY_ASSERTIONS = ("visibility-toggle", "uncached-text-redraw", "text-bounds",
                     "font-registration", "reuse-after-error", "abi-interface-version",
                     "abi-engine-version", "raw-size", "gzip9-size", "brotli-q11-size")
# The producing side's frozen report.py requires all twenty assertions for a
# formal release report; the inventory must be at least as strict, never a
# permissive subset that would accept a report the generator refuses.
PARITY_EXTRA_ASSERTIONS = ("public-factory-web", "public-factory-lite",
                           "runtime-web", "runtime-lite", "no-lite-marker-on-web",
                           "lite-marker-on-lite", "full-web-private-abi",
                           "consumer-smoke", "compiled-module-web",
                           "compiled-module-lite")
PARITY_REQUIRED_ASSERTIONS = PARITY_ASSERTIONS + PARITY_EXTRA_ASSERTIONS


class Refuse(Exception):
    """A check failed: stop, keep existing remote state, write nothing."""


def workflow_bytes(contents: dict) -> bytes:
    """Decode and bind the exact fork-release.yml returned by a pinned GET."""
    if not isinstance(contents, dict) or contents.get("path") != WORKFLOW_PATH:
        raise Refuse("workflow contents is not the reviewed path")
    sha = contents.get("sha")
    if not isinstance(sha, str) or not SHA1_RE.fullmatch(sha):
        raise Refuse("workflow contents has no real blob SHA")
    if contents.get("encoding") != "base64" \
            or not isinstance(contents.get("content"), str):
        raise Refuse("workflow contents has no reviewed base64 content")
    # The ref belongs to the verified GET request, never its response.
    if "ref" in contents:
        raise Refuse("workflow contents carries an invented top-level ref")
    size = contents.get("size")
    if contents.get("type") != "file" or type(size) is not int or size <= 0:
        raise Refuse("workflow contents must declare a file with a positive byte size")

    # The Contents API wraps at 60 columns and terminates every line with LF.
    # Accept compact Base64 too, but never discard other whitespace.
    encoded = contents["content"]
    if "\n" in encoded:
        if not encoded.endswith("\n"):
            raise Refuse("workflow contents base64 has no final LF")
        lines = encoded[:-1].split("\n")
        if not 1 <= len(lines[-1]) <= 60 or any(len(line) != 60 for line in lines[:-1]):
            raise Refuse("workflow contents base64 has invalid line lengths")
        encoded = "".join(lines)
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise Refuse("workflow contents base64 is malformed")
    # Strict decoding alone can accept nonzero pad bits or redundant padding.
    if base64.b64encode(blob).decode("ascii") != encoded:
        raise Refuse("workflow contents base64 is not canonical")
    if len(blob) != size:
        raise Refuse("workflow contents byte count differs from its declared size")
    h = hashlib.sha1()
    h.update(b"blob " + str(len(blob)).encode() + b"\0")
    h.update(blob)
    if not blob or h.hexdigest() != sha:
        raise Refuse("workflow contents blob bytes differ from its SHA")
    return blob


def release_shared_pin(contents: dict, *, main: bool) -> str:
    # The integrated caller can also be the rehearsal's main anchor.
    # Its platforms are local. The older four-job layout remains F-only.
    if hashlib.sha256(workflow_bytes(contents)).hexdigest() == TAG_LAYOUT:
        return _release_pin(contents, main=False, local_layout=TAG_LAYOUT)
    return _release_pin(contents, main=main, local_layout=LOCAL_PLATFORM_LAYOUT)


def _release_pin(contents: dict, *, main: bool, local_layout: str) -> str:
    """Check the entire reviewed declaration, then each job-level uses target."""
    blob = workflow_bytes(contents)
    digest = hashlib.sha256(blob).hexdigest()
    if main and digest == MAIN_SHARED_LAYOUT:
        platform = SHARED_WORKFLOWS + "release.yml@" + SHARED_PIN
    elif not main and digest == local_layout:
        platform = "./.github/workflows/fork-platforms.yml"
    else:
        raise Refuse("unreviewed fork release workflow definition")
    # The full-file pin above fixes job boundaries and order. Do not
    # interpret arbitrary YAML or count a step-level action as a workflow.
    calls = re.findall(r"^    uses: (.+)$", blob.decode("utf-8"), re.MULTILINE)
    if calls != [SHARED_WORKFLOWS + "refresh-contributors.yml@" + SHARED_PIN,
                 platform, "./.github/workflows/lite.yml"]:
        raise Refuse("release workflow calls differ from the reviewed roles")
    return calls[0].rsplit("@", 1)[1]


def check_workflow_calls(rows, *, head: str, ref: str, shared_pin: str) -> None:
    """The current attempt must resolve exactly credits, platforms and Lite."""
    _check_sha(head)
    if shared_pin != SHARED_PIN or not isinstance(rows, list) or len(rows) != 3:
        raise Refuse("missing or unreviewed reusable workflow evidence")
    expected = [{"path": SHARED_WORKFLOWS + "refresh-contributors.yml@" + shared_pin,
                 "sha": shared_pin}]
    for name in ("fork-platforms.yml", "lite.yml"):
        expected.append({"path": f"{REPOSITORY}/.github/workflows/{name}@{head}",
                         "sha": head, "ref": ref})
    if any(row not in rows for row in expected):
        raise Refuse("referenced workflows differ from the reviewed roles or revisions")


def _check_version(v) -> None:
    if not isinstance(v, str) or not SEMVER_RE.fullmatch(v):
        raise Refuse(f"invalid SemVer version: {v!r}")


def _check_sha(v) -> None:
    if not isinstance(v, str) or not SHA1_RE.fullmatch(v):
        raise Refuse(f"invalid 40-digit Git SHA: {v!r}")


def _check_sha256(v) -> None:
    if not isinstance(v, str) or not SHA256_RE.fullmatch(v):
        raise Refuse(f"invalid bare SHA256: {v!r}")


def _check_decimal(v) -> None:
    if not isinstance(v, str) or not DECIMAL_RE.fullmatch(v):
        raise Refuse(f"invalid canonical decimal ID: {v!r}")


# WIRING-26 §4 / §6.3: frozen Lite acceptance contract. The 49 WASM checks,
# 32 CLI checks and 15 negative cases are exact, unique names/labels from the
# reviewed packaging/lite/cli/contract.json and verify.mjs names. They are
# static reviewed data, NEVER read from a candidate artifact or untrusted
# source at runtime; an exact-set comparison prevents a shortened, duplicated
# or same-count-substituted self-consistent report.
LITE_WASM_CHECK_NAMES = frozenset({
    "generated glue and both type files exist",
    "glue imports the expected _bg.wasm namespace",
    "final module has the Lite marker export",
    "final module has only the three allowed imports",
    "generated glue initSync succeeds", "interface_version() === 1",
    "generated glue async default init succeeds", "Engine.version() === 1",
    "built-in font set (Inter, unknown families)",
    "register_font(Inter-Regular.ttf) returns non-empty families",
    "register_font(Inter-Medium.ttf) returns non-empty families",
    "register_font(Inter-SemiBold.ttf) returns non-empty families",
    "register_font(JetBrainsMono-Regular.ttf) returns non-empty families",
    "a second Engine has its own built-in set",
    "non-built-in font probe registered on one Engine only",
    "ordinary import error on the registered Engine is reported",
    "font isolation survives an ordinary error",
    "local legal sample fixtures available",
    "blue is blue-dominant and red is red-dominant, RGBA differ",
    "OLD vs NEW text redraw changes pixels",
    "damaged input rejected by both entry points: truncated 11 bytes",
    "damaged input rejected by both entry points: truncated 7 bytes",
    "damaged input rejected by both entry points: truncated 6 bytes",
    "damaged input rejected by both entry points: PNG magic",
    "damaged input rejected by both entry points: garbage 8 bytes",
    "damaged input rejected by both entry points: empty input",
    "Engine reusable after ordinary errors", "disable() rejects further work",
    *("render_png(%s) PNG bytes identical to reference" % n
      for n in PARITY_CASE_NAMES),
    *("render_png(%s) decoded RGBA identical to reference" % n
      for n in PARITY_CASE_NAMES),
    *("text_bounds(%s) JSON version 1" % n for n in PARITY_CASE_NAMES),
})

LITE_CLI_CHECK_NAMES = frozenset({
    "--version prints the product version", "--help documents all public commands",
    "text-bounds prints Engine JSON from any cwd",
    "text-bounds accepts a repeatable --font", "text-bounds accepts repeated --font",
    "render writes the PNG from any cwd", "render refuses an existing output",
    "render refuses input == output", "render accepts repeated --font",
    "platform launcher runs the CLI from another cwd",
    "platform launcher forwards a nonzero exit",
    "negative no arguments reports usage", "negative unknown command reports usage",
    "negative unknown option reports usage", "negative missing -o reports usage",
    "negative trailing -o reports usage", "negative missing -o value reports usage",
    "negative missing --font value reports usage",
    "negative single-dash option value reports usage",
    "negative unknown single-dash option reports usage",
    "negative extra argument reports usage", "negative missing input reports input",
    "negative bad PSD reports input", "negative bad font reports font",
    "negative missing font reports font",
    "negative output in a missing directory reports output",
    "no half-written output was left behind", "original inputs survived negative cases",
    "node photocraft-lite.mjs works from the package directory",
    "POSIX launcher uses its script directory",
    "Windows wrapper forwards its exit code",
    "package.json is private, ESM and version-bound",
})

# (label, category, nonzero exit) of the 15 fixed negative CLI cases.
LITE_CLI_CASES = frozenset({
    ("no arguments", "usage", 1), ("unknown command", "usage", 1),
    ("unknown option", "usage", 1), ("missing -o", "usage", 1),
    ("trailing -o", "usage", 1), ("missing -o value", "usage", 1),
    ("missing --font value", "usage", 1),
    ("single-dash option value", "usage", 1),
    ("unknown single-dash option", "usage", 1),
    ("extra argument", "usage", 1), ("missing input", "input", 1),
    ("bad PSD", "input", 1), ("bad font", "font", 1),
    ("missing font", "font", 1),
    ("output in a missing directory", "output", 1),
})

# The packager is the TOOL, not the product: its version is a separate
# independent fact (0.1.0 for the real 0.24.6 package), and its real identity
# is four SHA256 digests plus a recipeId. There is NO packager.sha256.
LITE_PACKAGER_DIGEST_KEYS = ("kitSha256", "recipeSha256",
                             "adaptedLockSha256", "adaptedSourceSha256")
LITE_TOOL_VERSION = "0.1.0"
LITE_RECIPE_ID = "io-bytes-v1"
LITE_KIT_SHA256 = "e417c5ad6776dbcdf3120939f6d6a52e120f83bfda821001b18c3aac15b5c90a"
# Reviewed from packaging/lite/compat.toml (recipeSha256), NOT from a report.
LITE_RECIPE_SHA256 = "0c7ff0d54573a8d9fe9e20b4a1d6eea3c3910fd5b631240971990882e57877d5"
# Bounded read of ONE Lite artifact's four flat members: the real product ZIP
# is ~9 MiB; these caps are checked BEFORE any member is decompressed or read.
LITE_REPORT_BUDGET = 64 * 1024 * 1024
LITE_INNER_BUDGET = 64 * 1024 * 1024
LITE_JSON_BUDGET = 1024 * 1024
LITE_SIDECAR_BUDGET = 1024


def _check_named_checks(checks, want: frozenset, label: str) -> None:
    """Exact, unique, strictly-boolean all-pass check-name set."""
    if not isinstance(checks, list) or len(checks) != len(want) or \
            any(not isinstance(c, dict) or set(c) - {"name", "pass", "detail"}
                or c.get("pass") is not True
                or not isinstance(c.get("name"), str)
                for c in checks):
        raise Refuse(f"{label} checks are not a real all-pass list")
    if {c["name"] for c in checks} != want \
            or len({c["name"] for c in checks}) != len(checks):
        raise Refuse(f"{label} checks are not the exact reviewed name set")


def _check_packager(packager, source: dict, *, version: str) -> None:
    """Bound tool identity: exact tool version, four digests, recipeId.

    Real verification.json's packager.version is the TOOL version (0.1.0),
    NOT the product version, and it has no packager.sha256. The kit and
    recipe digests are frozen reviewed values from compat.toml, never a
    report's self-reported digest as an external trust anchor; the two
    adapted digests must also equal the report's own source record.
    """
    if not isinstance(packager, dict) or "sha256" in packager \
            or packager.get("version") != LITE_TOOL_VERSION \
            or packager.get("recipeId") != LITE_RECIPE_ID:
        raise Refuse("verification.json has no bound packager tool identity")
    for key in LITE_PACKAGER_DIGEST_KEYS:
        val = packager.get(key)
        if not isinstance(val, str) or not SHA256_RE.fullmatch(val):
            raise Refuse(f"verification.json packager.{key} is not a bare SHA256")
    if packager["kitSha256"] != LITE_KIT_SHA256 \
            or packager["recipeSha256"] != LITE_RECIPE_SHA256:
        raise Refuse("verification.json packager kit/recipe digest differs from compat.toml")
    if not isinstance(source, dict) or source.get("recipeId") != LITE_RECIPE_ID \
            or source.get("adaptedLockSha256") != packager["adaptedLockSha256"] \
            or source.get("adaptedSourceSha256") != packager["adaptedSourceSha256"]:
        raise Refuse("verification.json packager/source digests do not correspond")
    # Tool and product versions are independently verified facts; equality is
    # NOT required (and no product version is pinned to one frozen value).
    if not isinstance(version, str) or not version:
        raise Refuse("product version is not an independent reviewed value")


def _check_cli_acceptance(verification: dict, inner: dict, version: str) -> None:
    """Bind the top-level cliAcceptance record to the real 17-member ZIP.

    Pure parse/check: no member of the downloaded ZIP is executed. The report
    is not a trust anchor; every digest and the version must equal the bytes
    we independently read from the carrier and its product ZIP.
    """
    cli = verification.get("cliAcceptance")
    if not isinstance(cli, dict):
        raise Refuse("verification.json has no cliAcceptance record")
    if type(cli.get("schema")) is not int or cli["schema"] != 1 \
            or cli.get("version") != version:
        raise Refuse("cliAcceptance schema/version is not bound to this package")
    for key, name in (("wasmSha256", "ag-psd-photocraft_bg.wasm"),
                      ("packageJsonSha256", "package.json"),
                      ("entrySha256", "photocraft-lite.mjs"),
                      ("cmdSha256", "photocraft-lite.cmd"),
                      ("launcherSha256", "photocraft-lite")):
        val = cli.get(key)
        if not isinstance(val, str) or not SHA256_RE.fullmatch(val) \
                or val != hashlib.sha256(inner[name]).hexdigest():
            raise Refuse(f"cliAcceptance {key} does not match the real ZIP member")
    if cli.get("wasmSha256") != hashlib.sha256(inner["ag-psd-photocraft_bg.wasm"]).hexdigest():
        raise Refuse("cliAcceptance wasmSha256 differs from finalWasm")
    if cli.get("errors") != []:
        raise Refuse("cliAcceptance has errors")
    checks, cases, summary = cli.get("checks"), cli.get("cases"), cli.get("summary")
    _check_named_checks(checks, LITE_CLI_CHECK_NAMES, "cliAcceptance")
    if not isinstance(cases, list) or len(cases) != len(LITE_CLI_CASES) or \
            any(not isinstance(c, dict) or
                not isinstance(c.get("label"), str) or not c["label"].strip() or
                not isinstance(c.get("category"), str) or not c["category"].strip() or
                type(c.get("exit")) is not int or c["exit"] == 0
                for c in cases) or \
            {(c["label"], c["category"], c["exit"]) for c in cases} != LITE_CLI_CASES \
            or len({c["label"] for c in cases}) != len(cases):
        raise Refuse("cliAcceptance cases are not the exact reviewed negative set")
    total, passed, failed = (summary.get(k) if isinstance(summary, dict) else None
                             for k in ("total", "passed", "failed"))
    if any(type(x) is not int for x in (total, passed, failed)) or total <= 0 \
            or total != len(LITE_CLI_CHECK_NAMES) or total != len(checks) \
            or passed != total or failed != 0:
        raise Refuse("cliAcceptance summary is not a real integer all-pass record")


def _check_asset_name(name) -> None:
    if not isinstance(name, str) or not SAFE_NAME_RE.fullmatch(name) or name != name.strip():
        raise Refuse(f"invalid asset filename: {name!r}")
    if "\\" in name or "/" in name or ".." in name or "\n" in name:
        raise Refuse(f"unsafe asset filename: {name!r}")


def _utc(value) -> datetime:
    """Parse one real API timestamp as UTC; never compare calendar strings."""
    if not isinstance(value, str):
        raise Refuse("timestamp is not a string")
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if d.tzinfo is None:
            raise ValueError("no timezone")
        return d.astimezone(timezone.utc)
    except (TypeError, ValueError) as e:
        raise Refuse("invalid UTC timestamp") from e


def _json(text: str) -> dict:
    """Parse JSON, rejecting duplicate keys; booleans stay booleans, not 0/1."""
    def hook(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                raise Refuse(f"duplicate JSON key: {k!r}")
            d[k] = v
        return d
    return json.loads(text, object_pairs_hook=hook)


def expected_groups(version: str) -> dict[str, tuple[str, ...]]:
    """The 12 reviewed non-Mac archive groups -> their exact flat member names (26 files)."""
    _check_version(version)
    def fmt(t, a="", w=""):
        return t.replace("{V}", version).replace("{A}", a).replace("{W}", w)
    out: dict[str, tuple[str, ...]] = {}
    for name, members in _ARCH_GROUPS.items():
        arches = ARCHES_W if "{W}" in name else ARCHES_A
        for arch in arches:
            a, w = (arch, "") if "{A}" in name else ("", arch)
            out[fmt(name, a, w)] = tuple(fmt(m, a, w) for m in members)
    out["release-linux-riscv64"] = (f"photocraft-{version}-linux-riscv64.deb",
                                    f"photocraft-{version}-linux-riscv64.rpm",
                                    f"photocraft-{version}-linux-riscv64.tar.gz")
    out["release-web"] = (f"photocraft-web-{version}.zip",)
    # The Fork does not build, sign or release macOS packages. No macOS group
    # or asset belongs to the reviewed non-Mac inventory; a macOS artifact is
    # therefore an extra unnamed archive, never a mandatory or allowed one.
    assert len(out) == 12 and sum(len(v) for v in out.values()) == 26
    if any("macos" in n or "macos" in m for n, v in out.items() for m in v):
        raise AssertionError("macOS package must not enter the non-Mac matrix")
    return out


def expected_asset_names(version: str) -> tuple[str, ...]:
    """The 29 asset names: 28 hashed files plus the global sums file."""
    names = [m for members in expected_groups(version).values() for m in members]
    names += [f"photocraft-lite-{version}.zip", f"photocraft-lite-{version}.zip.sha256"]
    assert len(names) == 28 and len(set(names)) == 28
    assets = tuple(sorted(names + [SHA256SUMS_NAME]))
    assert len(assets) == 29 and len(set(assets)) == 29
    return assets


def lite_artifact_name(version, source_sha, run_id, attempt) -> str:
    """`lite-<V>-<F[:12]>-<R>-<B>` from the reviewed lite.yml contract."""
    _check_version(version); _check_sha(source_sha); _check_decimal(run_id); _check_decimal(attempt)
    return f"lite-{version}-{source_sha[:12]}-{run_id}-{attempt}"


def inventory_artifact_name(run_id) -> str:
    _check_decimal(run_id)
    return f"fork-inventory-{run_id}-1"


def parity_artifact_name(run_id) -> str:
    _check_decimal(run_id)
    return f"fork-parity-{run_id}-1"


def sums_bytes(assets: dict[str, bytes]) -> bytes:
    """Test-fixture helper ONLY: build the global sums from 28 in-memory bytes.

    The production/streaming path MUST NOT use this: it would hold the whole
    multi-GB corpus in RAM. `sums_from_fingerprints` is the real entry point.
    """
    return sums_from_fingerprints(
        {n: hashlib.sha256(b).hexdigest() for n, b in assets.items()})


def asset_fingerprints(expected) -> tuple:
    """ONE canonical fingerprint view for bytes dicts AND disk handles.

    A production `expected` is a map of name -> AssetHandle (path, size,
    sha256), never 4 GB of bytes. The offline fixture may pass a dict of name
    -> small bytes; both produce the same sorted 29-row tuple. No handle is
    ever read by this function.
    """
    versions = {m.group(1) for n in expected
                if (m := re.fullmatch(r"photocraft-lite-(.+)\.zip", n))}
    if len(versions) != 1:
        raise Refuse("cannot bind the expected assets to exactly one version")
    if tuple(sorted(expected)) != expected_asset_names(versions.pop()):
        raise Refuse("expected assets are not the reviewed 29-file matrix")
    rows = []
    for n in sorted(expected):
        v = expected[n]
        if isinstance(v, (bytes, bytearray)):
            if not v:
                raise Refuse(f"empty asset: {n}")
            size, sha = len(v), hashlib.sha256(v).hexdigest()
        elif hasattr(v, "bytes") and hasattr(v, "sha256"):
            size, sha = v.bytes, v.sha256
        elif isinstance(v, (tuple, list)) and len(v) == 3:
            size, sha = v[1], v[2]
        else:
            raise Refuse(f"unsupported asset representation: {n}")
        _check_sha256(sha)
        if not isinstance(size, int) or size <= 0:
            raise Refuse(f"asset has no positive size: {n}")
        rows.append({"name": n, "bytes": size, "sha256": sha})
    return tuple(rows)


def sums_from_fingerprints(fingerprints: dict[str, str]) -> bytes:
    """The 28-line `sha256  basename\\n` file from ALREADY VERIFIED digests.

    `fingerprints` maps name -> bare sha256 of one asset that was verified
    while streaming it to disk; no asset byte is ever read here. This is the
    only function the production inventory path is allowed to call.
    """
    for name, digest in fingerprints.items():
        _check_asset_name(name)
        _check_sha256(digest)
    versions = {m.group(1) for n in fingerprints
                if (m := re.fullmatch(r"photocraft-lite-(.+)\.zip", n))}
    if len(versions) != 1:
        raise Refuse("cannot bind the asset matrix to exactly one version")
    if set(fingerprints) != set(expected_asset_names(versions.pop())) - {SHA256SUMS_NAME}:
        raise Refuse(f"global sums input is not the reviewed 28-file matrix (got {len(fingerprints)})")
    return "".join(f"{fingerprints[n]}  {n}\n" for n in sorted(fingerprints)).encode("utf-8")


# ---------------------------------------------------------------------------
# Immutable identity of one approved production attempt.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Source:
    repository: str = REPOSITORY
    repository_id: str = REPOSITORY_ID
    event: str = EVENT
    ref: str = ""
    ref_type: str = "tag"
    tag: str = ""
    version: str = ""
    prerelease: bool = False
    upstream_release_id: str = ""          # U
    upstream_commit: str = ""              # T
    fork_main_commit: str = ""             # M
    source_sha: str = ""                   # F
    tree_sha: str = ""                     # Y
    run_id: str = ""                       # R
    run_attempt: str = PRODUCTION_ATTEMPT  # B
    workflow_path: str = WORKFLOW_PATH
    workflow_id: str = WORKFLOW_ID
    workflow_sha: str = ""
    actor: str = ACTOR
    shared_pin: str = SHARED_PIN
    published_at: str = ""
    enabled_since: str = ""                # UTC lower bound from trusted config
    excluded_history: tuple[str, ...] = ()
    verdicts: tuple[str, ...] = ()
    lite_artifact_id: str = ""        # real Lite artifact ID (no inventory self-dependency)
    inventory_id: str = ""
    inventory_outer_sha256: str = ""
    plan_sha256: str | None = None    # external receipt; None only on first pass
    sums_sha256: str = ""
    parity_sha256: str = ""


@dataclass(frozen=True)
class ReadResult:
    ok: bool
    value: object = None
    error: str = ""


@dataclass
class Transport:
    """Injected intent recorder. Never constructs a real HTTP client."""
    reads: list = field(default_factory=list)
    writes: list = field(default_factory=list)
    # Failure injection by operation name, including read-page-N and upload-N.
    fail_on: dict = field(default_factory=dict)
    # A real adapter would replace these two with read-only / authorized calls.
    state: dict = field(default_factory=dict)

    def read(self, kind, key=None):
        self.reads.append((kind, key))
        if kind in self.fail_on:
            return ReadResult(False, error=self.fail_on[kind])
        return ReadResult(True, value=self.state.get((kind, str(key))))

    def write(self, kind, payload=None):
        self.writes.append((kind, payload))
        if kind in self.fail_on:
            return ReadResult(False, error=self.fail_on[kind])
        return ReadResult(True, value=None)


# ---------------------------------------------------------------------------
# 1. Source binding (pure; snapshot = read-only API responses supplied by caller)
# ---------------------------------------------------------------------------

def observed_verdicts(snapshot: dict, task: TaskContext) -> tuple:
    """Derive verdict rows from REAL successful job rows, never constants.

    A first collection cannot report its own success, so `inventory` is
    excluded here. Completed-run / publisher-final checks still demand the
    full four-item `task.job_set.verdicts` contract, which is enforced by
    their own job-row logic before this function is reached.
    """
    js = task.job_set
    if task is not INVENTORY_COLLECTION and not is_tag_reader(task):
        return tuple(f"{v.split(':')[0]}:success" for v in js.verdicts)
    jobs = snapshot.get("jobs")
    if not isinstance(jobs, list):
        raise Refuse("no real job rows to derive observed verdicts")
    rows = {}
    for j in jobs:
        if isinstance(j, dict) and j.get("name") not in rows:
            rows[j.get("name")] = j
    out = tuple(f"{v.split(':')[0]}:success" for v in js.verdicts
                if v.split(":")[0] != task.phase_job
                and rows.get(v.split(":")[0], {}).get("conclusion") == "success"
                and rows[v.split(":")[0]].get("status") == "completed")
    expected_count = len(js.verdicts) if is_tag_reader(task) else len(js.verdicts) - 1
    if len(out) != expected_count or task.phase_job in {
            v.split(":")[0] for v in out}:
        raise Refuse("first collection cannot derive its observed verdicts")
    return out


@dataclass(frozen=True)
class FrozenUpstream:
    """Immutable, independently sealed first upstream read-back of one batch.

    Supplying this is the caller's assertion that these fields were verified
    from first reviewed input. It is never built from a later GET response
    (no self-certification), and a dict passed by reference cannot drift.
    """
    id: str
    draft: bool
    tag_name: str
    published_at: str
    prerelease: bool
    tag_commit: str
    name: str
    body: str

    def as_mapping(self) -> dict:
        return {"id": self.id, "draft": self.draft, "tag_name": self.tag_name,
                "published_at": self.published_at, "prerelease": self.prerelease,
                "tag_commit": self.tag_commit, "name": self.name,
                "body": self.body}


def freeze_upstream(u: dict, s: Source) -> FrozenUpstream:
    """Seal ONE independently verified read-back; never a default."""
    if not isinstance(u, dict) or not u:
        raise Refuse("no independently verified upstream read-back")
    v = verify_upstream_release(u, s)
    return FrozenUpstream(v["id"], v["draft"], v["tag_name"], v["published_at"],
                          v["prerelease"], v["tag_commit"], v["name"], v["body"])


def frozen_upstream_mapping(frozen) -> dict | None:
    """Accept a FrozenUpstream or a plain mapping; never invent a source."""
    if isinstance(frozen, FrozenUpstream):
        return frozen.as_mapping()
    if isinstance(frozen, dict):
        # Copy so a caller's dict cannot be mutated after the seal.
        return dict(frozen)
    return None


def verify_upstream_release(u: dict, s: Source, *, frozen: dict | None = None) -> dict:
    """Pure, exact recheck of one upstream Release read-back.

    Every fact is bound to the independently frozen `Source` (U/tag/T/M/F/V,
    enable time, prerelease) and, when supplied, to the frozen initial
    read-back of THIS batch. A later response may NEVER rewrite the frozen
    values. Returns the verified plain mapping; an invalid or empty result is
    an explicit Refuse, never a truthy dict standing in for success.
    """
    if not isinstance(u, dict) or not u:
        raise Refuse("upstream Release read-back is missing or malformed")
    # Official REST Release.id is a positive integer; the historical offline
    # fixture also uses its canonical decimal string. Validate the REST input
    # strictly ONCE here and compare canonical decimal IDs everywhere else,
    # so an int re-read of the same Release is not mistaken for drift.
    try:
        cid = canonical_positive_id(u.get("id"), "upstream Release ID")
    except Refuse as e:
        raise Refuse("upstream Release ID mismatch") from e
    if cid != s.upstream_release_id:
        raise Refuse("upstream Release ID mismatch")
    if u.get("draft") is not False:
        raise Refuse("upstream Release is a draft, withdrawn or has the wrong tag")
    if u.get("tag_name") != s.tag:
        raise Refuse("upstream Release is a draft, withdrawn or has the wrong tag")
    if not u.get("published_at"):
        raise Refuse("upstream Release has no published_at")
    published = _utc(u["published_at"])
    if published <= _utc(s.enabled_since):
        raise Refuse("upstream Release is not strictly after the approved enable time")
    if s.published_at and s.published_at != u["published_at"]:
        raise Refuse("handoff published_at differs from the upstream API value")
    if u.get("prerelease") is not s.prerelease:
        raise Refuse("prerelease must come from the upstream API value")
    if u.get("repository") not in (None, UPSTREAM_REPOSITORY):
        raise Refuse("upstream Release is from the wrong repository")
    if u.get("tag_commit") != s.upstream_commit:
        raise Refuse("upstream tag does not dereference to T")
    # Exact types: bool must not stand in for the prerelease flag.
    if type(u.get("prerelease")) is not bool or type(u.get("draft")) is not bool:
        raise Refuse("upstream Release draft/prerelease flags are not booleans")
    for key in ("name", "body"):
        if key in u and not isinstance(u[key], str):
            raise Refuse(f"upstream Release {key} is not a string")
    if frozen is not None:
        sealed = frozen_upstream_mapping(frozen)
        if sealed is None:
            raise Refuse("no frozen upstream read-back for this batch")
        for key in ("id", "draft", "tag_name", "published_at", "prerelease",
                    "tag_commit", "name", "body"):
            if key not in sealed:
                raise Refuse(f"upstream Release drifted from the frozen value: {key}")
            # Canonical ID comparison: int 477390301 == "477390301".
            want = sealed[key]
            got = cid if key == "id" else u.get(key)
            if key == "id":
                want = canonical_positive_id(want, "frozen Release ID")
            if got != want:
                raise Refuse(f"upstream Release drifted from the frozen value: {key}")
    return {"id": cid, "draft": u["draft"], "tag_name": u["tag_name"],
            "published_at": u["published_at"], "prerelease": u["prerelease"],
            "repository": UPSTREAM_REPOSITORY, "tag_commit": u["tag_commit"],
            "name": u.get("name", ""), "body": u.get("body", "")}


def validate_source(s: Source, snapshot: dict, task: TaskContext = COMPLETED_RUN_TASK) -> dict:
    """Bind every identity field to one approved attempt or raise Refuse.

    `snapshot` is plain data from the read-only API adapter, with keys:
    upstream, run, jobs, artifacts, lite_outputs, provenance (optional),
    trusted_record (external handoff record, optional). Nothing is invented
    here; a missing or failing read must be represented by the adapter as such.

    `task` selects the exact job-name contract and the run-state mode. The
    default is a COMPLETED run inspected after the fact. A same-run trusted
    write task must pass an explicit context with its reviewed approval
    source; no in-progress run is accepted by accident.
    """
    J = str(snapshot.get("write_attempt", 1))
    tag_reader = is_tag_reader(task)
    if not isinstance(task, TaskContext) or not tag_reader and task not in (
            COMPLETED_RUN_TASK, INVENTORY_COLLECTION, SAME_RUN_DRAFT,
            PUBLISHER_FINAL, REHEARSAL_READ_TASK):
        raise Refuse("unknown or unreviewed task context")
    if task.mode == "same-run-write" and task.job_set is not NEW_TASK_JOB_SET:
        raise Refuse("same-run task has no reviewed job-name contract")
    if task.mode == "completed-run-readonly" and task.approval_source:
        raise Refuse("post-run read-only check must not claim an approval source")
    js = task.job_set
    # Phase-specific artifact count: 15 before the inventory carrier exists,
    # 16 at draft entry (inventory carrier uploaded), 16 at final check.
    artifact_count = 15 if task.phase == "inventory-collection" else 16
    for key in ("upstream", "run", "jobs", "artifacts", "lite_outputs"):
        if key not in snapshot:
            raise Refuse(f"missing read-only snapshot section: {key}")
    if s.repository != REPOSITORY or s.repository_id != REPOSITORY_ID:
        raise Refuse("wrong repository or repository ID")
    if s.event != EVENT or s.ref_type != "tag":
        raise Refuse("only a tagged workflow_dispatch is a trusted source")
    _check_version(s.version)
    if not TAG_RE.fullmatch(s.tag) or s.tag != "v" + s.version:
        raise Refuse("tag must be v + V, plain SemVer, no nightly")
    if s.ref != "refs/tags/" + s.tag:
        raise Refuse("ref must be the exact tag ref")
    for sha in (s.upstream_commit, s.fork_main_commit, s.source_sha, s.tree_sha, s.workflow_sha):
        _check_sha(sha)
    for dec in (s.upstream_release_id, s.run_id, s.workflow_id):
        _check_decimal(dec)
    if task.mode == "same-run-write":
        _check_decimal(s.lite_artifact_id)
    if s.run_attempt != PRODUCTION_ATTEMPT:
        raise Refuse("production attempt B must be 1")
    if s.actor != ACTOR or s.workflow_path != WORKFLOW_PATH or s.workflow_id != WORKFLOW_ID:
        raise Refuse("untrusted actor or workflow identity")
    if s.shared_pin != SHARED_PIN:
        raise Refuse("untrusted shared workflow pin")
    if not s.enabled_since:
        raise Refuse("no approved enable time in the trusted config")
    # A5/B1: the ONLY time source is the upstream Release read-back below, not
    # a self-reported Source field; UTC instants are compared as instants.
    _utc(s.enabled_since)
    if s.tag in s.excluded_history or s.upstream_release_id in s.excluded_history:
        raise Refuse("historical release excluded by the trusted config")
    if tag_reader:
        if J != "1" or snapshot.get("trusted_record") is not None or s.verdicts:
            raise Refuse("tag reader requires attempt one and no handoff or predicted verdicts")
        canonical_positive_id(s.lite_artifact_id, "Lite ID")
    elif tuple(s.verdicts) != js.verdicts:
        raise Refuse("a required job verdict is not an explicit success")

    # Upstream Release by decimal ID: public, non-draft, same tag, same T.
    u = snapshot["upstream"]
    verify_upstream_release(u, s)

    # Exact run read-back.
    r = snapshot["run"]
    # B=1 is the frozen production attempt; J is the REAL run_attempt. A
    # same-run write at attempt J>1 must read back J, never the fixed B.
    attempt = str(snapshot.get("write_attempt", s.run_attempt))
    for key, want in (("id", s.run_id), ("workflow_id", s.workflow_id),
                      ("path", s.workflow_path), ("event", EVENT),
                      ("head_branch", s.tag), ("head_sha", s.source_sha),
                      ("repository_id", s.repository_id),
                      ("head_repository_id", s.repository_id),
                      ("run_attempt", s.run_attempt if task is COMPLETED_RUN_TASK
                       else attempt),
                      ("triggering_actor", s.actor)):
        if str(r.get(key)) != str(want):
            raise Refuse(f"run read-back mismatch on {key}")
    if r.get("actor") != s.actor or str(r.get("actor_id", "")) != ACTOR_ID \
            or r.get("actor_type") != ACTOR_TYPE:
        raise Refuse("original operator ID, type or rerun actor mismatch")
    # Original actor (first dispatch) and triggering_actor (this attempt's
    # source) are DISTINCT official REST objects. The adapter must verify each
    # object's login, numeric ID and type independently; the plain snapshot's
    # retry-source facts are labelled and must equal the same reviewed operator
    # identity. Neither object may substitute for the other. The frozen
    # read-only samples that do not carry these facts stay confined to their
    # historical task context and must NOT enter a same-run write admission.
    if r.get("triggering_actor_id", ACTOR_ID) != ACTOR_ID \
            or r.get("triggering_actor_type", ACTOR_TYPE) != ACTOR_TYPE:
        raise Refuse("triggering actor ID or type is not the reviewed original operator")
    # ONLY the frozen historical read-only sample may use the old unlabelled
    # shape. Every NEW_TASK_JOB_SET checkpoint (same-run write AND the
    # completed-run PUBLISHER_FINAL final check) requires BOTH exact facts;
    # a single missing value or a conflict value is never trusted evidence.
    if (task.job_set is NEW_TASK_JOB_SET or tag_reader) and (
            "triggering_actor_id" not in r or "triggering_actor_type" not in r):
        raise Refuse("retry-source identity is absent from the new contract read-back")
    # Triggering actor != run identity != draft author. `triggering_actor` is
    # the real run API's object login (the dispatcher); the GITHUB_TOKEN's
    # /user identity is separately checked by the adapter's _authorization_ok;
    # the draft author comes from the Release read-back in draft_plan.
    if tag_reader and (r.get("name") != TAG_WORKFLOW or
                       (task is not TAG_COMPLETE and r.get("conclusion") is not None)):
        raise Refuse("tag workflow name or in-progress conclusion mismatch")
    if r.get("status") != ("completed" if task.mode == "completed-run-readonly" else "in_progress"):
        raise Refuse("run is not in the state required by the task mode")
    if task.mode == "completed-run-readonly" and r.get("conclusion") != "success":
        raise Refuse("a completed run does not have a successful final state")
    if task.mode == "same-run-write":
        if r.get("conclusion") is not None:
            raise Refuse("an in-progress run has no completed conclusion")
        rec = snapshot.get("trusted_record") or {}
        if str(rec.get("J", "")) != J:
            raise Refuse("trusted record is not bound to the current attempt J")
        if str(rec.get("approval-source", "")) != task.approval_source:
            raise Refuse("approval source is not the reviewed handoff record")
        for key, want in (("dispatch-actor", s.actor), ("dispatch-actor-id", ACTOR_ID),
                          ("workflow-path", s.workflow_path),
                          ("workflow-id", s.workflow_id), ("repository", s.repository),
                          ("repository-id", s.repository_id)):
            if str(rec.get(key, "")) != str(want):
                raise Refuse(f"same-run task is not bound on {key}")
        if str(rec.get("run-attempt", "")) != J \
                or str(rec.get("B", "")) != str(s.run_attempt):
            raise Refuse("same-run task is bound to another attempt")
        if str(rec.get("phase", "")) != task.phase:
            raise Refuse("task phase differs from the fixed call point")
        # The three identities are distinct: original human operator (run
        # actor/triggering_actor), installation token (cannot call /user), and
        # the bot author of the draft (checked in draft_plan).
        if str(rec.get("draft-author", "")) != DRAFT_AUTHOR \
                or str(rec.get("draft-author-id", "")) != DRAFT_AUTHOR_ID:
            raise Refuse("draft author model is not the reviewed bot identity")
    if not r.get("upstream_release_id") or str(r["upstream_release_id"]) != s.upstream_release_id:
        raise Refuse("dispatch input U does not match the approved upstream ID")
    trailers = r.get("trailers")
    want = {"Upstream-Release-ID": s.upstream_release_id, "Upstream-Tag": s.tag,
            "Upstream-Commit": s.upstream_commit, "Fork-Main-Commit": s.fork_main_commit}
    if not isinstance(trailers, dict) or set(trailers) != set(want) \
            or any(trailers[k] != v for k, v in want.items()):
        raise Refuse("trailers do not match U/tag/T/M exactly once")
    if r.get("tree_sha") != s.tree_sha or r.get("workflow_sha") != s.workflow_sha:
        raise Refuse("candidate tree Y or workflow SHA mismatch")
    definition = r.get("workflow_contents")
    layout = TAG_LAYOUT if tag_reader else LOCAL_PLATFORM_LAYOUT
    if _release_pin(definition, main=False, local_layout=layout) != s.shared_pin \
            or definition["sha"] != s.workflow_sha:
        raise Refuse("tag workflow declaration differs from the approved source")
    check_workflow_calls(r.get("referenced_workflows"), head=s.source_sha,
                         ref=s.ref, shared_pin=s.shared_pin)
    if r.get("ref_type") not in (None, "tag") or r.get("prerelease") is not s.prerelease:
        raise Refuse("run ref type or prerelease mismatch")

    # Attempt jobs: B=1 production only; retries from attempt 2 may ONLY be the
    # write job. A2/B6: verdicts are DERIVED from the real jobs snapshot, never
    # accepted from Source alone; malformed/empty snapshots are Refuse.
    jobs = snapshot["jobs"]
    if not isinstance(jobs, list) or not jobs:
        raise Refuse("jobs snapshot is empty or malformed")
    attempts: dict[str, list] = {}
    for j in jobs:
        if not isinstance(j, dict):
            raise Refuse("malformed job row")
        attempts.setdefault(str(j.get("run_attempt")), []).append(j)
    if set(attempts) != set(str(i) for i in range(1, len(attempts) + 1)):
        raise Refuse("unknown, missing or non-contiguous run attempts")
    # B=1 production is fixed; J (the real run_attempt) is a separate
    # integration fact supplied by the caller, never inferred from writes.
    if not DECIMAL_RE.fullmatch(J) or int(J) < 1 or int(J) > 20 \
            or set(attempts) != set(str(i) for i in range(1, int(J) + 1)):
        raise Refuse("write-attempt count J is not a bounded, contiguous run attempt")
    if task.mode == "same-run-write" and str(r.get("run_attempt")) != J:
        raise Refuse("run_attempt does not equal the reviewed J")
    if task.mode == "same-run-write" and task.phase == "draft-entry":
        # Recovery attempts may contain ONLY the write job; attempt 1's
        # production/skip set is unchanged and its draft is verifiably failed.
        first_draft = next((j for j in attempts[PRODUCTION_ATTEMPT]
                            if j.get("name") == js.write_job), None)
        if int(J) > 1 and (first_draft is None or first_draft.get("conclusion")
                           not in ("failure", "cancelled", "timed_out")):
            raise Refuse("no verifiable interrupted or failed first draft")
    # The job rows used for the current checkpoint come from the real current
    # attempt J; attempt 1's rows were checked above for the retry history.
    first = (attempts[J] if task.mode == "same-run-write"
             else attempts[PRODUCTION_ATTEMPT])
    write = js.write_job
    rows = {}
    for j in first:
        if str(j.get("run_id")) != s.run_id or j.get("head_sha") != s.source_sha:
            raise Refuse("a production job belongs to another run or commit")
        name, conclusion, status = j.get("name"), j.get("conclusion"), j.get("status")
        if name not in js.expected and name not in js.skipped:
            raise Refuse("unknown job in the production attempt")
        if name in rows:
            raise Refuse("duplicate job name in the production attempt")
        if not DECIMAL_RE.fullmatch(str(j.get("id"))):
            raise Refuse("job ID is not a canonical decimal ID")
        if not isinstance(j.get("check_run_id"), str) \
                or not DECIMAL_RE.fullmatch(j["check_run_id"]):
            raise Refuse("job has no numeric check_run_id")
        rows[name] = j
        if name in js.skipped:
            if conclusion != "skipped" or status != "completed":
                raise Refuse("a reviewed skipped job is not completed/skipped")
            continue
        if conclusion is None:
            if status != "in_progress" or name != task.phase_job:
                raise Refuse("an unknown in-progress job is not the fixed current task")
            continue
        if status != "completed":
            raise Refuse("a production job is not completed")
        if conclusion != "success":
            # A verifiably FAILED first write job may be superseded by exactly
            # the reviewed draft-only retry in a later attempt; no other failed
            # production job is ever excused.
            if not (name == write and int(J) > 1
                    and any(j.get("name") == write and str(j.get("run_attempt"))
                            not in (PRODUCTION_ATTEMPT,)
                            for j in jobs)):
                raise Refuse("a required production job is not successful")
    if task.mode == "completed-run-readonly":
        # A shared upstream macOS universal placeholder may appear only as an
        # exact completed/skipped row. Its absence is fine; a real macOS run
        # can never become required, successful or an upstream of a write job.
        if "macos" in rows or "macos" in js.expected or "macos" in js.upstream \
                or "macos" in {v.split(":")[0] for v in js.verdicts}:
            raise Refuse("a real Fork macOS job is not part of the no-Mac contract")
        # Only the shared upstream's macOS universal placeholder is optional;
        # every other required or reviewed-skipped row stays exactly mandatory.
        macos_placeholder = "platforms / macOS universal"
        if set(rows) - {macos_placeholder} != \
                js.expected | (js.skipped - {macos_placeholder}):
            raise Refuse("post-run inspection lacks a required production or skipped job")
        derived = tuple(f"{v.split(':')[0]}:success" for v in js.verdicts)
        if any(rows.get(v.split(":")[0], {}).get("conclusion") != "success"
               for v in derived):
            raise Refuse("a required job verdict is not an explicit success")
    elif not set(rows) <= js.expected | js.skipped:
        raise Refuse("same-run attempt has an unreviewed job name")
    if any(n == "platforms / macOS universal" and
           (j.get("conclusion") != "skipped" or j.get("status") != "completed")
           for n, j in rows.items()):
        raise Refuse("the shared macOS placeholder is not strictly skipped")
    if task.mode == "same-run-write":
        # REST lists only jobs that have actually started on THIS attempt. At
        # inventory collection the current `inventory` job alone is
        # in_progress; at draft entry the current `draft` job alone is
        # in_progress. Exactly one pending task, and all listed prerequisites
        # must be successful. A row whose conclusion is null but whose status
        # is not in_progress was already refused above.
        pending = {n for n, j in rows.items() if j.get("conclusion") is None}
        if pending != {task.phase_job}:
            raise Refuse("the in-progress task is not the fixed current checkpoint")
        for n in js.upstream:
            row = rows.get(n)
            if n == task.phase_job:
                continue   # the current in-progress checkpoint itself
            if row is None or row.get("conclusion") != "success" \
                    or row.get("status") != "completed":
                raise Refuse("a required upstream task has not completed successfully")
        if task.phase == "draft-entry":
            if rows.get("inventory", {}).get("conclusion") != "success":
                raise Refuse("draft entry without a successful inventory task")
            if rows.get(write, {}).get("conclusion") is not None:
                raise Refuse("the write task is not the actual in-progress draft")
    for a in sorted((k for k in attempts
                     if k != PRODUCTION_ATTEMPT
                     and not (task.mode == "same-run-write" and k == J)), key=int):
        if len(attempts[a]) != 1 or attempts[a][0].get("name") != write:
            raise Refuse(f"attempt {a} retried something other than the write job")
        d = attempts[a][0]
        if str(d.get("run_id")) != s.run_id or d.get("head_sha") != s.source_sha \
                or str(d.get("run_attempt")) != a:
            raise Refuse("retry write job belongs to another run or commit")
        if task.mode == "same-run-write" and str(d.get("run_attempt")) == J:
            raise Refuse("a same-run write attempt is not the current attempt")
    keys = [(str(j.get("id")), str(j.get("run_attempt"))) for j in jobs]
    if len(keys) != len(set(keys)):
        raise Refuse("duplicate job ID across attempts")

    # All artifacts of R: exact fixed names, one ID each, same run and F.
    arts = snapshot["artifacts"]
    names = [a.get("name") for a in arts]
    expected_names = set(expected_groups(s.version)) | {
        lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt),
        parity_artifact_name(s.run_id),
        "contributor-snapshot-" + s.run_id + "-1",
    }
    assert len(expected_groups(s.version)) == 12
    # Control records for a proven write attempt are allowed by exact name,
    # never by prefix; production artifacts stay exactly 15/16.
    controls = set()
    if task.mode == "same-run-write" and rec.get("proven-write-attempt") is True:
        controls = {f"fork-intent-{s.run_id}-{J}-create",
                    f"fork-intent-{s.run_id}-{J}-upload",
                    f"fork-result-{s.run_id}-{J}"}
        expected_names |= controls
    if task.phase != "inventory-collection":
        expected_names.add(inventory_artifact_name(s.run_id))
    if set(names) != expected_names or len(names) != len(expected_names) \
            or len(names) != len(expected_groups(s.version)) + 1 + 1 + 1 + len(controls) + (
                0 if task.phase == "inventory-collection" else 1):
        raise Refuse("extra, missing or duplicated artifact name")
    # B2: one real immutable ID and one unique outer digest per archive role.
    if len({str(a.get("id")) for a in arts}) != len(arts) \
            or len({a.get("digest") for a in arts}) != len(arts):
        raise Refuse("duplicate artifact ID or digest in REST metadata")
    for a in arts:
        wr = a.get("workflow_run") or {}
        if str(wr.get("id")) != s.run_id or str(wr.get("repository_id")) != s.repository_id \
                or str(wr.get("head_repository_id")) != s.repository_id \
                or wr.get("head_sha") != s.source_sha or wr.get("head_branch") != s.tag:
            raise Refuse(f"artifact {a.get('name')} is from another run, repo or commit")
        if a.get("expired") is not False or not a.get("expires_at"):
            raise Refuse(f"artifact {a.get('name')} expired or has no expiry")
        _check_decimal(str(a.get("id")))
        if not isinstance(a.get("size_in_bytes"), int) or a["size_in_bytes"] <= 0:
            raise Refuse(f"artifact {a.get('name')} has no positive size")
        digest = a.get("digest")
        if not isinstance(digest, str) or not digest.startswith("sha256:") \
                or not SHA256_RE.fullmatch(digest[7:]):
            raise Refuse(f"artifact {a.get('name')} has no unique sha256 digest")

    # Lite workflow_call outputs, strictly typed, bound to the same F/R/B.
    lo = snapshot["lite_outputs"]
    want_lite = {"verified": "true",
                 "artifact-name": lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt),
                 "zip-name": f"photocraft-lite-{s.version}.zip",
                 "version": s.version, "source-sha": s.source_sha, "merge-sha": "",
                 "run-id": s.run_id, "run-attempt": s.run_attempt}
    if not isinstance(lo, dict) or any(lo.get(k) != v for k, v in want_lite.items()):
        raise Refuse("Lite workflow outputs do not match the reviewed contract")
    for k in ("artifact-digest", "zip-sha256"):
        _check_sha256(lo.get(k, ""))
    if not isinstance(lo.get("artifact-id"), str) or not DECIMAL_RE.fullmatch(lo["artifact-id"]):
        raise Refuse("Lite artifact-id is not a canonical decimal ID")
    if (task.mode == "same-run-write" or tag_reader) and lo["artifact-id"] != s.lite_artifact_id:
        raise Refuse("Lite artifact ID differs from the real run identity")
    lite_art = [a for a in arts if str(a.get("id")) == lo["artifact-id"]]
    if len(lite_art) != 1 or lite_art[0].get("name") != want_lite["artifact-name"] \
            or lite_art[0].get("digest") != "sha256:" + lo["artifact-digest"]:
        raise Refuse("Lite artifact-id/digest does not match real artifact metadata")
    if lo.get("zip-sha256") == lo.get("artifact-digest"):
        raise Refuse("Lite inner ZIP SHA and outer archive SHA must be distinct")
    url = lo.get("artifact-url", "")
    if not isinstance(url, str) or s.run_id not in url or s.repository not in url \
            or "/" + lo["artifact-id"] not in url:
        raise Refuse("Lite artifact-url is not bound to this repo/run/ID (display only)")

    if snapshot.get("provenance") is not None:
        for key, val in {
            "caller_github_repository": s.repository,
            "caller_github_repository_id": s.repository_id,
            "caller_github_event_name": EVENT, "caller_github_ref": s.ref,
            "caller_github_sha": s.source_sha, "caller_github_run_id": s.run_id,
            "caller_github_run_attempt": s.run_attempt,
            "source-ref": s.ref, "source-sha": s.source_sha, "merge-sha": "",
            "event-name": EVENT, "run-id": s.run_id, "run-attempt": s.run_attempt,
            "artifact-name": want_lite["artifact-name"],
            "zip-name": want_lite["zip-name"], "zip-sha256": lo["zip-sha256"],
            "version": s.version,
        }.items():
            if snapshot["provenance"].get(key) != val:
                raise Refuse(f"ci-provenance.json mismatch on {key}")
    # A first collection must satisfy the SAME strict full-role check as
    # both first-pass entries (no recursion: this is a pure job-row gate),
    # and report only OBSERVED verdicts, never its own success. All other
    # tasks keep the reviewed FUTURE final contract (four successes).
    if task is INVENTORY_COLLECTION or tag_reader:
        check_first_collection_jobs(snapshot, task)
    verdicts = observed_verdicts(snapshot, task)
    return {"version": s.version, "tag": s.tag, "source_sha": s.source_sha,
            "run_id": s.run_id, "run_attempt": s.run_attempt,
            "write_attempt": int(J), "task-mode": task.mode, "task-phase": task.phase,
            "job-contract": task.job_set.label,
            "verdicts": verdicts}


# ---------------------------------------------------------------------------
# 2. Read-only inventory from real archive groups
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Archive:
    """One downloaded Actions archive: exact metadata plus its raw ZIP bytes."""
    artifact_id: str
    name: str
    size_in_bytes: int
    digest: str          # bare sha256 of the OUTER Actions ZIP
    expires_at: str
    expired: bool
    workflow_run: dict
    data: bytes


def _zip_members(data: bytes, max_uncompressed: int = 8 * 1024**3,
                 *, root: str | None = None, subdirs: tuple[str, ...] = (),
                 chunk: int = 1024 * 1024) -> dict[str, bytes]:
    """Bounded central-directory read; no extraction to disk, no execution.

    `root=None` (default) means the flat outer Actions archive: members are
    plain basenames. With a `root` (the real product Lite ZIP) members are
    `root/<basename>` or `root/<allowed subdir>/<basename>`, and the returned
    keys are the relative paths *below* that root so the product's inner
    `SHA256SUMS` lines can be compared literally (A3). Every member is read
    in bounded chunks; CRC/length are checked by zipfile's stream reader.
    """
    if not data:
        raise Refuse("empty Actions archive")
    if root is not None and (not isinstance(root, str) or not SAFE_NAME_RE.fullmatch(root)
                             or ".." in root or "/" in root or "\\" in root):
        raise Refuse("invalid inner ZIP root")
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise Refuse("archive has no members")
            total, seen, out = 0, set(), {}
            for i in infos:
                name = i.filename
                if not isinstance(name, str) or not name or name != name.strip() \
                        or "\\" in name or name.startswith("/") or name.startswith(".") \
                        or ".." in name or "\x00" in name or "//" in name:
                    raise Refuse(f"unsafe member path: {name!r}")
                parts = name.split("/")
                if root is None:
                    if len(parts) != 1:
                        raise Refuse(f"unsafe member path: {name!r}")
                    key = name
                    _check_asset_name(key)
                else:
                    name = name.replace("\\", "/")  # reject backslashes explicitly
                    if "\\" in i.filename:
                        raise Refuse(f"unsafe member path: {i.filename!r}")
                    parts = name.split("/")
                    if len(parts) not in (2, 3) or parts[0] != root:
                        raise Refuse(f"inner member is outside the single root: {name!r}")
                    if len(parts) == 3 and parts[1] not in subdirs:
                        raise Refuse(f"unlisted inner subdirectory: {name!r}")
                    key = "/".join(parts[1:])
                    for seg in parts[1:]:
                        if not seg or seg.endswith("/") or seg != seg.strip():
                            raise Refuse(f"unsafe inner member segment: {name!r}")
                        _check_asset_name(seg)
                if key in seen or key.lower() in {x.lower() for x in seen}:
                    raise Refuse(f"duplicate or case-colliding member: {name}")
                seen.add(key)
                mode = (i.external_attr >> 16) & 0o170000
                if i.flag_bits & 0x1 or mode not in (0, 0o100000) or i.is_dir():
                    raise Refuse(f"special or encrypted ZIP member: {name}")
                if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise Refuse(f"unexpected compression for {name}")
                if i.file_size <= 0 or i.file_size > max_uncompressed:
                    raise Refuse(f"member size out of bounds: {name}")
                total += i.file_size
                if total > max_uncompressed:
                    raise Refuse("archive exceeds the uncompressed budget")
                # Chunked read: zf.open verifies CRC and local/central length
                # consistency; a single member is never read in one giant read.
                buf = io.BytesIO()
                with zf.open(i, "r") as src:
                    while True:
                        piece = src.read(chunk)
                        if not piece:
                            break
                        buf.write(piece)
                blob = buf.getvalue()
                if len(blob) != i.file_size:
                    raise Refuse(f"member length mismatch: {name}")
                out[key] = blob
            return out
    except Refuse:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError) as e:
        raise Refuse(f"invalid Actions archive: {e}") from e


def validate_archive(a: Archive, s: Source, *, lite: bool = False) -> dict[str, bytes]:
    """Check REST metadata plus actual outer bytes, return the flat member map.

    Lite carriers check the outer ZIP's DECLARED uncompressed sizes before
    decompression, so no multi-GiB member is ever expanded into memory.
    """
    _check_decimal(a.artifact_id)
    _check_sha256(a.digest)
    if a.expired is not False or not a.expires_at or a.size_in_bytes <= 0 \
            or len(a.data) != a.size_in_bytes \
            or hashlib.sha256(a.data).hexdigest() != a.digest:
        raise Refuse(f"artifact {a.name}: metadata, downloaded length or outer SHA mismatch")
    wr = a.workflow_run
    if str(wr.get("id")) != s.run_id or wr.get("head_sha") != s.source_sha \
            or wr.get("head_branch") != s.tag \
            or str(wr.get("repository_id")) != s.repository_id \
            or str(wr.get("head_repository_id")) != s.repository_id:
        raise Refuse(f"artifact {a.name}: cross-run, cross-commit or wrong-repository metadata")
    if lite:
        with zipfile.ZipFile(io.BytesIO(a.data), "r") as zf:
            check_lite_declared_sizes({i.filename: i.file_size
                                       for i in zf.infolist()})
        return _zip_members(a.data, max_uncompressed=LITE_REPORT_BUDGET)
    return _zip_members(a.data)


def _parity_zip_path(blob: bytes, name: str, workdir: Path) -> Path:
    """Materialise ONE already-verified product ZIP for bounded re-reading.

    The caller's `workdir` is dedicated to this one pass: a pre-existing file
    of the same name is never adopted as evidence, even if its bytes match.
    """
    path = workdir / (name + ".parity-evidence")
    if path.exists():
        raise Refuse(f"parity evidence scratch file already exists: {name}")
    path.write_bytes(blob)
    return path


def lite_read_budgets() -> dict:
    """The declared, Lite-specific pre-read caps for the four flat members."""
    return {
        "zip": LITE_INNER_BUDGET, "sidecar": LITE_SIDECAR_BUDGET,
        "verification.json": LITE_JSON_BUDGET,
        "ci-provenance.json": LITE_JSON_BUDGET,
        "total": LITE_REPORT_BUDGET,
    }


def check_lite_declared_sizes(sizes: dict) -> None:
    """Reject BEFORE decompressing/reading: declared sizes and cumulative cap.

    `sizes` is the outer archive's central-directory (name -> uncompressed
    size) already read as metadata by the caller. A sidecar, each JSON and
    the product ZIP have their own cap; their sum may never exceed the total.
    """
    if not isinstance(sizes, dict) or len(sizes) != 4:
        raise Refuse("Lite artifact does not have exactly four declared members")
    zip_name = None
    for name, size in sizes.items():
        if not isinstance(name, str) or type(size) is not int or size <= 0:
            raise Refuse("Lite member has no positive integer declared size")
        if name.endswith(".zip"):
            if zip_name is not None or size > LITE_INNER_BUDGET:
                raise Refuse("Lite product ZIP exceeds its declared budget")
            zip_name = name
        elif name.endswith(".zip.sha256"):
            if size > LITE_SIDECAR_BUDGET:
                raise Refuse("Lite sidecar exceeds its declared budget")
        elif name in ("verification.json", "ci-provenance.json"):
            if size > LITE_JSON_BUDGET:
                raise Refuse("Lite report or provenance JSON exceeds its declared budget")
        else:
            raise Refuse("unlisted Lite artifact member in declared sizes")
    if zip_name is None or (zip_name + ".sha256") not in sizes \
            or sum(sizes.values()) > LITE_REPORT_BUDGET:
        raise Refuse("Lite artifact declared members or total exceed the reviewed budget")


def check_declared_members(infos, want: frozenset, *,
                           per_member: dict | None = None,
                           total_limit: int = LITE_REPORT_BUDGET) -> dict:
    """Pure pre-read gate for one outer ZIP central directory.

    Verifies the EXACT member-name set, uniqueness, regular-file type and
    positive integer declared sizes, per-member caps and a cumulative cap
    BEFORE any decompression or read_bytes. Returns {name: declared size}.
    Used for the Lite carrier, the parity carrier and the 16th inventory
    carrier, so no path can read an unbounded or duplicated member.
    """
    if not isinstance(infos, (list, tuple)) or len(infos) != len(want):
        raise Refuse("declared member set is not the reviewed exact set")
    declared, seen = {}, set()
    for i in infos:
        name = getattr(i, "filename", None)
        size = getattr(i, "file_size", None)
        if not isinstance(name, str) or name in seen or name not in want:
            raise Refuse("declared member is missing, duplicated or unlisted")
        seen.add(name)
        if type(size) is not int or size <= 0:
            raise Refuse("declared member has no positive integer size")
        cap = (per_member or {}).get(name, LITE_JSON_BUDGET)
        if size > cap:
            raise Refuse(f"declared member exceeds its budget: {name}")
        declared[name] = size
    if set(declared) != want or sum(declared.values()) > total_limit:
        raise Refuse("declared members or cumulative total exceed the reviewed budget")
    return declared


def lite_semantic_assets(s: Source, got: dict, lo: dict,
                         declared_sizes: dict | None = None) -> tuple:
    """PURE bounded semantic check of ONE already-verified Lite artifact.

    Shared by the production `verify_lite_report` (which adds the independent
    provenance/task/validate_source gate) and the READ-ONLY rehearsal replay
    view (which instead uses its own strict branch-push identity contract).
    `declared_sizes` (central-directory metadata) MUST be checked before any
    member is decompressed or read; no downloaded content is executed.
    Returns (zip_name, zip_bytes, sidecar_name, sidecar); a failed check
    raises Refuse, so no valid handles or inventory can be delivered.
    """
    if declared_sizes is None:
        declared_sizes = {k: len(v) for k, v in got.items()}
    check_lite_declared_sizes(declared_sizes)
    if len(got) != 4 or any(not isinstance(v, bytes) for v in got.values()) \
            or set(got) != set(declared_sizes) \
            or any(len(v) != declared_sizes[k] for k, v in got.items()) \
            or sum(len(v) for v in got.values()) > LITE_REPORT_BUDGET:
        raise Refuse("Lite artifact members are not a bounded byte map")
    zip_name = f"photocraft-lite-{s.version}.zip"
    sidecar_name = zip_name + ".sha256"
    if set(got) != {zip_name, sidecar_name, "ci-provenance.json", "verification.json"}:
        raise Refuse("Lite artifact does not have exactly the four reviewed files")
    if len(got["verification.json"]) > LITE_JSON_BUDGET \
            or len(got["ci-provenance.json"]) > LITE_JSON_BUDGET \
            or len(got[sidecar_name]) > LITE_SIDECAR_BUDGET:
        raise Refuse("Lite report, provenance or sidecar exceeds its bounded size")
    zip_bytes = got[zip_name]
    if len(zip_bytes) > LITE_INNER_BUDGET:
        raise Refuse("Lite product ZIP exceeds its bounded size")
    if hashlib.sha256(zip_bytes).hexdigest() != lo["zip-sha256"]:
        raise Refuse("Lite product ZIP SHA does not match the verified output")
    sidecar = got[sidecar_name]
    if sidecar != f"{lo['zip-sha256']}  {zip_name}\n".encode("utf-8"):
        raise Refuse("Lite sidecar is not exactly one LF-terminated hash line")
    root = f"photocraft-lite-{s.version}"
    inner = _zip_members(zip_bytes, max_uncompressed=LITE_INNER_BUDGET,
                         root=root, subdirs=("licenses",))
    if len(inner) != 17 or sum(len(b) for b in inner.values()) > LITE_INNER_BUDGET:
        raise Refuse("inner Lite ZIP is not the bounded 17-file layout")
    # WIRING-26 §3: the real verification.json (9dfda80215 / 5b31bf33) puts
    # summary/checks/errors under `verification`, while the top level carries
    # schema/version/head/tree/zip/abi/finalWasm/source.kind/packager.
    verification = _json(got["verification.json"].decode("utf-8"))
    v = verification.get("verification")
    if not isinstance(v, dict):
        raise Refuse("verification.json has no inner verification report")
    summary, checks, errors = (v.get(k) for k in ("summary", "checks", "errors"))
    if not isinstance(summary, dict) or not isinstance(checks, list) or errors != []:
        raise Refuse("verification.json has no real summary/checks or has errors")
    total, passed, failed = (summary.get(k) for k in ("total", "passed", "failed"))
    if any(type(x) is not int for x in (total, passed, failed)) \
            or total <= 0 or failed != 0 or passed != total or passed != len(checks) \
            or total != len(LITE_WASM_CHECK_NAMES):
        raise Refuse("verification.json summary is not a real all-passed result")
    _check_named_checks(checks, LITE_WASM_CHECK_NAMES, "verification.json")
    for key, val in {"schema": 1, "version": s.version, "head": s.source_sha,
                     "tree": s.tree_sha}.items():
        if verification.get(key) != val:
            raise Refuse(f"verification.json mismatch on {key}")
    src = verification.get("source")
    if not isinstance(src, dict) or src.get("kind") != "git" \
            or src.get("commit") != s.source_sha or src.get("tree") != s.tree_sha:
        raise Refuse("verification.json source.kind/commit/tree mismatch")
    # The TOOL version (0.1.0) is independent of the product version, and the
    # real packager record has four digests + recipeId, never packager.sha256.
    _check_packager(verification.get("packager"), src, version=s.version)
    zrec = verification.get("zip")
    if not isinstance(zrec, dict) or zrec.get("sha256") != lo["zip-sha256"] \
            or zrec.get("bytes") != len(zip_bytes):
        raise Refuse("verification.json zip record does not match the real ZIP")
    abi = verification.get("abi")
    if not isinstance(abi, dict) or abi.get("interfaceVersion") != 1 \
            or abi.get("engineVersion") != 1 or abi.get("hasLiteMarker") is not True:
        raise Refuse("Lite ABI versions or marker are not 1/true")
    fw = verification.get("finalWasm")
    if not isinstance(fw, dict) or not isinstance(fw.get("sha256"), str) \
            or not SHA256_RE.fullmatch(fw["sha256"]) or not isinstance(fw.get("bytes"), int) \
            or fw["bytes"] <= 0 or fw["bytes"] != len(inner["ag-psd-photocraft_bg.wasm"]) \
            or fw["sha256"] != hashlib.sha256(inner["ag-psd-photocraft_bg.wasm"]).hexdigest():
        raise Refuse("verification.json finalWasm does not match the real ZIP module")
    # A3: the real product ZIP has exactly 17 files under `photocraft-lite-<V>/`
    # with a `licenses/` subdirectory: the original 13 plus four plain CLI
    # files at the same root. Its inner SHA256SUMS lines are relative to that
    # root; outer Actions archives stay flat-only above.
    CLI_MEMBERS = ("photocraft-lite.mjs", "photocraft-lite.cmd",
                   "photocraft-lite", "package.json")
    want_inner = {
        "ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js", "ag-psd-photocraft.d.ts",
        "ag-psd-photocraft_bg.wasm.d.ts", "README.md", "manifest.json", "SHA256SUMS",
        "LICENSE-MIT", "LICENSE-APACHE", "NOTICE", "ATTRIBUTION.md",
        "licenses/OFL-Inter.txt", "licenses/OFL-JetBrainsMono.txt",
        *CLI_MEMBERS,
    }
    if set(inner) != want_inner:
        raise Refuse("inner Lite ZIP does not have the reviewed 17-file root layout")
    inner_lines = inner["SHA256SUMS"].decode("ascii").splitlines()
    covered = set()
    for line in inner_lines:
        parts = line.split("  ", 1)
        if len(parts) != 2 or not SHA256_RE.fullmatch(parts[0]) \
                or any(c in parts[1] for c in ("\\", "..", "\x00")) \
                or parts[1].startswith("/") or parts[1].endswith("/") \
                or "/" in parts[1].strip("/") and not parts[1].startswith("licenses/"):
            raise Refuse("malformed inner SHA256SUMS line")
        covered.add(parts[1])
    if covered != set(inner) - {"SHA256SUMS"} or len(inner_lines) != len(covered):
        raise Refuse("inner SHA256SUMS does not cover exactly the 16 inner files")
    for name, blob in inner.items():
        if name != "SHA256SUMS" and f"{hashlib.sha256(blob).hexdigest()}  {name}" not in inner_lines:
            raise Refuse(f"inner Lite SHA256SUMS hash mismatch: {name}")
    root = f"photocraft-lite-{s.version}"
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        infos = {i.filename: i for i in zf.infolist()}
        if len(infos) != len(inner) or set(infos) != {root + "/" + n for n in want_inner}:
            raise Refuse("inner Lite ZIP central directory does not match the 17 names")
        for name in want_inner:
            i = infos[root + "/" + name]
            mode = (i.external_attr >> 16) & 0o7777
            file_type = (i.external_attr >> 16) & 0o170000
            creator = i.create_system
            if file_type != 0o100000 or i.is_dir():
                raise Refuse(f"inner Lite ZIP member is not a regular POSIX file: {name}")
            if name == "photocraft-lite":
                if creator != 3 or mode != 0o755:
                    raise Refuse("inner POSIX CLI launcher is not Unix 0100755")
            elif mode != 0o644:
                raise Refuse(f"inner Lite ZIP member is not a regular 0100644 file: {name}")
    manifest = _json(inner["manifest.json"].decode("utf-8"))
    src = manifest.get("source")
    if manifest.get("product") != "photocraft-lite" or manifest.get("schema") != 1 \
            or manifest.get("interface") != 1 or manifest.get("version") != s.version \
            or manifest.get("target") != "wasm32-unknown-unknown" \
            or not isinstance(src, dict) or src.get("commit") != s.source_sha \
            or src.get("tree") != s.tree_sha:
        raise Refuse("inner Lite manifest is not bound to this candidate")
    cli = manifest.get("cli")
    if not isinstance(cli, dict) or type(cli.get("schema")) is not int or cli["schema"] != 1 \
            or cli.get("version") != s.version or cli.get("entry") != "photocraft-lite.mjs" \
            or not isinstance(cli.get("requires"), dict) \
            or cli["requires"].get("node") != ">=22" \
            or cli.get("commands") != ["render", "text-bounds"]:
        raise Refuse("inner Lite manifest has no exact cli contract")
    _check_cli_acceptance(verification, inner, s.version)
    limits = manifest.get("limits")
    if not isinstance(limits, dict) or limits.get("gui") is not False \
            or limits.get("renderer") != "CPU" or limits.get("export") != "flat PNG only" \
            or limits.get("import") != "PSD bytes only":
        raise Refuse("inner Lite manifest limits differ from the reviewed contract")
    # The manifest's source, packager, cli, version, schema, interface and
    # ABI facts must equal the report's own facts FIELD BY FIELD. A report or
    # manifest replaced on one side, with the other side's digests recomputed,
    # must not become a self-consistent pass; strict types reject True as 1.
    for key in ("source", "packager"):
        if manifest.get(key) != verification.get(key):
            raise Refuse(f"inner Lite manifest {key} differs from the report")
    if type(manifest.get("schema")) is not int or manifest["schema"] != 1 \
            or type(manifest.get("interface")) is not int or manifest["interface"] != 1 \
            or manifest.get("version") != verification.get("version") \
            or verification.get("version") != s.version:
        raise Refuse("inner Lite manifest schema/interface/version differs from the report")
    if type(abi.get("interfaceVersion")) is not int or abi["interfaceVersion"] != 1 \
            or type(abi.get("engineVersion")) is not int or abi["engineVersion"] != 1 \
            or manifest["interface"] != abi["interfaceVersion"]:
        raise Refuse("Lite ABI integer versions do not match the manifest interface")
    if cli != {
            "schema": 1, "version": s.version, "entry": "photocraft-lite.mjs",
            "requires": {"node": ">=22"}, "commands": ["render", "text-bounds"]}:
        raise Refuse("inner Lite manifest cli record is not the exact frozen contract")
    if type(cli["schema"]) is not int:
        raise Refuse("inner Lite manifest cli schema is not a real integer")
    return zip_name, zip_bytes, sidecar_name, sidecar


def verify_lite_report(s: Source, got: dict, lo: dict, snapshot: dict,
                       *, task: TaskContext = COMPLETED_RUN_TASK,
                       declared_sizes: dict | None = None) -> dict:
    """Bounded, shared semantic check of ONE already-verified Lite artifact.

    Both the in-memory `build_inventory` pass and the streaming `build_handles`
    path call THIS function; the pure semantic part is shared with the
    read-only rehearsal view, which substitutes its OWN strict branch-push
    identity contract for the production validate_source gate below.
    """
    zip_name, zip_bytes, sidecar_name, sidecar = lite_semantic_assets(
        s, got, lo, declared_sizes)
    # Independent provenance/source check with an EXPLICIT reviewed task. No
    # implicit historical default, no swallowed refusal, no fallback.
    provenance = _json(got["ci-provenance.json"].decode("utf-8"))
    if provenance.get("source-tree") != s.tree_sha:
        raise Refuse("ci-provenance source-tree is absent or differs from Y")
    validate_source(s, {**snapshot, "provenance": provenance}, task)
    return {zip_name: zip_bytes, sidecar_name: sidecar}


def _first_inventory_pass(s: Source, snapshot: dict, archives: list[Archive],
                          parity_report: dict, *, workdir: Path,
                          task: TaskContext, observed: tuple) -> dict:
    """The deterministic first-pass evidence generator shared by both paths.

    `archives` are exactly the 14 PRODUCING carriers (12 platform groups,
    Lite, parity); the contributor snapshot is an input only. Every carrier
    is already downloaded ONCE by real immutable ID. Results are the real
    canonical plan bytes, the 29th sums file and the 29 fingerprints; no
    prior inventory ID, outer digest, plan SHA or sums SHA exists yet.
    """
    groups = expected_groups(s.version)
    by_name: dict[str, Archive] = {}
    for a in archives:
        if a.name in by_name:
            raise Refuse(f"same artifact name supplied twice: {a.name}")
        by_name[a.name] = a
    lite_name = lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    inv_name = inventory_artifact_name(s.run_id)
    par_name = parity_artifact_name(s.run_id)
    wanted = set(groups) | {lite_name, par_name}
    if set(by_name) != wanted:
        raise Refuse(f"archive set is not the reviewed 14-producing-carrier set (got {len(by_name)})")
    if inv_name in by_name or any(a["name"] == inv_name for a in snapshot["artifacts"]):
        raise Refuse("an inventory carrier already exists before first collection")
    if any(n.startswith("release-") and n not in groups for n in by_name):
        raise Refuse("extra release-* archive")
    # Every supplied ID must be this run's real artifact ID, and the OUTER
    # digest must equal the REST digest (no latest-by-name, no self-reported SHA).
    metas = snapshot["artifacts"]
    if len({str(a.get("id")) for a in metas}) != len(metas) \
            or len({a.get("digest") for a in metas}) != len(metas):
        raise Refuse("duplicate artifact ID or digest in REST metadata")
    real = {str(a.get("id")): a for a in metas}
    for name, a in by_name.items():
        meta = real.get(a.artifact_id)
        if meta is None or meta.get("name") != name:
            raise Refuse(f"archive {name} supplied with an unknown or mismatched artifact ID")
        if meta.get("digest") != "sha256:" + a.digest \
                or meta.get("size_in_bytes") != a.size_in_bytes:
            raise Refuse(f"archive {name} outer digest/size differs from REST metadata")
        if meta.get("expired") is not False or meta.get("expires_at") != a.expires_at:
            raise Refuse(f"archive {name} expiry differs from REST metadata")

    assets: dict[str, bytes] = {}
    archive_rows = []
    for group_name, members in sorted(groups.items()):
        a = by_name[group_name]
        got = validate_archive(a, s)
        if set(got) != set(members) or len(got) != len(members):
            raise Refuse(f"{group_name}: exact flat member set mismatch")
        for name in members:
            assets[name] = got[name]
        archive_rows.append({"role": "platform", "artifact-id": a.artifact_id,
                             "name": a.name, "bytes": a.size_in_bytes,
                             "sha256": a.digest, "expires_at": a.expires_at,
                             "members": sorted(members)})

    # Lite: the SAME bounded semantic verifier used by the streaming path.
    # Declared sizes are checked before decompression; the caller's own
    # reviewed task is passed explicitly (no hidden historical default).
    a = by_name[lite_name]
    got = validate_archive(a, s, lite=True)
    lo = snapshot["lite_outputs"]
    assets.update(verify_lite_report(s, got, lo, snapshot, task=task))
    archive_rows.append({"role": "lite", "artifact-id": a.artifact_id, "name": a.name,
                         "bytes": a.size_in_bytes, "sha256": a.digest,
                         "expires_at": a.expires_at, "members": sorted(got),
                         "lite-outputs": dict(sorted(lo.items()))})

    # Parity: the minimal interface to the other team's REAL report. We never
    # fabricate or reconstruct it; we only bind its frozen results to F/R/B.
    pa = by_name[par_name]
    pgot = validate_archive(pa, s)
    if set(pgot) != {"parity.json"}:
        raise Refuse("parity carrier must contain exactly parity.json")
    report_bytes = pgot["parity.json"]
    report = _json(report_bytes.decode("utf-8"))
    if report.get("passed") is not True:
        raise Refuse("parity report is not an explicit pass")
    # Six reviewed, independently recomputed digests; no alias, no
    # self-report and no semantically duplicate field name is accepted.
    for key in pe.DIGEST_FIELDS:
        _check_sha256(report.get(key))
    for key, val in {"version": s.version, "head": s.source_sha, "tree": s.tree_sha,
                     "run-id": s.run_id, "run-attempt": s.run_attempt}.items():
        if report.get(key) != val:
            raise Refuse(f"parity report is not bound to this candidate on {key}")
    cases = report.get("cases")
    if not isinstance(cases, list) or len(cases) != len(PARITY_CASE_NAMES) \
            or {c.get("name") if isinstance(c, dict) else None for c in cases} != set(PARITY_CASE_NAMES):
        raise Refuse("parity report lacks the seven named product cases")
    pe.check_cases(report)
    assertions = report.get("assertions")
    if not isinstance(assertions, dict) or any(
            assertions.get(k) is not True for k in PARITY_REQUIRED_ASSERTIONS):
        raise Refuse("parity report lacks a real consumer/ABI/text/font assertion")
    if any(isinstance(v, str) and v.lower() in ("unavailable", "skipped")
           for v in report.values()):
        raise Refuse("parity report contains an unavailable or skipped status")
    if any(isinstance(v, str) and ("rehearsal" in v.lower() or "pr-" in v.lower())
           for v in report.values()) or any(
               k in report for k in ("scope", "releaseEligible", "pr-rehearsal")):
        raise Refuse("parity report carries a rehearsal or eligibility marker")
    if any(isinstance(v, str) and v.lower() in ("unavailable", "skipped")
           for c in cases if isinstance(c, dict) for v in c.values()):
        raise Refuse("parity case contains an unavailable or skipped status")
    if any(c.get("png_equal") is not True or c.get("rgba_equal") is not True
           or c.get("different-pixels") != 0 or c.get("max-channel-delta") != 0
           or c.get("lite-png-sha256") != c.get("web-png-sha256")
           for c in cases if isinstance(c, dict)):
        raise Refuse("parity report's cases contradict its own pass claim")
    if report.get("consumer-commit") != CONSUMER_COMMIT:
        raise Refuse("parity report does not pin the reviewed consumer commit")
    # Real independent inputs: the Action outer digests, the two product ZIPs
    # and the two ACTUAL modules (Web from parts.txt, Lite from the ZIP).
    web_zip_name = f"photocraft-web-{s.version}.zip"
    lite_zip_name = f"photocraft-lite-{s.version}.zip"
    web_blob = assets.get(web_zip_name)
    lite_blob = assets.get(lite_zip_name)
    if not isinstance(web_blob, bytes) or not isinstance(lite_blob, bytes) \
            or not web_blob or not lite_blob:
        raise Refuse("parity check lacks the real Web and Lite product ZIP bytes")
    web_artifact_sha = str(by_name["release-web"].digest)
    lite_artifact_sha = str(a.digest)
    _check_sha256(web_artifact_sha)
    _check_sha256(lite_artifact_sha)
    # Inventory-side consumer: recompute, do not believe the report. The
    # bounded decompression scratch files stay in the caller's workdir.
    if workdir is None:
        raise Refuse("parity evidence needs an explicit bounded workdir")
    evidence = pe.verify_digests(
        report, web_artifact_sha256=web_artifact_sha,
        lite_artifact_sha256=lite_artifact_sha,
        web_zip_sha256=hashlib.sha256(web_blob).hexdigest(),
        lite_zip_sha256=hashlib.sha256(lite_blob).hexdigest(),
        web_zip_path=_parity_zip_path(web_blob, web_zip_name, workdir),
        lite_zip_path=_parity_zip_path(lite_blob, lite_zip_name, workdir),
        version=s.version, workdir=workdir)
    # B3: the Web artifact is RELEASE-WEB specifically, not any platform ID.
    web_meta = next((x for x in snapshot["artifacts"] if x.get("name") == "release-web"), None)
    if web_meta is None or report.get("web-artifact-id") != str(web_meta["id"]) \
            or report.get("lite-artifact-id") != a.artifact_id:
        raise Refuse("parity report does not name this run's real Web and Lite IDs")
    if parity_report is None:
        raise Refuse("parity report needs the independently supplied raw copy")
    copy = {k: v for k, v in parity_report.items() if k != "_raw_bytes"}
    if copy != report:
        raise Refuse("parity report differs from the independently supplied copy")
    if not isinstance(parity_report.get("_raw_bytes"), bytes) or \
            parity_report["_raw_bytes"] != report_bytes:
        raise Refuse("independently supplied parity bytes differ from the carrier")

    # B2: generate the global sums from the per-asset digests already verified
    # above, never by aggregating 4 GB of asset bytes again in production.
    fingerprints = {n: {"bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()}
                    for n, b in assets.items() if n != SHA256SUMS_NAME}
    out = generate_first_pass(s, snapshot, fingerprints, archive_rows,
                              pa, report_bytes, report, cases, evidence,
                              task=task, observed=observed)
    assets[SHA256SUMS_NAME] = out["sums"]
    out["assets"] = assets
    return out


def generate_first_pass(s: Source, snapshot: dict, fingerprints: dict,
                        archive_rows: list, pa, report_bytes: bytes,
                        report: dict, cases: list, evidence: dict, *,
                        task: TaskContext, observed: tuple) -> dict:
    """PRODUCTION first-pass generator (task identity unchanged).

    The pure algorithm also serves the fixed, read-only tag reader and the
    separate branch rehearsal. Neither receives a write handoff.
    """
    if task is not INVENTORY_COLLECTION and task is not TAG_COLLECTION and task is not TAG_COMPLETE:
        raise Refuse("first-pass generator needs the reviewed collection task")
    return _first_pass_data(s, snapshot, fingerprints, archive_rows, pa,
                            report_bytes, report, cases, evidence,
                            observed=observed)


# READ-ONLY rehearsal collection, strictly separated from production write
# intent. `REHEARSAL_COLLECTION` is a fixed, reviewed TaskContext with
# completed-run-readonly/inventory-collection, the exact 19 rehearsal job
# names and NO approval_source/write_job. It is admitted only here and by the
# two read-only collection guards below; validate_source, NEW_TASK_JOB_SET,
# INVENTORY_COLLECTION, SAME_RUN_DRAFT and every write path are unchanged.
REHEARSAL_COLLECTION = TaskContext(mode="completed-run-readonly",
                                   job_set=REHEARSAL_JOB_SET,
                                   phase="inventory-collection")


def rehearsal_first_pass(s: Source, snapshot: dict, fingerprints: dict,
                         archive_rows: list, pa, report_bytes: bytes,
                         report: dict, cases: list, evidence: dict, *,
                         task: TaskContext, observed: tuple) -> dict:
    """Read-only collection-phase generator for the explicit rehearsal only.

    Same PURE `_first_pass_data` algorithm as production (28 fingerprints ->
    real plan.json, SHA256SUMS.txt and 29 ordered assets), with its OWN exact
    identity guard. `observed` must not contain the finalizer's own success:
    the generator never predicts its own completion. No I/O, no network, no
    write authority, no approval source and no production task substitution.
    """
    if task is not REHEARSAL_COLLECTION:
        raise Refuse("read-only generator needs the reviewed collection task")
    return _first_pass_data(s, snapshot, fingerprints, archive_rows, pa,
                            report_bytes, report, cases, evidence,
                            observed=observed)


def _first_pass_data(s: Source, snapshot: dict, fingerprints: dict,
                     archive_rows: list, pa, report_bytes: bytes,
                     report: dict, cases: list, evidence: dict, *,
                     observed: tuple) -> dict:
    if not isinstance(observed, tuple) or not observed \
            or "inventory:success" in observed:
        raise Refuse("first-pass generator must not predict its own success")
    want = set(expected_asset_names(s.version)) - {SHA256SUMS_NAME}
    if not isinstance(fingerprints, dict) or set(fingerprints) != want \
            or len(fingerprints) != 28:
        raise Refuse("first-pass fingerprints are not the reviewed 28-file matrix")
    for name, row in fingerprints.items():
        _check_asset_name(name)
        if not isinstance(row, dict) or type(row.get("bytes")) is not int \
                or row["bytes"] <= 0 or not isinstance(row.get("sha256"), str) \
                or not SHA256_RE.fullmatch(row["sha256"]):
            raise Refuse(f"first-pass fingerprint is not a real row: {name}")
    if not isinstance(report_bytes, bytes) or not report_bytes:
        raise Refuse("first-pass needs the real parity carrier bytes")
    if not isinstance(report, dict) or report.get("passed") is not True \
            or not isinstance(cases, list) or len(cases) != len(PARITY_CASE_NAMES):
        raise Refuse("first-pass parity report is not a real seven-case pass")
    if not isinstance(evidence, dict):
        raise Refuse("first-pass parity evidence is not the reviewed six digests")
    for k in pe.DIGEST_FIELDS:
        _check_sha256(evidence.get(k))
    # The same strict parity semantics as the carrier check, without bytes.
    pe.check_cases(report)
    assertions = report.get("assertions")
    if not isinstance(assertions, dict) or any(
            assertions.get(k) is not True for k in PARITY_REQUIRED_ASSERTIONS):
        raise Refuse("first-pass parity lacks the 20 real assertions")
    if report.get("consumer-commit") != CONSUMER_COMMIT:
        raise Refuse("first-pass parity does not pin the reviewed consumer commit")
    for key, val in {"version": s.version, "head": s.source_sha, "tree": s.tree_sha,
                     "run-id": s.run_id, "run-attempt": s.run_attempt}.items():
        if report.get(key) != val:
            raise Refuse(f"first-pass parity is not bound to this candidate on {key}")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("artifacts"), list) \
            or not isinstance(archive_rows, list) or len(archive_rows) != 13:
        raise Refuse("first-pass needs the real REST view and 13 carrier rows")
    sums = sums_from_fingerprints(
        {n: r["sha256"] for n, r in fingerprints.items()})
    plan = {
        "schema": 1,
        "source": {"repository": s.repository, "repository-id": s.repository_id,
                   "workflow-path": s.workflow_path, "workflow-sha": s.workflow_sha,
                   "workflow-id": s.workflow_id,
                   "U": s.upstream_release_id, "tag": s.tag, "T": s.upstream_commit,
                   "M": s.fork_main_commit, "F": s.source_sha, "Y": s.tree_sha,
                   "V": s.version, "prerelease": s.prerelease,
                   "published_at": s.published_at, "R": s.run_id, "B": s.run_attempt,
                   "shared-pin": s.shared_pin, "jobs": list(observed)},
        "archives": sorted(archive_rows, key=lambda r: r["name"]) + [
            {"role": "parity", "artifact-id": pa.artifact_id, "name": pa.name,
             "bytes": pa.size_in_bytes, "sha256": pa.digest,
             "expires_at": pa.expires_at,
             "parity-json-sha256": hashlib.sha256(report_bytes).hexdigest()}],
        "parity": {"artifact-id": pa.artifact_id,
                   "parity-json-sha256": hashlib.sha256(report_bytes).hexdigest(),
                   "cases": len(cases), **evidence},
        "assets": [{"name": n, "bytes": fingerprints[n]["bytes"],
                    "sha256": fingerprints[n]["sha256"]}
                   for n in sorted(fingerprints)]
                  + [{"name": SHA256SUMS_NAME, "bytes": len(sums),
                      "sha256": hashlib.sha256(sums).hexdigest()}],
    }
    plan_bytes = json.dumps(plan, sort_keys=True, separators=(",", ":"),
                            ensure_ascii=False).encode("utf-8")
    return {"sums": sums, "plan": plan, "plan_bytes": plan_bytes,
            "asset_order": [r["name"] for r in plan["assets"]],
            "plan-sha256": hashlib.sha256(plan_bytes).hexdigest(),
            "sums-sha256": hashlib.sha256(sums).hexdigest(),
            "parity-sha256": hashlib.sha256(report_bytes).hexdigest(),
            "fingerprints": tuple(sorted(plan["assets"], key=lambda r: r["name"]))}


def canonical_positive_id(value, label: str) -> str:
    """One real external numeric ID: positive int or canonical decimal string.

    bool, float, zero, negative, leading-zero, empty and non-canonical values
    are all refused. Positive ints are normalised to a decimal string.
    """
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise Refuse(f"{label} is not a real positive numeric ID")
    text = str(value)
    if not DECIMAL_RE.fullmatch(text) or int(text) <= 0:
        raise Refuse(f"{label} is not a real positive numeric ID")
    return text


def check_run_id_from_url(url, repository: str) -> str:
    """Derive ONE check ID strictly from the fixed repository's REST URL.

    `https://api.github.com/repos/<repo>/check-runs/<positive-decimal>` with
    no port, credentials, query, fragment, extra segment or whitespace.
    There is NO fallback to a candidate-supplied check_run_id field.
    """
    if not isinstance(url, str) or not url or any(c.isspace() for c in url):
        raise Refuse("check_run_url is not a real URL")
    import urllib.parse as _up
    try:
        p = _up.urlsplit(url)
        port = p.port
    except ValueError:
        raise Refuse("check_run_url is not a real URL") from None
    prefix = "/repos/" + repository + "/check-runs/"
    if p.scheme != "https" or p.hostname != "api.github.com" \
            or p.netloc != "api.github.com" or port is not None \
            or p.username or p.password or p.query or p.fragment \
            or not p.path.startswith(prefix) or "//" in p.path:
        raise Refuse("check_run_url is not the reviewed API path")
    tail = p.path[len(prefix):]
    if "/" in tail:
        raise Refuse("check_run_url has an unexpected path segment")
    return canonical_positive_id(tail, "check_run_id")


MAC_RUNNER_MARKERS = ("macos", "darwin", "osx", "mac-", "mac")


def mac_runner_evidence(row: dict) -> bool:
    """True if a real Mac runner name/labels appear anywhere in a job row."""
    if not isinstance(row, dict):
        raise Refuse("job row is not an object")
    fields = (row.get("runner_name"), row.get("runner_group_name"),
              row.get("labels"), row.get("runner_labels"))
    for v in fields:
        if v is None:
            continue
        if isinstance(v, str):
            values = [v]
        elif isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v):
            values = list(v)
        else:
            raise Refuse("runner_name or labels has an unexpected type")
        for text in values:
            if any(m in text.lower() for m in MAC_RUNNER_MARKERS):
                return True
    return False


def check_first_collection_jobs(snapshot: dict, task: TaskContext) -> tuple:
    """Strict B=J=1 first-collection job rows, from the trusted REST view.

    TAG_JOBS has exactly 20 local roles, no skipped rows and no draft.
    Only the final form read requires inventory itself to have succeeded.
    The frozen v1 NEW_TASK_JOB_SET has 21 expected names; excluding the one
    write job (`draft`) leaves 20 production roles. 19 must be real
    completed/success rows (12 expanded platform outputs, Git dependencies,
    version, validate, credits/refresh, both Lite roles, parity); `inventory`
    alone is in_progress with no conclusion. The Server Linux and shared Draft
    skipped rows are mandatory and exact; the shared macOS universal
    placeholder is optional but may only appear as completed/skipped. No
    write job, unknown job, duplicate, bad ID/check, failure, mixed retry or
    real Mac runner is accepted.

    Returns the OBSERVED verdict rows for the four reviewed final-contract
    names, derived from the successful rows only; `inventory` is NOT among
    them. This is deliberately distinct from `task.job_set.verdicts`, which
    names the reviewed FUTURE final contract and must still be enforced by
    completed-run checks.
    """
    if task is not INVENTORY_COLLECTION and not is_tag_reader(task):
        raise Refuse("first-collection job check needs the reviewed task")
    js = task.job_set
    jobs = snapshot.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise Refuse("first collection has no real job rows")
    required_skipped = js.skipped - {"platforms / macOS universal"}
    production = js.expected - {js.write_job}
    rows, job_ids, check_ids = {}, set(), set()
    for j in jobs:
        if not isinstance(j, dict) or str(j.get("run_attempt")) != "1":
            raise Refuse("first collection has a job from another attempt")
        name = j.get("name")
        if name not in production and name not in js.skipped:
            raise Refuse("unknown job in the first-collection attempt")
        if name in rows:
            raise Refuse("duplicate job in the first-collection attempt")
        jid = canonical_positive_id(j.get("id"), "job ID")
        cid = canonical_positive_id(j.get("check_run_id"), "check_run_id")
        if jid in job_ids:
            raise Refuse("duplicate job ID in the first-collection attempt")
        if cid in check_ids:
            raise Refuse("duplicate check_run_id in the first-collection attempt")
        job_ids.add(jid)
        check_ids.add(cid)
        # A real GET-derived check ID must equal the exact reviewed URL.
        if is_tag_reader(task) or j.get("check_run_url"):
            if check_run_id_from_url(j["check_run_url"], REPOSITORY) != cid:
                raise Refuse("check_run_url disagrees with the derived check_run_id")
        rows[name] = j
    if not production <= set(rows) or not required_skipped <= set(rows) \
            or js.write_job in rows:
        raise Refuse("first collection does not list the exact reviewed roles")
    if set(rows) - production - js.skipped:
        raise Refuse("first collection has an unreviewed job name")
    for name, j in rows.items():
        if mac_runner_evidence(j):
            raise Refuse(f"a real Mac runner is not part of the no-Mac contract: {name}")
        if name in js.skipped:
            if j.get("conclusion") != "skipped" or j.get("status") != "completed":
                raise Refuse("a reviewed skipped job is not completed/skipped")
            continue
        if name == task.phase_job:
            if j.get("conclusion") is not None or j.get("status") != "in_progress":
                raise Refuse("inventory is not the sole in-progress checkpoint")
            continue
        if j.get("conclusion") != "success" or j.get("status") != "completed":
            raise Refuse(f"a reviewed production job is not successful: {name}")
    return observed_verdicts(snapshot, task)


def collect_first_inventory(s: Source, snapshot: dict, archives: list[Archive],
                           parity_report: dict, *, workdir: Path,
                           task: TaskContext = INVENTORY_COLLECTION) -> dict:
    """First-pass B=1 inventory: 15 carriers -> 28 fingerprints, 29 assets.

    An explicit, reviewed fixed task context is REQUIRED: the historical
    COMPLETED_RUN_TASK is never the default for a new production collection.
    There is NO inventory carrier, no trusted plan/sums/inventory ID or outer
    SHA yet; the plan and sums are GENERATED here from verified bytes, not
    compared against pre-known digests. The inventory carrier itself is still
    in_progress; only the completed prerequisite roles are checked.
    """
    if task is not INVENTORY_COLLECTION:
        raise Refuse("first inventory needs the reviewed collection task")
    if s.plan_sha256 is not None or s.inventory_id or s.inventory_outer_sha256 \
            or s.sums_sha256 or s.parity_sha256:
        raise Refuse("first collection must not carry a prior inventory receipt")
    validate_source(s, snapshot, task)
    observed = check_first_collection_jobs(snapshot, task)
    return _first_inventory_pass(s, snapshot, archives, parity_report,
                                 workdir=workdir, task=task,
                                 observed=observed)


def build_inventory(s: Source, snapshot: dict, archives: list[Archive],
                    parity_report: dict, *,
                    workdir: Path | None = None) -> dict:
    """OLD offline-compatible in-memory checker (historical rehearsal only).

    Kept for the frozen offline rehearsal/tests; a real first production pass
    uses `collect_first_inventory`, never this self-dependent reconstruction.
    """
    validate_source(s, snapshot, COMPLETED_RUN_TASK)
    groups = expected_groups(s.version)
    by_name: dict[str, Archive] = {}
    for a in archives:
        if a.name in by_name:
            raise Refuse(f"same artifact name supplied twice: {a.name}")
        by_name[a.name] = a
    lite_name = lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    inv_name = inventory_artifact_name(s.run_id)
    par_name = parity_artifact_name(s.run_id)
    wanted = set(groups) | {lite_name, inv_name, par_name}
    if set(by_name) != wanted:
        raise Refuse(f"archive set is not the reviewed 15-group set (got {len(by_name)})")
    if any(n.startswith("release-") and n not in groups for n in by_name):
        raise Refuse("extra release-* archive")
    # Every supplied ID must be this run's real artifact ID, and the OUTER
    # digest must equal the REST digest (no latest-by-name, no self-reported SHA).
    metas = snapshot["artifacts"]
    if len({str(a.get("id")) for a in metas}) != len(metas) \
            or len({a.get("digest") for a in metas}) != len(metas):
        raise Refuse("duplicate artifact ID or digest in REST metadata")
    real = {str(a.get("id")): a for a in metas}
    inv_meta = real.get(s.inventory_id)
    inv_digest = "sha256:" + s.inventory_outer_sha256
    if inv_meta is None or inv_meta.get("name") != inv_name \
            or inv_meta.get("digest") != inv_digest:
        raise Refuse("trusted inventory ID or outer SHA is not one real carrier")
    for name, a in by_name.items():
        meta = real.get(a.artifact_id)
        if meta is None or meta.get("name") != name:
            raise Refuse(f"archive {name} supplied with an unknown or mismatched artifact ID")
        if meta.get("digest") != "sha256:" + a.digest \
                or meta.get("size_in_bytes") != a.size_in_bytes:
            raise Refuse(f"archive {name} outer digest/size differs from REST metadata")
        if meta.get("expired") is not False or meta.get("expires_at") != a.expires_at:
            raise Refuse(f"archive {name} expiry differs from REST metadata")

    assets: dict[str, bytes] = {}
    archive_rows = []
    for group_name, members in sorted(groups.items()):
        a = by_name[group_name]
        got = validate_archive(a, s)
        if set(got) != set(members) or len(got) != len(members):
            raise Refuse(f"{group_name}: exact flat member set mismatch")
        for name in members:
            assets[name] = got[name]
        archive_rows.append({"role": "platform", "artifact-id": a.artifact_id,
                             "name": a.name, "bytes": a.size_in_bytes,
                             "sha256": a.digest, "expires_at": a.expires_at,
                             "members": sorted(members)})

    # Lite: the SAME bounded semantic verifier used by the streaming path.
    # Declared sizes are checked before decompression; the caller's own
    # reviewed task is passed explicitly (no hidden historical default).
    a = by_name[lite_name]
    got = validate_archive(a, s, lite=True)
    lo = snapshot["lite_outputs"]
    assets.update(verify_lite_report(s, got, lo, snapshot, task=COMPLETED_RUN_TASK))
    archive_rows.append({"role": "lite", "artifact-id": a.artifact_id, "name": a.name,
                         "bytes": a.size_in_bytes, "sha256": a.digest,
                         "expires_at": a.expires_at, "members": sorted(got),
                         "lite-outputs": dict(sorted(lo.items()))})

    # Parity: the minimal interface to the other team's REAL report. We never
    # fabricate or reconstruct it; we only bind its frozen results to F/R/B.
    pa = by_name[par_name]
    pgot = validate_archive(pa, s)
    if set(pgot) != {"parity.json"}:
        raise Refuse("parity carrier must contain exactly parity.json")
    report_bytes = pgot["parity.json"]
    report = _json(report_bytes.decode("utf-8"))
    if report.get("passed") is not True:
        raise Refuse("parity report is not an explicit pass")
    # Six reviewed, independently recomputed digests; no alias, no
    # self-report and no semantically duplicate field name is accepted.
    for key in pe.DIGEST_FIELDS:
        _check_sha256(report.get(key))
    for key, val in {"version": s.version, "head": s.source_sha, "tree": s.tree_sha,
                     "run-id": s.run_id, "run-attempt": s.run_attempt}.items():
        if report.get(key) != val:
            raise Refuse(f"parity report is not bound to this candidate on {key}")
    cases = report.get("cases")
    if not isinstance(cases, list) or len(cases) != len(PARITY_CASE_NAMES) \
            or {c.get("name") if isinstance(c, dict) else None for c in cases} != set(PARITY_CASE_NAMES):
        raise Refuse("parity report lacks the seven named product cases")
    pe.check_cases(report)
    assertions = report.get("assertions")
    if not isinstance(assertions, dict) or any(
            assertions.get(k) is not True for k in PARITY_REQUIRED_ASSERTIONS):
        raise Refuse("parity report lacks a real consumer/ABI/text/font assertion")
    if any(isinstance(v, str) and v.lower() in ("unavailable", "skipped")
           for v in report.values()):
        raise Refuse("parity report contains an unavailable or skipped status")
    if any(isinstance(v, str) and ("rehearsal" in v.lower() or "pr-" in v.lower())
           for v in report.values()) or any(
               k in report for k in ("scope", "releaseEligible", "pr-rehearsal")):
        raise Refuse("parity report carries a rehearsal or eligibility marker")
    if any(isinstance(v, str) and v.lower() in ("unavailable", "skipped")
           for c in cases if isinstance(c, dict) for v in c.values()):
        raise Refuse("parity case contains an unavailable or skipped status")
    if any(c.get("png_equal") is not True or c.get("rgba_equal") is not True
           or c.get("different-pixels") != 0 or c.get("max-channel-delta") != 0
           or c.get("lite-png-sha256") != c.get("web-png-sha256")
           for c in cases if isinstance(c, dict)):
        raise Refuse("parity report's cases contradict its own pass claim")
    if report.get("consumer-commit") != CONSUMER_COMMIT:
        raise Refuse("parity report does not pin the reviewed consumer commit")
    # Real independent inputs: the Action outer digests, the two product ZIPs
    # and the two ACTUAL modules (Web from parts.txt, Lite from the ZIP).
    web_zip_name = f"photocraft-web-{s.version}.zip"
    lite_zip_name = f"photocraft-lite-{s.version}.zip"
    web_blob = assets.get(web_zip_name)
    lite_blob = assets.get(lite_zip_name)
    if not isinstance(web_blob, bytes) or not isinstance(lite_blob, bytes) \
            or not web_blob or not lite_blob:
        raise Refuse("parity check lacks the real Web and Lite product ZIP bytes")
    web_artifact_sha = str(by_name["release-web"].digest)
    lite_artifact_sha = str(a.digest)
    _check_sha256(web_artifact_sha)
    _check_sha256(lite_artifact_sha)
    # Inventory-side consumer: recompute, do not believe the report. The
    # bounded decompression scratch files stay in the caller's workdir.
    if workdir is None:
        raise Refuse("parity evidence needs an explicit bounded workdir")
    evidence = pe.verify_digests(
        report, web_artifact_sha256=web_artifact_sha,
        lite_artifact_sha256=lite_artifact_sha,
        web_zip_sha256=hashlib.sha256(web_blob).hexdigest(),
        lite_zip_sha256=hashlib.sha256(lite_blob).hexdigest(),
        web_zip_path=_parity_zip_path(web_blob, web_zip_name, workdir),
        lite_zip_path=_parity_zip_path(lite_blob, lite_zip_name, workdir),
        version=s.version, workdir=workdir)
    # B3: the Web artifact is RELEASE-WEB specifically, not any platform ID.
    web_meta = next((x for x in snapshot["artifacts"] if x.get("name") == "release-web"), None)
    if web_meta is None or report.get("web-artifact-id") != str(web_meta["id"]) \
            or report.get("lite-artifact-id") != a.artifact_id:
        raise Refuse("parity report does not name this run's real Web and Lite IDs")
    if parity_report is None:
        raise Refuse("parity report needs the independently supplied raw copy")
    copy = {k: v for k, v in parity_report.items() if k != "_raw_bytes"}
    if copy != report:
        raise Refuse("parity report differs from the independently supplied copy")
    if not isinstance(parity_report.get("_raw_bytes"), bytes) or \
            hashlib.sha256(parity_report["_raw_bytes"]).hexdigest() != s.parity_sha256 \
            or parity_report["_raw_bytes"] != report_bytes:
        raise Refuse("independently supplied parity bytes differ from the carrier")
    if hashlib.sha256(report_bytes).hexdigest() != s.parity_sha256:
        raise Refuse("parity report bytes do not match the trusted parity SHA")

    # B2: generate the global sums from the per-asset digests already verified
    # above, never by aggregating 4 GB of asset bytes again in production.
    sums = sums_from_fingerprints({n: hashlib.sha256(b).hexdigest()
                                  for n, b in assets.items()})
    if hashlib.sha256(sums).hexdigest() != s.sums_sha256:
        raise Refuse("generated global sums do not match the trusted output")
    assets[SHA256SUMS_NAME] = sums
    if tuple(sorted(assets)) != expected_asset_names(s.version):
        raise Refuse("final 29-file set is not the reviewed matrix")

    plan = {
        "schema": 1,
        "source": {"repository": s.repository, "repository-id": s.repository_id,
                   "workflow-path": s.workflow_path, "workflow-sha": s.workflow_sha,
                   "workflow-id": s.workflow_id,
                   "U": s.upstream_release_id, "tag": s.tag, "T": s.upstream_commit,
                   "M": s.fork_main_commit, "F": s.source_sha, "Y": s.tree_sha,
                   "V": s.version, "prerelease": s.prerelease,
                   "published_at": s.published_at, "R": s.run_id, "B": s.run_attempt,
                   "shared-pin": s.shared_pin, "jobs": list(s.verdicts)},
        "archives": archive_rows + [
            {"role": "parity", "artifact-id": pa.artifact_id, "name": pa.name,
             "bytes": pa.size_in_bytes, "sha256": pa.digest, "expires_at": pa.expires_at,
             "parity-json-sha256": hashlib.sha256(report_bytes).hexdigest()}],
        "parity": {"artifact-id": pa.artifact_id,
                   "parity-json-sha256": hashlib.sha256(report_bytes).hexdigest(),
                   "cases": len(cases), **evidence},
        "assets": [{"name": n, "bytes": len(assets[n]),
                    "sha256": hashlib.sha256(assets[n]).hexdigest()}
                   for n in sorted(assets) if n != SHA256SUMS_NAME]
                  + [{"name": SHA256SUMS_NAME, "bytes": len(sums),
                      "sha256": hashlib.sha256(sums).hexdigest()}],
    }
    plan_bytes = json.dumps(plan, sort_keys=True, separators=(",", ":"),
                            ensure_ascii=False).encode("utf-8")
    # A5: a plan SHA is either an externally reviewed 64-hex receipt or None
    # on the very first production pass. An all-zero placeholder is refused,
    # above and in marker(), so it can never become a recovery anchor.
    if s.plan_sha256 is not None:
        _check_sha256(s.plan_sha256)
        if hashlib.sha256(plan_bytes).hexdigest() != s.plan_sha256:
            raise Refuse("generated plan bytes do not match the trusted plan SHA")
    return {"assets": assets, "sums": sums, "plan": plan, "plan_bytes": plan_bytes,
            "asset_order": [r["name"] for r in plan["assets"]]}


# ---------------------------------------------------------------------------
# 3. Minimal-permission draft completion (pure decision + injected writes)
# ---------------------------------------------------------------------------

def marker(s: Source) -> str:
    """The unique machine-readable flag. Association only, not authorization."""
    # A5: no all-zero plan SHA may become a discovery anchor.
    if s.plan_sha256 is None or s.plan_sha256 == "0" * 64:
        raise Refuse("no externally reviewed plan SHA for a draft marker")
    _check_sha256(s.plan_sha256)
    fields = {"schema": 1, "repo-id": s.repository_id, "U": s.upstream_release_id,
              "tag": s.tag, "T": s.upstream_commit, "M": s.fork_main_commit,
              "F": s.source_sha, "Y": s.tree_sha, "R": s.run_id, "B": s.run_attempt,
              "inventory-id": s.inventory_id,
              "inventory-outer-sha256": s.inventory_outer_sha256,
              "plan-sha256": s.plan_sha256, "sums-sha256": s.sums_sha256}
    return MARKER_PREFIX + json.dumps(fields, sort_keys=True, separators=(",", ":")) + " -->"


def _trusted_record_ok(rec: dict, s: Source) -> bool:
    """Every handoff field that is present must equal the frozen identity."""
    want = {"R": s.run_id, "B": s.run_attempt, "inventory-id": s.inventory_id,
            "plan-sha256": s.plan_sha256, "sums-sha256": s.sums_sha256,
            "inventory-outer-sha256": s.inventory_outer_sha256}
    if any(k in rec and str(rec[k]) != str(v) for k, v in want.items()):
        return False
    return rec.get("published") is not True


@dataclass(frozen=True)
class ReadView:
    """A complete READ-ONLY view. Any read/page error must be explicit here."""
    releases: list = field(default_factory=list)      # all pages of GET /releases
    assets: list = field(default_factory=list)        # all pages of GET /assets
    release_by_id: object = None                     # GET /releases/{known ID}
    trusted_record: object = None                    # external handoff record
    upstream_ok: bool = True
    tags_ok: bool = True
    authorization_ok: bool = True
    concurrency_ok: bool = True
    read_errors: tuple = ()                          # ("page-2", "403", "timeout", ...)


def _author_ok(author) -> bool:
    """The expected draft author is the installation bot, not the operator."""
    if isinstance(author, str):
        return author == DRAFT_AUTHOR
    if isinstance(author, dict):
        return (author.get("login") == DRAFT_AUTHOR
                and str(author.get("id")) == DRAFT_AUTHOR_ID
                and author.get("type") == DRAFT_AUTHOR_TYPE)
    return False


def _handle_fingerprint(name: str, v) -> dict:
    """Fingerprint one asset from a handle, a (path,size,sha) tuple or bytes.

    Handles are never read; the streaming writer supplies only their verified
    size and sha256. Bytes are accepted solely for the offline fixture.
    """
    if isinstance(v, (bytes, bytearray)):
        size, sha = len(v), hashlib.sha256(v).hexdigest()
    elif hasattr(v, "bytes") and hasattr(v, "sha256"):
        size, sha = v.bytes, v.sha256
    elif isinstance(v, (tuple, list)) and len(v) == 3:
        size, sha = v[1], v[2]
    else:
        raise Refuse(f"unsupported asset representation: {name}")
    _check_sha256(sha)
    if not isinstance(size, int) or size <= 0:
        raise Refuse(f"asset has no positive size: {name}")
    return {"name": name, "bytes": size, "sha256": sha}


def _check_existing_assets(view: ReadView, expected: dict,
                           *, release_id: str | None = None) -> tuple[set, list]:
    """Scan the COMPLETE asset list first; never decide from a partial page."""
    if view.read_errors:
        raise Refuse(f"read error cannot be treated as absent: {view.read_errors}")
    conflicts = []
    present: set[str] = set()
    ids, names = set(), set()
    for a in view.assets:
        _check_asset_name(a.get("name", ""))
        # B5/M1: every asset row must belong to the exact target Release ID.
        if release_id is not None and str(a.get("release-id", release_id)) != release_id:
            conflicts.append(f"asset belongs to another Release: {a.get('name')}")
            continue
        if a.get("name") not in expected:
            conflicts.append(f"unknown asset: {a.get('name')}")
            continue
        if str(a.get("id")) in ids or a.get("name") in names \
                or a.get("name").lower() in {x.lower() for x in names}:
            conflicts.append(f"duplicated asset or case collision: {a.get('name')}")
            continue
        ids.add(str(a.get("id")))
        names.add(a.get("name"))
        want = _handle_fingerprint(a["name"], expected[a["name"]])
        if a.get("state") != "uploaded":
            conflicts.append(f"asset not in uploaded state (starter?): {a['name']}")
        elif a.get("size") != want["bytes"] or a["size"] <= 0:
            conflicts.append(f"asset size mismatch: {a['name']}")
        elif a.get("digest") not in ("sha256:" + want["sha256"], want["sha256"]):
            # B5/BF1: a missing digest cannot be treated as byte-verified.
            conflicts.append(f"asset digest missing or in conflict: {a['name']}")
        present.add(a["name"])
    return present, conflicts


def draft_plan(s: Source, snapshot: dict, expected: dict,
               view: ReadView, *, receipt=None, task: TaskContext = COMPLETED_RUN_TASK) -> dict:
    """Pure decision: the exact minimal write set, or zero writes + conflicts.

    A1/B3/B5: `receipt` is the externally reviewed first-production receipt.
    Without it no write intention is produced. With it, the exact 29 byte
    fingerprints, the plan SHA, sums SHA, parity SHA, inventory ID and outer
    SHA are all bound to the trusted handoff record before ANY write intent
    is considered. Any read uncertainty, unknown asset, published release,
    source mismatch or ambiguity stops all writes.
    """
    if is_tag_reader(task):
        raise Refuse("the read-only tag report cannot authorize a draft")
    validate_source(s, snapshot, task)
    if receipt is None:
        raise Refuse("no externally reviewed first-production receipt")
    receipt.bind(s, expected)
    want_flag = marker(s)
    order = sorted(set(expected) - {SHA256SUMS_NAME}) + [SHA256SUMS_NAME]

    def blocked(reason, **extra):
        return {"outcome": "conflict", "writes": [], "publish": 0,
                "conflicts": [reason], "draft-id": None, "persist": None, **extra}

    if view.read_errors:
        return blocked(f"read error: {view.read_errors}")
    if not view.upstream_ok or not view.tags_ok or not view.authorization_ok \
            or not view.concurrency_ok:
        return blocked("upstream, tag, authorization or concurrency recheck failed")
    if any(r.get("tag_name") == s.tag for r in view.releases
           if r.get("repository") not in (None, s.repository)):
        return blocked("same tag from the wrong fork")
    matches = [r for r in view.releases if r.get("tag_name") == s.tag]
    if len(matches) > 1:
        return blocked("duplicate Release/draft for this tag")
    if matches and matches[0].get("draft") is False:
        # Published: read-only complete or read-only alarm, never a write.
        present, conflicts = _check_existing_assets(view, expected,
                                                   release_id=str(matches[0].get("id")))
        body = matches[0].get("body", "")
        if present == set(expected) and not conflicts and want_flag in body \
                and body.count(want_flag) == 1 and body.count(MARKER_PREFIX) == 1 \
                and _author_ok(matches[0].get("author")) \
                and _trusted_record_ok(view.trusted_record or {}, s):
            return {"outcome": "published-complete", "writes": [], "publish": 0,
                    "conflicts": [], "draft-id": str(matches[0].get("id")), "persist": None}
        return blocked("published Release is damaged or has a different fingerprint",
                       draft_id=str(matches[0].get("id")))
    if not matches:
        # Create only when there is no draft, no known ID and no uncertain write.
        rec = view.trusted_record or {}
        if not _trusted_record_ok(rec, s):
            return blocked("trusted record is for a different frozen inventory")
        if rec.get("draft-id") or rec.get("create-attempted"):
            return blocked("trusted record says a draft was attempted but none is visible")
        if view.assets:
            return blocked("assets present without a Release/draft")
        writes = [{"kind": "create-draft", "tag": s.tag, "draft": True,
                   "target_commitish": s.source_sha, "prerelease": s.prerelease,
                   "body-flag": want_flag}]
        writes += [{"kind": "upload", **_handle_fingerprint(n, expected[n])} for n in order]
        return {"outcome": "create", "writes": writes, "publish": 0,
                "conflicts": [], "draft-id": None, "persist": None}

    d = matches[0]
    did = str(d.get("id"))
    _check_decimal(did)
    if d.get("draft") is not True or d.get("tag_name") != s.tag \
            or d.get("prerelease") is not s.prerelease \
            or d.get("target_commitish") not in (None, s.source_sha):
        return blocked("existing Release is not the expected draft", draft_id=did)
    if not _author_ok(d.get("author")) or want_flag not in d.get("body", ""):
        return blocked("draft author or unique marker does not match the trusted record",
                       draft_id=did)
    if d.get("body", "").count(want_flag) != 1 or d.get("body", "").count(MARKER_PREFIX) != 1:
        return blocked("draft marker is not unique", draft_id=did)
    # B2 recovery: an exact unique marker + trusted author + the frozen plan
    # fingerprints is a read-only discovery path, not adoption of an unknown draft.
    rec = view.trusted_record or {}
    known = rec.get("draft-id")
    if known:
        if str(known) != did or view.release_by_id is None \
                or str(view.release_by_id.get("id")) != did:
            return blocked("known draft ID differs from the read-back", draft_id=did)
    elif not rec.get("create-attempted"):
        return blocked("marker discovery without a trusted create attempt: stop for publisher review",
                       draft_id=did)
    if not _trusted_record_ok(rec, s):
        return blocked("trusted record is for a different frozen inventory", draft_id=did)

    present, conflicts = _check_existing_assets(view, expected, release_id=did)
    if conflicts:
        return blocked("full asset scan found a conflict; no partial writes",
                       draft_id=did, conflicts=conflicts)
    missing = [n for n in order if n not in present]
    writes = [{"kind": "upload", **_handle_fingerprint(n, expected[n])} for n in missing]
    persist = None
    if not known and rec.get("create-attempted"):
        # Persist the discovered, now-confirmed ID to the external handoff record.
        persist = {"kind": "handoff-record", "draft-id": did,
                   "R": s.run_id, "B": s.run_attempt,
                   "inventory-id": s.inventory_id, "plan-sha256": s.plan_sha256,
                   "sums-sha256": s.sums_sha256}
    return {"outcome": "complete" if not writes else "partial", "writes": writes,
            "publish": 0, "conflicts": [], "draft-id": did, "persist": persist}


def apply_draft_plan(transport: Transport, s: Source, snapshot: dict,
                     expected: dict, view: ReadView,
                     *, dry_run: bool = True, receipt=None,
                     task: TaskContext = COMPLETED_RUN_TASK) -> dict:
    """Execute the plan's write intentions ONLY when explicitly not a dry-run.

    A1/A4/B5: `receipt` binds the 29 real bytes to the frozen first-production
    plan on every call. Before every write, re-read the complete state and
    re-run the same pure decision; any change, read error or unknown write
    result stops immediately. After the loop the SAME receipt and SAME ID are
    re-read to prove the final 29 assets. A dry-run touches no write method.
    """
    plan = draft_plan(s, snapshot, expected, view, receipt=receipt, task=task)
    if dry_run:
        if transport.writes:
            raise Refuse("dry-run transport already has write intentions")
        return {**plan, "executed": [], "dry_run": True}
    if plan["outcome"] == "conflict":
        return {**plan, "executed": [], "dry_run": False}

    executed = []
    current = view
    for intent in plan["writes"]:
        # Re-read the full state before each write; never rely on one GET.
        rr = transport.read("state", intent["kind"])
        if not rr.ok:
            return {**plan, "executed": executed, "dry_run": False,
                    "outcome": "conflict", "conflicts": [f"recheck failed: {rr.error}"]}
        if rr.value is not None:
            current = rr.value
        fresh = draft_plan(s, snapshot, expected, current, receipt=receipt, task=task)
        if fresh["outcome"] == "conflict":
            return {**plan, "executed": executed, "dry_run": False,
                    "outcome": "conflict", "conflicts": fresh["conflicts"]}
        # No write may be invented or reordered by the recheck. The fresh plan
        # must still contain this exact intent, and must not contain any intent
        # that the original plan did not have (no shrinking/expanding matrix).
        if intent not in fresh["writes"] or any(w not in plan["writes"] for w in fresh["writes"]):
            return {**plan, "executed": executed, "dry_run": False,
                    "outcome": "conflict", "conflicts": ["state changed before a write"]}
        key = f"{intent['kind']}-{len(executed) + 1}"
        res = transport.write(key, intent)
        executed.append(key)
        if not res.ok:
            return {**plan, "executed": executed, "dry_run": False,
                    "outcome": "conflict", "conflicts": [f"write result unknown: {res.error}"],
                    "last-confirmed": key}
        # A4/B5: carry the confirmed draft ID and persist intent back to the
        # caller after each successful read-back write, so an interruption
        # between writes leaves an externally usable recovery anchor.
        if isinstance(res.value, dict):
            if res.value.get("persist"):
                plan = {**plan, "persist": res.value["persist"]}
            if res.value.get("draft-id"):
                plan = {**plan, "draft-id": res.value["draft-id"]}
    # Final full read-back of the same draft ID and the frozen 29 fingerprints.
    rr = transport.read("state", "final")
    if not rr.ok:
        return {**plan, "executed": executed, "dry_run": False, "outcome": "conflict",
                "conflicts": [f"final read-back failed: {rr.error}"]}
    final = draft_plan(s, snapshot, expected, rr.value or current,
                       receipt=receipt, task=task)
    if final["outcome"] != "complete" or final["writes"] \
            or final.get("draft-id") != plan.get("draft-id") and plan.get("draft-id"):
        return {**plan, "executed": executed, "dry_run": False, "outcome": "conflict",
                "conflicts": ["final read-back is not the same complete 29-asset draft"]}
    return {**plan, "executed": executed, "dry_run": False,
            "outcome": "complete", "final-assets": 29,
            "final-draft-id": final.get("draft-id")}


# ---------------------------------------------------------------------------
# Default offline, read-only rehearsal CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    """`python3 fork_release.py <fixture-dir>`: offline dry-run, zero writes.

    The fixture is a plain directory of JSON/TSV/bytes made by the offline
    test harness. No token, host, port, checkout credential or URL is read;
    no subprocess is started; no file outside the fixture directory is opened.
    `apply_draft_plan` is called with dry_run=True unconditionally here, so no
    production invocation can turn this entry point into a writer by argument.
    """
    import argparse
    ap = argparse.ArgumentParser(description="offline Fork-release rehearsal (read-only)")
    ap.add_argument("fixture", type=Path, help="directory with a fake snapshot and read view")
    args = ap.parse_args(argv)
    root = args.fixture.resolve()
    if not root.is_dir():
        print(f"error: not a fixture directory: {root}", file=sys.stderr)
        return 2
    snap = _json((root / "snapshot.json").read_text(encoding="utf-8"))
    src = Source(**_json((root / "source.json").read_text(encoding="utf-8")))
    view = ReadView(**_json((root / "view.json").read_text(encoding="utf-8")))
    # Only the pure decisions run here; the byte-level inventory needs the real
    # archives and is exercised by the Python tests, not by this CLI.
    identity = validate_source(src, snap)
    # A dry-run with no verified asset bytes must not be mistaken for a release
    # decision: report only the identity check and the explicit read errors.
    # A CLI-supplied plan SHA is never a receipt; no write path exists here.
    print(json.dumps({"offline": True, "network": False, "real-writes": 0,
                      "identity": identity,
                      "read-errors": list(view.read_errors),
                      "note": "asset-byte decisions require build_inventory; see tests"},
                     sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refuse as e:
        print(f"refused: {e}", file=sys.stderr)
        sys.exit(1)
