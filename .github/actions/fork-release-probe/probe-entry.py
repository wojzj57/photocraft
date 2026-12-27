"""READ-ONLY no-publish, no-Mac rehearsal entry for the frozen GET adapter.

Loads exactly the pinned `.github/fork-release/` files of the reviewed fixed
path W, verifies their SHA256, then drives the SAME audited Client with an
injected sender. Scheme A limits this to an externally pre-reviewed same-repo
head H/Y whose event merge P has the same tree and the reviewed parents; P is
NOT an independent trust anchor and grants no production trust. The production
tag/Source/TaskContext gates are intentionally NOT called: a pull_request
rehearsal can only prove GET identity, pagination, signed redirects, bounded
streaming and zero modifying requests.
"""
from __future__ import annotations
import hashlib, json, os, sys, zipfile
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

W = Path(sys.argv[1])
assert W.is_absolute() and W.name == "fork-release", "reviewed fixed path only"
# SHA256 of the REAL LF git blobs of the four W modules as composed for this
# no-Mac candidate. These are the bytes an Ubuntu-24.04
# actions/checkout (core.autocrlf=false) produces, NOT Windows working-tree
# CRLF conversions. github_api.py loads fork_release.py and receipt.py by name,
# fork_release.py dynamically loads parity_evidence.py on import, and
# github_api.py's _streamed_parity_digests / writer digest checks also load
# parity_evidence.py: pin all four actually imported files. If W changes, every
# one of these four values must be replaced together.
FROZEN = {
    "fork_release.py": "bfb2faa9e54159124842a34ec5926303a706dcc1c1323f8726d48fa41095d262",
    "github_api.py": "041727fed3b31fbcefe1b5b5374424429545f00400d298836813a62618b27ba1",
    "receipt.py": "e4726393e84690b2cd4bb148f1a31da6104f3572fedbe4f3bbf5f3eb02a7cf49",
    "parity_evidence.py": "9c761b017f32d7b0315bcb394a52dacd411fd4f53bb8b10d4488134502a86791",
}
for name, want in FROZEN.items():
    p = W / name
    if p.is_symlink() or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != want:
        raise SystemExit("Refusing to load: frozen adapter file missing or changed: " + name)
# Do not put W or the launcher's directory on sys.path: the adapter's own
# SourceFileLoader uses absolute reviewed paths and -I -S -B removes cwd/site.
ga = SourceFileLoader("github_api", str(W / "github_api.py")).load_module()
fr = sys.modules["fork_release"]


def reviewed_module(name, path):
    """Load one byte-reviewed launcher by absolute path, no sys.path/package."""
    spec = spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise SystemExit("reviewed module could not be loaded")
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def need(name):
    v = os.environ[name]
    if not v:
        raise SystemExit("missing required input: " + name)
    return v

R, B = need("RUN_ID"), need("RUN_ATTEMPT")
H, P = need("SOURCE_SHA"), need("MERGE_SHA")
PR_NUMBER = need("PR_NUMBER")
LITE_ID = need("LITE_ARTIFACT_ID")
LITE_NAME = need("LITE_ARTIFACT_NAME")
ZIP_SHA256 = need("ZIP_SHA256")
ZIP_NAME = need("ZIP_NAME")
OUT = Path(need("PROBE_OUT"))
REPO = ga.REPO

# ---------- no-Mac gate: before any sender, GET or artifact allowlist ----------
# The Fork does not build or release macOS packages. Only the base Lite and
# credits read path remains. The cancelled local `macos`/`macos-probe` jobs
# must not appear at all; the shared upstream's optional dry-run placeholder
# may appear ONLY as the exact completed/skipped row. A queued, running,
# cancelled, failed or successful real Mac row is never "no Mac" evidence.
MACOS_RESULT = os.environ.get("MACOS_RESULT", "not-verified")
if MACOS_RESULT != "not-verified" or os.environ.get("MACOS_ARTIFACT_NAME"):
    raise SystemExit("no-Mac rehearsal accepts only macos-result not-verified")

