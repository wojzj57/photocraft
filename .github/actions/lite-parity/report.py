#!/usr/bin/env python3
"""Pure parity.json contract: producer binding and consumer-side checks.

This module is the standard-library-only, non-executing parse/check entry
point. It has no network client, no subprocess, no Node/JS import, no ZIP
extraction of executable content and no WASM execution. The release-side
inventory can import `json_loads`, `verify_release_fields`, `verify_cases`
and `verify_digests` on the carrier's `parity.json` bytes plus independently
downloaded real bytes, without running any candidate script.

The producer (`build_report`) only writes fields it recomputed from the
reviewed identity, the six independently hashed real byte strings, and a
real pinned-consumer diagnostic result. `verify_digests` refuses a field
that is absent, wrongly typed, duplicated or different from those bytes.
"""

from __future__ import annotations

import hashlib
import json

from identity import (CONSUMER_COMMIT, CONSUMER_LOCK_SHA256,
                      CONSUMER_PACKAGE_SHA256, Refuse as _IdRefuse,
                      json_loads)

SHA256_KEYS = ("web-artifact-sha256", "lite-artifact-sha256",
               "web-zip-sha256", "lite-zip-sha256",
               "web-wasm-sha256", "lite-wasm-sha256")
CASE_NAMES = ("blue", "red", "OLD", "NEW", "shadow", "bevel", "adjustments")
CASE_SHA_KEYS = ("psd-sha256", "lite-png-sha256", "web-png-sha256",
                 "rgba-sha256")
PARITY_ASSERTIONS = ("visibility-toggle", "uncached-text-redraw",
                     "text-bounds", "font-registration", "reuse-after-error",
                     "abi-interface-version", "abi-engine-version",
                     "raw-size", "gzip9-size", "brotli-q11-size")
EXTRA_ASSERTIONS = ("public-factory-web", "public-factory-lite",
                    "runtime-web", "runtime-lite", "no-lite-marker-on-web",
                    "lite-marker-on-lite", "full-web-private-abi",
                    "consumer-smoke", "compiled-module-web",
                    "compiled-module-lite")
REQUIRED_ASSERTIONS = PARITY_ASSERTIONS + EXTRA_ASSERTIONS
REQUIRED_RELEASE_FIELDS = ("passed", "version", "head", "tree", "run-id",
                           "run-attempt", "web-artifact-id",
                           "lite-artifact-id", "consumer-commit",
                           "cases", "assertions") + SHA256_KEYS
SHA1_RE = __import__("re").compile(r"^[0-9a-f]{40}$")
SHA256_RE = __import__("re").compile(r"^[0-9a-f]{64}$")


class Refuse(_IdRefuse):
    """A parity contract check failed: stop, never report success."""


def _sha256(v):
    if not isinstance(v, str) or not SHA256_RE.fullmatch(v):
        raise Refuse(f"not a bare lowercase SHA256: {v!r}")
    return v


def _strict_bool(v, what):
    if v is not True and v is not False:
        raise Refuse(f"{what} is not a boolean")
    return v


def _strict_int(v, what):
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise Refuse(f"{what} is not a nonnegative integer")
    return v


def _png_sha_equal(case):
    if case["lite-png-sha256"] != case["web-png-sha256"]:
        raise Refuse(f"case {case['name']!r}: PNG SHA differs between Web and Lite")


# ---------------------------------------------------------------------------
# Real consumer diagnostic result -> frozen case/assertion records
# ---------------------------------------------------------------------------