# ---------- identity gate: PR shape, never the production tag gate ----------
if os.environ["GITHUB_REPOSITORY"] != fr.REPOSITORY or os.environ["GITHUB_REPOSITORY_ID"] != fr.REPOSITORY_ID:
    raise SystemExit("wrong repository or repository ID")
if os.environ["GITHUB_EVENT_NAME"] != "pull_request" or os.environ["GITHUB_WORKFLOW"] != "Fork release read-only check":
    raise SystemExit("not the approved pull_request rehearsal")
if os.environ["GITHUB_REF"] != f"refs/pull/{PR_NUMBER}/merge" or os.environ["GITHUB_SHA"] != P:
    raise SystemExit("pull_request ref must be refs/pull/<number>/merge and GITHUB_SHA must be P")
if os.environ["PR_HEAD_REF"] != "wojzj57/photocraft-lite-rehearsal-pr-2" or os.environ["PR_BASE_REF"] != "main":
    raise SystemExit("dedicated same-repo head branch and base required")
if os.environ["ACTOR"] != fr.ACTOR or os.environ["ACTOR_ID"] != "44139210" or os.environ["TRIGGERING_ACTOR"] != fr.ACTOR:
    raise SystemExit("approved actor required")
if not fr.SHA1_RE.fullmatch(H) or not fr.SHA1_RE.fullmatch(P) or H == P:
    raise SystemExit("H and P must be distinct full SHAs")
for k in ("RUN_ID", "RUN_ATTEMPT", "LITE_ARTIFACT_ID", "PR_NUMBER"):
    if not os.environ[k].isdigit() or int(os.environ[k]) <= 0:
        raise SystemExit("immutable numeric identity required: " + k)
if not fr.SHA256_RE.fullmatch(ZIP_SHA256):
    raise SystemExit("ZIP_SHA256 is not a bare sha256")

# ---------- sender injection: no write client can ever be constructed ----------
# ONLY the reviewed fixed launcher runs the audited real sender. Trust is the
# launcher's committed byte digest, never a PR-supplied boolean or an optional
# CI sender input: the composite derives PROBE_TRUSTED_SENDER from its bytes.
launcher = Path(need("PROBE_LAUNCHER"))
digest = hashlib.sha256(launcher.read_bytes()).hexdigest() if launcher.is_file() else ""
if launcher.is_symlink() or digest != os.environ.get("PROBE_TRUSTED_SENDER", ""):
    raise SystemExit("real sender injection requires the reviewed fixed launcher")
launch = reviewed_module("probe_launcher", launcher).launch

log = ga.CallLog()

# ---------- 1. run identity and attempt-jobs by production GET whitelist ----------
# Phase A: no artifact ID is trusted yet (a fresh runner has an empty PROBE_OUT
# and no old ID file). Only this run's identity, attempt-jobs and this run's
# paged artifact list are reachable; any metadata-by-ID or archive download
# path is refused by the launcher's empty in-process ID set before the opener.
IDS_FILE = OUT / "artifact-ids.json"
if IDS_FILE.exists():
    IDS_FILE.unlink()
read = ga.Client(launch(ga), credential=lambda: os.environ.get("GITHUB_TOKEN", ""), log=log)
run = read.get(f"{REPO}/actions/runs/{R}", "run")
if str(run.get("id")) != R or str(run.get("run_attempt")) != B:
    raise SystemExit("run identity or attempt changed")
if run.get("head_sha") != H:
    raise SystemExit("run head_sha is not H")
if (run.get("repository") or {}).get("id") != int(fr.REPOSITORY_ID) or \
   (run.get("head_repository") or {}).get("id") != int(fr.REPOSITORY_ID):
    raise SystemExit("run repository or head_repository ID mismatch")
if run.get("head_branch") not in (None, "", os.environ["PR_HEAD_REF"]):
    raise SystemExit("run head_branch is not the dedicated PR head")
actor = run.get("actor") or {}
if actor.get("login") != fr.ACTOR or str(actor.get("id")) != "44139210" or actor.get("type") != "User":
    raise SystemExit("run actor identity mismatch")
trig = run.get("triggering_actor") or {}
if trig.get("login") != fr.ACTOR or str(trig.get("id")) != "44139210":
    raise SystemExit("run triggering_actor identity mismatch")
if run.get("event") != "pull_request":
    raise SystemExit("run event is not pull_request")

# Client.pages() uses the adapter's fixed PER_PAGE=100, never a relaxed value.
jobs = read.pages(f"{REPO}/actions/runs/{R}/attempts/{B}/jobs", "attempt-jobs")
if not jobs:
    raise SystemExit("attempt-jobs returned no rows")
seen, roles = set(), []
for j in jobs:
    jid = str(j.get("id"))
    if jid in seen or str(j.get("run_id")) != R or str(j.get("run_attempt")) != B or j.get("head_sha") != H:
        raise SystemExit("duplicate ID or job from another run/attempt/head")
    seen.add(jid)
    name = str(j.get("name") or "")
    check_id = str(j.get("check_run_url") or "").rstrip("/").rsplit("/", 1)[-1]
    if not check_id.isdigit():
        raise SystemExit("check_run_url has no numeric check_run_id")
    status, conclusion = j.get("status"), j.get("conclusion")
    labels = j.get("labels")
    label_text = " ".join(str(x) for x in labels) if isinstance(labels, list) else str(labels or "")
    low = (label_text + " " + str(j.get("runner_name") or "")).lower()
    # A macOS-labelled runner is an actually attempted Mac job even under a
    # different name or casing; no queued/in-progress Mac is "no Mac". Only
    # labels/runner names count here: the exact placeholder's own name has
    # "macOS" but no macOS runner and must stay optional.
    mac_runner = any(t in low for t in ("macos", "darwin", "osx", "apple silicon",
                                        "mac-", "macos-15", "x86_64-apple", "aarch64-apple"))
    placeholder = "platforms / macOS universal"
    if mac_runner and name != placeholder:
        raise SystemExit("no-Mac rehearsal refuses an actual macOS job row")
    if name == placeholder:
        # The shared upstream dry-run placeholder is optionally allowed, but
        # ONLY as this exact completed/skipped row with no macOS runner label.
        if mac_runner or status != "completed" or conclusion != "skipped":
            raise SystemExit("the shared macOS placeholder is not strictly skipped")
    elif "macos" in name.lower() or "darwin" in name.lower():
        raise SystemExit("no-Mac rehearsal refuses an actual macOS job row")
    roles.append({"name": name,
                  "role": "workflow_call" if name.startswith("lite /") else
                          ("credits" if name.startswith("credits /") else "job"),
                  "status": status, "conclusion": conclusion,
                  "check-run-id": check_id})

# ---------- 2. this run's artifacts: paged list, then meta-by-ID ----------
artifacts = read.pages(f"{REPO}/actions/runs/{R}/artifacts", "run-artifacts")
by_name = {}
for a in artifacts:
    aid, name = str(a.get("id")), str(a.get("name") or "")
    wr = a.get("workflow_run") or {}
    if not aid.isdigit() or str(wr.get("id")) != R or str(wr.get("repository_id")) != fr.REPOSITORY_ID:
        raise SystemExit("artifact is not from this run and repository")
    if name in by_name:
        raise SystemExit("duplicate artifact name in run metadata")
    if "macos" in name.lower() or "darwin" in name.lower():
        raise SystemExit("no-Mac rehearsal refuses a macOS artifact in this run")
    by_name[name] = a

want = {"lite": LITE_NAME}
if os.environ.get("CREDITS_ARTIFACT_NAME"):
    want["credits"] = os.environ["CREDITS_ARTIFACT_NAME"]