def cases_from_kit(kit: dict) -> list[dict]:
    """Convert the pinned consumer's real 7-sample result, refusing anything
    unavailable, skipped, partial, only-pixel-equal or internally inconsistent.
    """
    if not isinstance(kit, dict) or kit.get("passed") is not True \
            or kit.get("errors"):
        raise Refuse("consumer result is not an explicit, error-free pass")
    summary = kit.get("summary")
    if not isinstance(summary, dict) or summary.get("passed") is not True \
            or summary.get("failedChecks") != 0 \
            or summary.get("samplesPassed") != len(CASE_NAMES) \
            or summary.get("samplesTotal") != len(CASE_NAMES):
        raise Refuse("consumer summary is not a complete seven-sample pass")
    runtime = kit.get("behaviour", {}).get("runtime", {})
    for side in ("web", "lite"):
        r = runtime.get(side)
        if not isinstance(r, dict) or r.get("available") is not True \
                or r.get("cause") not in (None, ""):
            raise Refuse(f"consumer {side} runtime is unavailable or skipped")
    options = kit.get("options", {})
    if options.get("samples") != list(CASE_NAMES):
        raise Refuse("consumer did not run the exact seven product cases")
    rows = kit.get("samples")
    if not isinstance(rows, list) or len(rows) != len(CASE_NAMES):
        raise Refuse("consumer result lacks the seven product cases")
    out = []
    for row, expected in zip(rows, CASE_NAMES):
        if not isinstance(row, dict) or row.get("name") != expected \
                or row.get("status") != "passed":
            raise Refuse(f"consumer case {expected!r} is missing, failed or skipped")
        if row.get("pngShaEqual") is not True or row.get("rgbaShaEqual") is not True:
            raise Refuse(f"consumer case {expected!r} did not prove bytes and RGBA")
        w, l = row.get("web"), row.get("lite")
        if not isinstance(w, dict) or not isinstance(l, dict):
            raise Refuse(f"consumer case {expected!r} lacks both real outputs")
        for k in ("pngSha256", "rgbaSha256"):
            _sha256(w.get(k, ""))
            _sha256(l.get(k, ""))
        _sha256(row.get("psdSha256", ""))
        if w["psdSha256"] != row["psdSha256"] or l["psdSha256"] != row["psdSha256"]:
            raise Refuse(f"consumer case {expected!r} used different PSD bytes")
        if w["pngSha256"] != l["pngSha256"] or w["rgbaSha256"] != l["rgbaSha256"]:
            raise Refuse(f"consumer case {expected!r} PNG or RGBA differs")
        for k in ("pngBytes", "width", "height", "rgbaBytes"):
            if _strict_int(w.get(k), k) != _strict_int(l.get(k), k):
                raise Refuse(f"consumer case {expected!r} decoded shape differs")
        if w["pngBytes"] <= 0 or w["rgbaBytes"] <= 0 \
                or w["width"] <= 0 or w["height"] <= 0 \
                or w["rgbaBytes"] != w["width"] * w["height"] * 4:
            raise Refuse(f"consumer case {expected!r} has no real decoded pixels")
        dec = row.get("decoded")
        if not isinstance(dec, dict) or dec.get("web", {}).get("rgbaSha256") != w["rgbaSha256"] \
                or dec.get("lite", {}).get("rgbaSha256") != l["rgbaSha256"]:
            raise Refuse(f"consumer case {expected!r} decoded RGBA is inconsistent")
        if _strict_int(row.get("differentPixels"), "differentPixels") != 0 \
                or _strict_int(row.get("maxChannelDelta"), "maxChannelDelta") != 0:
            raise Refuse(f"consumer case {expected!r} reports a pixel difference")
        out.append({
            "name": expected,
            "png_equal": True, "rgba_equal": True,
            "psd-sha256": row["psdSha256"],
            "lite-png-sha256": l["pngSha256"],
            "web-png-sha256": w["pngSha256"],
            "rgba-sha256": w["rgbaSha256"],
            "different-pixels": 0, "max-channel-delta": 0,
        })
    return out