# No "macos" role is ever added to `want`; a successful macOS job cannot
# widen the approved artifact set even if MACOS_RESULT is forged afterwards.
# Phase B: bind only the approved names to this run's paged rows. An old ID
# file or arbitrary directory input cannot widen the allowlist: the list's
# source, ownership, name, count, numeric ID and 64-hex digest are checked
# before ANY by-ID metadata or archive GET is permitted.
ids, wanted = {}, {}
for role, name in want.items():
    if name not in by_name:
        raise SystemExit("missing artifact name in this run: " + role)
    a = by_name[name]
    aid = str(a["id"])
    if not aid.isdigit() or not fr.SHA256_RE.fullmatch(str(a.get("digest", "")).removeprefix("sha256:")):
        raise SystemExit(f"{role}: bad artifact ID or digest in this run's list")
    if not isinstance(a.get("size_in_bytes"), int) or a["size_in_bytes"] <= 0 or a.get("expired") is not False:
        raise SystemExit(f"{role}: invalid size or expired in this run's list")
    if role == "lite" and aid != LITE_ID:
        raise SystemExit("Lite 12-output artifact ID disagrees with REST by-name resolution")
    if len(set(ids.values()) | {aid}) != len(ids) + 1:
        raise SystemExit("duplicate artifact ID among this run's approved roles")
    ids[role], wanted[role] = aid, a
allowed_ids = sorted(ids.values())
# Diagnostics only: the launcher receives the verified set in-process; it never
# reads this file or any other directory input to authorize a path.
IDS_FILE.write_text(json.dumps(allowed_ids) + "\n", encoding="utf-8")
sender = launch(ga, allowed_ids)
if sender is ga.urllib_sender or not callable(sender):
    raise SystemExit("fixed launcher did not supply its audited guarded sender")
read = ga.Client(sender, credential=lambda: os.environ.get("GITHUB_TOKEN", ""), log=log)
metas = {}
for role, aid in ids.items():
    # Artifact metadata is read back BY ID through the same whitelisted adapter.
    m = read.get(f"{REPO}/actions/artifacts/{aid}", f"{role}-meta")
    wr = m.get("workflow_run") or {}
    if str(m.get("id")) != aid or m.get("expired") is not False or not m.get("expires_at"):
        raise SystemExit(f"{role}: artifact expired or ID changed")
    if not isinstance(m.get("size_in_bytes"), int) or m["size_in_bytes"] <= 0:
        raise SystemExit(f"{role}: non-positive size")
    if not fr.SHA256_RE.fullmatch(str(m.get("digest", "")).removeprefix("sha256:")):
        raise SystemExit(f"{role}: bad outer digest")
    if str(wr.get("id")) != R or str(wr.get("repository_id")) != fr.REPOSITORY_ID \
            or str(wr.get("head_repository_id")) != fr.REPOSITORY_ID or wr.get("head_sha") != H:
        raise SystemExit(f"{role}: workflow_run ownership mismatch")
    if m.get("digest") != wanted[role].get("digest") or m.get("size_in_bytes") != wanted[role].get("size_in_bytes"):
        raise SystemExit(f"{role}: list and by-ID metadata disagree")
    metas[role] = m

# ---------- 3. bounded signed download + chunked member verification ----------
# download_archive itself builds GET /actions/artifacts/{id}/zip and checks the
# REST digest/size; it must see a snapshot with the already verified metadata.
# fr.Source is used only as a plain value holder for this read-only download;
# validate_source, build_snapshot, read_view and draft_plan are NOT called.
snapshot = {"artifacts": list(metas.values())}
s = fr.Source(repository_id=fr.REPOSITORY_ID, source_sha=H, tree_sha=need("HEAD_TREE"),
              run_id=R, run_attempt=B, lite_artifact_id=LITE_ID, event="pull_request")