def assertions_from_kit(kit: dict) -> dict:
    """Freeze the reviewed consumer/ABI/font/text/compression assertions."""
    if not isinstance(kit, dict):
        raise Refuse("consumer result is not an object")
    consumer = kit.get("consumer", {})
    if consumer.get("head") != CONSUMER_COMMIT \
            or consumer.get("packageSha256") != CONSUMER_PACKAGE_SHA256 \
            or consumer.get("lockSha256") != CONSUMER_LOCK_SHA256:
        raise Refuse("consumer is not the pinned commit with the reviewed lock")
    behaviour = kit.get("behaviour", {})
    public = behaviour.get("publicFactory", {})
    runtime = behaviour.get("runtime", {})
    modules = kit.get("modules", {})
    compression = kit.get("compression", {})
    fonts = behaviour.get("fonts", {})
    errors = behaviour.get("errors", {})
    bounds = behaviour.get("textBounds", {})
    smoke = behaviour.get("smoke", {})
    # The diagnostic's own TOP-LEVEL check list is the authority for every
    # assertion. A missing, false or non-boolean check never becomes `true`.
    checks = kit.get("checks")
    if not isinstance(checks, list) or not checks:
        raise Refuse("consumer diagnostic has no real top-level check list")
    by_name = {}
    for c in checks:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) \
                or c.get("pass") is not True or c["name"] in by_name:
            raise Refuse("consumer diagnostic has a failed, duplicate or malformed check")
        by_name[c["name"]] = c
    for name in REQUIRED_ASSERTIONS:
        if name not in by_name:
            raise Refuse(f"consumer diagnostic has no real {name!r} check")
    for side in ("web", "lite"):
        if runtime.get(side, {}).get("available") is not True:
            raise Refuse(f"consumer {side} private runtime is unavailable")
        c = compression.get(side, {})
        if not isinstance(c, dict) or c.get("roundTripMatchesRaw") is not True \
                or any(not isinstance(c.get(k), int) or isinstance(c.get(k), bool)
                       or c[k] <= 0 for k in ("raw", "gzip9", "brotliQ11Lgwin24")):
            raise Refuse(f"consumer {side} compression round-trip failed")
        if modules.get(side, {}).get("bytes") != c["raw"]:
            raise Refuse(f"consumer {side} module size disagrees with compression")
    if modules.get("web", {}).get("liteMarker") is not False \
            or modules.get("lite", {}).get("liteMarker") is not True:
        raise Refuse("consumer did not classify exactly one Lite module")
    if public.get("web", {}).get("available") is not True \
            or public.get("lite", {}).get("available") is not True:
        raise Refuse("public factory did not load both raw modules")
    if not isinstance(fonts.get("result"), dict) or fonts["result"].get("rendered") is not True \
            or not isinstance(fonts.get("fonts"), list) or not fonts["fonts"]:
        raise Refuse("legal external font registration did not really render")
    if not all(errors.get(k, {}).get("rejected") is True
               for k in ("empty", "truncated", "garbage")) \
            or errors.get("reuseAfterError", {}).get("ok") is not True:
        raise Refuse("invalid inputs or reuse-after-error behaved wrongly")
    rect_ok = lambda q: isinstance(q, list) and len(q) == 4 \
        and all(isinstance(v, int) and not isinstance(v, bool) for v in q) \
        and q[2] > q[0] and q[3] > q[1]
    if not rect_ok(bounds.get("OLD")) or not rect_ok(bounds.get("NEW")) \
            or bounds["OLD"] == bounds["NEW"]:
        raise Refuse("text bounds are not one changed positive-area rectangle")
    if smoke.get("exit") != 0:
        raise Refuse("consumer integration smoke did not pass")
    if runtime.get("web", {}).get("cause") == "private-Web-layout-unsupported":
        raise Refuse("full-Web private ABI was not identified by the fixed consumer")
    return {name: True for name in REQUIRED_ASSERTIONS}


# ---------------------------------------------------------------------------
# Producer: one canonical, bound report
# ---------------------------------------------------------------------------

def build_report(ident: dict, digests: dict, kit: dict, *,
                 consumer_dist_sha256: str, web_restore: dict) -> dict:
    """Build parity.json from recomputed digests and a real consumer result.

    `digests` must be SHA256 of the six real byte strings: two Actions outer
    archives, two product ZIPs and the two restored/extracted modules. The
    kit's module digests must agree with the Web/Lite module digests here.
    """
    for key in SHA256_KEYS:
        _sha256(digests.get(key, ""))
    if len({digests[k] for k in SHA256_KEYS}) != len(SHA256_KEYS):
        raise Refuse("the six real byte strings do not have six distinct digests")
    _sha256(consumer_dist_sha256)
    if not isinstance(web_restore, dict) \
            or web_restore.get("format") != "photocraft-parts 1" \
            or web_restore.get("lite-marker") is not False \
            or not isinstance(web_restore.get("parts"), int) \
            or isinstance(web_restore.get("parts"), bool) \
            or web_restore["parts"] <= 0:
        raise Refuse("Web restoration was not a real ordered-parts success")
    kit_modules = kit.get("modules", {})
    if kit_modules.get("web", {}).get("sha256") != digests["web-wasm-sha256"] \
            or kit_modules.get("lite", {}).get("sha256") != digests["lite-wasm-sha256"]:
        raise Refuse("consumer modules are not the two restored/extracted modules")
    cases = cases_from_kit(kit)
    assertions = assertions_from_kit(kit)
    doc = {
        "schema": 1,
        "passed": True,
        "version": ident["version"], "head": ident["head"],
        "tree": ident["tree"], "run-id": ident["run-id"],
        "run-attempt": ident["run-attempt"],
        "web-artifact-id": ident["web-artifact-id"],
        "lite-artifact-id": ident["lite-artifact-id"],
        "consumer-commit": CONSUMER_COMMIT,
        "consumer": {
            "head": CONSUMER_COMMIT,
            "package-sha256": CONSUMER_PACKAGE_SHA256,
            "lock-sha256": CONSUMER_LOCK_SHA256,
            "dist-sha256": consumer_dist_sha256,
        },
        "web-restore": dict(web_restore),
        "assertions": assertions,
        "cases": cases,
    }
    doc.update({k: digests[k] for k in SHA256_KEYS})
    verify_release_fields(doc, ident)
    verify_cases(doc, ident)
    verify_digests(doc, digests)
    return doc


# ---------------------------------------------------------------------------
# Consumer-side checks (also usable from the trusted release-side inventory)
# ---------------------------------------------------------------------------

def verify_release_fields(doc: dict, ident: dict) -> None:
    """The frozen e326be4 contract, plus strict per-case SHA equality."""
    if not isinstance(doc, dict):
        raise Refuse("parity report is not an object")
    missing = [k for k in REQUIRED_RELEASE_FIELDS if k not in doc]
    if missing:
        raise Refuse(f"parity report is missing required fields: {missing!r}")
    if doc["passed"] is not True:
        raise Refuse("parity report is not an explicit boolean pass")
    for key, ident_key in (("version", "version"), ("head", "head"),
                           ("tree", "tree"), ("run-id", "run-id"),
                           ("run-attempt", "run-attempt"),
                           ("web-artifact-id", "web-artifact-id"),
                           ("lite-artifact-id", "lite-artifact-id")):
        if doc[key] != ident[ident_key]:
            raise Refuse(f"parity report is not bound to this candidate on {key}")
    if doc["consumer-commit"] != CONSUMER_COMMIT:
        raise Refuse("parity report does not pin the reviewed consumer commit")
    for key in SHA256_KEYS:
        _sha256(doc[key])
    assertions = doc["assertions"]
    if not isinstance(assertions, dict) or \
            any(assertions.get(k) is not True for k in REQUIRED_ASSERTIONS):
        raise Refuse("parity report lacks a real consumer/ABI/text/font assertion")
    if any(isinstance(v, str) and v in ("unavailable", "skipped")
           for v in doc.values()):
        raise Refuse("parity report contains unavailable or skipped status")


def verify_cases(doc: dict, ident: dict | None = None) -> None:
    """Exactly seven named cases, real PNG bytes/RGBA and zero differences."""
    cases = doc.get("cases")
    if not isinstance(cases, list) or len(cases) != len(CASE_NAMES) \
            or {c.get("name") if isinstance(c, dict) else None for c in cases} \
            != set(CASE_NAMES):
        raise Refuse("parity report lacks the seven named product cases")
    seen = set()
    for c in cases:
        if not isinstance(c, dict) or c["name"] in seen:
            raise Refuse("parity case is malformed or duplicated")
        seen.add(c["name"])
        if c.get("png_equal") is not True or c.get("rgba_equal") is not True:
            raise Refuse("parity case did not prove both PNG bytes and RGBA equality")
        for k in CASE_SHA_KEYS:
            _sha256(c.get(k, ""))
        if c.get("different-pixels") != 0 or isinstance(c.get("different-pixels"), bool) \
                or c.get("max-channel-delta") != 0 \
                or isinstance(c.get("max-channel-delta"), bool):
            raise Refuse("parity case reports a real pixel or channel difference")
        if not isinstance(c.get("different-pixels"), int) \
                or not isinstance(c.get("max-channel-delta"), int):
            raise Refuse("parity case difference counts are not integers")
        _png_sha_equal(c)


def verify_digests(doc: dict, recomputed: dict) -> None:
    """Recompute all six digests from independent real bytes; refuse mismatch.

    `recomputed` maps the six SHA256_KEYS to hashlib.sha256(real_bytes).hexdigest()
    values supplied by the consumer. No self-reported digest is trusted.
    """
    if not isinstance(doc, dict) or not isinstance(recomputed, dict):
        raise Refuse("digest verification needs a report and real byte digests")
    for key in SHA256_KEYS:
        _sha256(doc.get(key, ""))
        _sha256(recomputed.get(key, ""))
        if doc[key] != recomputed[key]:
            raise Refuse(f"parity report {key} does not match the real bytes")
    if len({doc[k] for k in SHA256_KEYS}) != len(SHA256_KEYS):
        raise Refuse("parity report reuses one digest for two different inputs")


def canonical_bytes(doc: dict) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8") + b"\n"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