work = OUT / "archives"
work.mkdir(parents=True, exist_ok=True)
paths = {r: ga.download_archive(read, snapshot, s, want[r], workdir=work) for r in want}
members = {r: ga.outer_members(path) for r, (path, _d) in paths.items()}
# Recompute each real outer archive's digest from disk and compare to the
# independent 12-output digest / adapter metadata, not just a digest-kind label.
outer_sha256 = {r: hashlib.sha256(path.read_bytes()).hexdigest()
                for r, (path, digest) in paths.items()}
for r, (path, digest) in paths.items():
    if outer_sha256[r] != digest or str(metas[r]["digest"]) != "sha256:" + outer_sha256[r]:
        raise SystemExit(f"{r}: recomputed outer SHA256 disagrees with the archive or metadata")
if outer_sha256["lite"] != str(metas["lite"]["digest"]).removeprefix("sha256:"):
    raise SystemExit("Lite outer bytes disagree with the independent REST digest")

# Exact flat member sets: Lite has the ZIP, sidecar, provenance and report.
lite_members = {ZIP_NAME, ZIP_NAME + ".sha256", "ci-provenance.json", "verification.json"}
if set(members["lite"]) != lite_members:
    raise SystemExit("Lite artifact member set mismatch")
if members["lite"][ZIP_NAME][1] != ZIP_SHA256:
    raise SystemExit("this run's ZIP bytes do not match the 12-output zip-sha256")
with zipfile.ZipFile(work / (ids["lite"] + ".zip")) as zf:
    text = zf.read(ZIP_NAME + ".sha256").decode("ascii").strip()
if text.split()[0] != ZIP_SHA256:
    raise SystemExit("Lite sidecar disagrees with the real ZIP")
if "credits" in want and not members["credits"]:
    raise SystemExit("contributor snapshot is empty")
if any("macos" in r or "darwin" in r for r in want) or \
        any("macos" in n.lower() or "darwin" in n.lower()
            for r in members.values() for n in r):
    raise SystemExit("no-Mac rehearsal refuses macOS archive members")

# ---------- 4. zero modifying requests, redacted log only ----------
if log.modifying():
    raise SystemExit("a modifying request was constructed")
if any(c["method"] != "GET" or c["body-len"] for c in log.calls):
    raise SystemExit("non-GET or body-bearing call in the read log")
for c in log.calls:
    if "<query-redacted>" not in c["url"] or "sig=" in c["url"] or "Bearer " in json.dumps(c["headers"]):
        raise SystemExit("unredacted URL or credential in call log")
    if c["host"] == "<signed-download-host>" and c["headers"].get("Authorization"):
        raise SystemExit("credential leaked to a signed download host")
signed_hops = [c for c in log.calls if c["host"] == "<signed-download-host>"]
if not signed_hops:
    raise SystemExit("no signed download redirect was exercised")

summary = {
    "rehearsal": True, "publish": False, "event": "pull_request",
    "ref-shape": f"refs/pull/<number>/merge", "run-id": R, "attempt": B,
    "head-sha": H, "merge-sha": P, "run-status": run.get("status"),
    "per-page": ga.PER_PAGE, "pagination": "adapter Client.pages with fixed PER_PAGE",
    "jobs-count": len(roles), "job-roles": roles,
    "artifacts": {r: {"id": ids[r], "name": want[r], "size": metas[r]["size_in_bytes"],
                      "outer-sha256": outer_sha256[r], "expired": False,
                      "members": {n: {"size": v[0], "sha256": v[1]} for n, v in members[r].items()}}
                  for r in want},
    "signed-download-host-class": "productionresultssa<N>.blob.core.windows.net",
    "macos-result": MACOS_RESULT,
    "read-calls": len(log.calls), "modifying-calls": 0,
    "methods": sorted(set(log.methods())),
    "adapter-file-sha256": FROZEN,
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
(OUT / "call-log.json").write_text(json.dumps(log.calls, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print("read-only adapter probe: run=%s attempt=%s jobs=%s artifacts=%s GET-calls=%s signed-hops=%s modifying=0"
      % (R, B, len(roles), ",".join(ids.values()), len(log.calls), len(signed_hops)))
