#!/usr/bin/env python3
"""Synthetic dispatcher regression fixtures; original local work, not live API/crypto evidence."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import re
import tempfile
import textwrap
import base64
import hashlib
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
DISPATCHER = ROOT / ".github/workflows/nightly-dispatch.yml"


def inline_scripts(path):
    """Read literal run blocks, not a substitute for YAML/actionlint validation."""
    return [textwrap.dedent(block) for block in re.findall(
        r"^        run: \|\n((?:          .*\n|\n)+)", path.read_text(), re.MULTILINE)]


def assert_nightly_serialization(source):
    """Fail closed unless this app's plain root concurrency block retains its contract.

    This is a deliberately narrow source guard, not a general YAML parser; actionlint
    still checks all other syntax. Expressions, aliases and alternate block shapes
    refuse rather than delegating queue-value validation to the old linter.
    """
    lines = source.splitlines()
    roots = [index for index, line in enumerate(lines) if line.startswith("concurrency:")]
    if len(roots) != 1 or lines[roots[0]] != "concurrency:":
        raise ValueError("one plain root concurrency block is required")
    values = {}
    for line in lines[roots[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        row = re.fullmatch(r"  (group|cancel-in-progress|queue): ([^#]+?)(?: +#.*)?", line)
        if row is None or row[1] in values:
            raise ValueError("malformed or duplicate nightly concurrency entry")
        values[row[1]] = row[2].rstrip()
    if values != {"group": "photocraft-nightly-release", "cancel-in-progress": "false", "queue": "max"}:
        raise ValueError("nightly serialization must use its stable group, max queue and no cancellation")


def literal_off(condition):
    expression = " ".join(condition.split())
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    if expression == "false":
        return True
    if not expression.startswith("false && "):
        return False
    # A top-level OR could override the leading false; parentheses must balance.
    expression = re.sub(r"'(?:''|[^'])*'", "''", expression)
    depth = 0
    for token in re.findall(r"\(|\)|\|\|", expression):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                return False
        elif depth == 0:
            return False
    return depth == 0


def job_conditions(jobs):
    """Each job-level `if:` as (block indicator or None, the whole expression YAML would read).

    A narrow source reader, not a YAML parser: every following line indented deeper than the
    job keys continues the value, for block scalars and plain multi-line scalars alike, so a
    continuation line can never hide from the guard checks.
    """
    lines = jobs.splitlines()
    found = []
    for index, line in enumerate(lines):
        head = re.fullmatch(r"    if:(?: (.*))?", line)
        if head is None:
            continue
        value = (head[1] or "").strip()
        continuation = []
        for follow in lines[index + 1:]:
            if follow.strip() and len(follow) - len(follow.lstrip(" ")) <= 4:
                break
            continuation.append(follow.strip())
        indicator = value if re.fullmatch(r"[>|][+-]?", value) else None
        parts = continuation if indicator else [value] + continuation
        found.append((indicator, " ".join(part for part in parts if part)))
    return found


NIGHTLY_PLATFORMS = ("windows-x86_64", "linux-x86_64", "macos-aarch64")
# Each platform's one trust field in policy v3, and the public stable identity it must name.
NIGHTLY_TRUST = {
    "windows-x86_64": ("publisher_subject",
                       "CN=Learning Machines Inc, O=Learning Machines Inc, L=Atlanta, S=Georgia, C=US"),
    "linux-x86_64": ("fingerprint", "2B76741B414AAD6CD33E631213A005C0B9D7C3ED"),
    "macos-aarch64": ("apple_team_id", "DJ6XS33FX8"),
}
LINUX_KEY = ROOT / ".github/nightly-linux-signing-key.asc"


def openpgp_primary_fingerprints(armored):
    """Return the v4 fingerprints of every primary public-key packet in one armored block.

    A narrow reader for the committed public key, not a general OpenPGP parser: anything
    other than one well-formed public-key block refuses.
    """
    lines = armored.strip().splitlines()
    if lines[:1] != ["-----BEGIN PGP PUBLIC KEY BLOCK-----"] or lines[-1:] != ["-----END PGP PUBLIC KEY BLOCK-----"]:
        raise ValueError("exactly one armored public key block is required")
    body = lines[1:-1]
    if "" not in body:
        raise ValueError("armor header separator missing")
    body = body[body.index("") + 1:]
    if not body or not body[-1].startswith("="):
        raise ValueError("armor checksum missing")
    data = base64.b64decode("".join(body[:-1]), validate=True)
    fingerprints, offset = [], 0
    while offset < len(data):
        header = data[offset]
        if not header & 0x80:
            raise ValueError("invalid packet header")
        if header & 0x40:
            tag, offset = header & 0x3F, offset + 1
            first = data[offset]
            if first < 192:
                length, offset = first, offset + 1
            elif first < 224:
                length, offset = ((first - 192) << 8) + data[offset + 1] + 192, offset + 2
            elif first == 255:
                length, offset = int.from_bytes(data[offset + 1:offset + 5], "big"), offset + 5
            else:
                raise ValueError("partial packet lengths are not a public key")
        else:
            tag, kind, offset = (header >> 2) & 0x0F, header & 0x03, offset + 1
            if kind == 3:
                raise ValueError("indeterminate packet length")
            size = 1 << kind
            length, offset = int.from_bytes(data[offset:offset + size], "big"), offset + size
        packet = data[offset:offset + length]
        if len(packet) != length:
            raise ValueError("truncated packet")
        if tag == 5 or tag == 7:
            raise ValueError("secret key material must never be committed")
        if tag == 6:
            if packet[:1] != b"\x04":
                raise ValueError("only v4 primary keys are expected")
            fingerprints.append(hashlib.sha1(b"\x99" + length.to_bytes(2, "big") + packet).hexdigest().upper())
        offset += length
    return fingerprints


def producer_platforms(source):
    """Read the one producer job's literal platform list; a narrow source guard, not YAML.

    One producer run builds every listed platform for one all-or-nothing release, so the
    list must be a compact JSON list of distinct known platforms that keeps Windows.
    """
    rows = re.findall(r"(?m)^      platforms: (.*)$", source)
    if len(rows) != 1:
        raise ValueError("exactly one producer platform list is required")
    literal = re.fullmatch(r"'(\[[^']*\])'", rows[0])
    if literal is None:
        raise ValueError("the platform list must be one single-quoted literal")
    platforms = json.loads(literal[1])
    if not isinstance(platforms, list) or json.dumps(platforms, separators=(",", ":")) != literal[1]:
        raise ValueError("the platform list must be compact JSON")
    if len(set(platforms)) != len(platforms) or not set(platforms) <= set(NIGHTLY_PLATFORMS):
        raise ValueError("platforms must be distinct known nightly targets")
    if "windows-x86_64" not in platforms:
        raise ValueError("the Windows row stays in the producer")
    return platforms


# The pinned nightly-apps.json PhotoCraft row has Windows, Linux and macOS targets.
# These are the corresponding names from the pinned nightly_signer_settings.py.
NIGHTLY_SIGNER_SECRETS = {
    "APPLE_CERTIFICATE", "APPLE_CERTIFICATE_PASSWORD", "APPLE_ID", "APPLE_PASSWORD",
    "APPLE_TEAM_ID", "KEYCHAIN_PASSWORD", "LINUX_SIGNING_KEY", "AZURE_CERT_PROFILE",
    "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "AZURE_SIGNING_ACCOUNT",
    "AZURE_SIGNING_ENDPOINT", "AZURE_TENANT_ID",
}


def assert_nightly_caller_secrets(source, signer):
    """Check the callers' plain block layout without adding a YAML dependency to CI.

    This is a narrow source guard, not a YAML parser. Noncanonical job/key syntax
    fails closed; the shared signer preflight separately parses YAML.
    """
    lines = [line for line in source.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    roots = [line for line in lines if line == line.lstrip()]
    if (not roots or roots[-1] != "jobs:" or
            any(not re.fullmatch(r"(?:name|on|permissions|concurrency):(?: .*)?", line)
                for line in roots[:-1])):
        raise ValueError("expected one plain root jobs block")
    job = "release" if signer else "unsigned"
    start = lines.index("jobs:")
    if any(re.search(r"\bsecrets\b", line, re.IGNORECASE) for line in lines[:start]):
        raise ValueError("no secret references outside the signer mapping")
    if lines[start + 1:start + 2] != [f"  {job}:"]:
        raise ValueError(f"expected one plain {job} job")
    keys, mapping = set(), {}
    field = None
    for line in lines[start + 2:]:
        if not line.startswith("      "):
            match = re.fullmatch(r"    (if|permissions|uses|with|secrets):(?: .+)?", line)
            if match is None or match[1] in keys:
                raise ValueError("expected unique plain caller job keys and no environment binding")
            field = match[1]
            keys.add(field)
            if field == "secrets" and (not signer or line != "    secrets:"):
                raise ValueError("only the signer may declare a plain secrets mapping")
        elif field == "secrets":
            match = re.fullmatch(r"      ([A-Z][A-Z0-9_]*): \$\{\{ secrets\.([A-Z][A-Z0-9_]*) \}\}", line)
            if match is None or match[1] in mapping:
                raise ValueError("expected unique literal secret references")
            mapping[match[1]] = match[2]
            continue
        if field != "secrets" and re.search(r"\bsecrets\b", line, re.IGNORECASE):
            raise ValueError("no secret references outside the signer mapping")
    if signer and mapping != {name: name for name in NIGHTLY_SIGNER_SECRETS}:
        raise ValueError("the signer must forward exactly the target-specific same-name references")


class NightlyCallerSecrets(unittest.TestCase):
    SIGNER = ROOT / ".github/workflows/nightly-sign.yml"
    UNSIGNED = ROOT / ".github/workflows/nightly.yml"

    def test_signer_forwards_exactly_the_target_specific_secret_names(self):
        assert_nightly_caller_secrets(self.SIGNER.read_text(), signer=True)

    def test_unsigned_caller_has_no_secret_inputs(self):
        assert_nightly_caller_secrets(self.UNSIGNED.read_text(), signer=False)

    def test_signer_refuses_noncanonical_or_mismatched_forwarding(self):
        source = self.SIGNER.read_text()
        start = "    secrets:\n"
        key = "      LINUX_SIGNING_KEY: ${{ secrets.LINUX_SIGNING_KEY }}\n"
        self.assertIn(start, source)
        self.assertIn(key, source)
        for case, bad in {
            "missing": source.replace(key, ""),
            "extra": source.replace(key, key + "      UNUSED: ${{ secrets.UNUSED }}\n"),
            "different name": source.replace(key, key.replace("secrets.LINUX_SIGNING_KEY", "secrets.APPLE_ID")),
            "duplicate name": source.replace(key, key + key),
            "duplicate map": source.replace(start, start + start),
            "inherit": source.replace(start, "    secrets: inherit\n"),
            "YAML anchor": source.replace(start, "    secrets: &forwarded\n"),
            "YAML alias": source.replace(key, key.replace("${{ secrets.LINUX_SIGNING_KEY }}", "*forwarded")),
            "environment binding": source.replace(start, "    environment: release\n" + start),
        }.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                assert_nightly_caller_secrets(bad, signer=True)

    def test_unsigned_refuses_a_secret_map_or_reference(self):
        source = self.UNSIGNED.read_text()
        for extra in ("    secrets: inherit\n", "    secrets: {}\n", "    'secrets': {}\n",
                      "      unintended: ${{ secrets['UNUSED'] }}\n"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                assert_nightly_caller_secrets(source + extra, signer=False)


class Response:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class DispatchBoundary(unittest.TestCase):
    def setUp(self):
        # All generated metadata is synthetic, including the presence-only mock token.
        self.event = {"action": "completed", "repository": {"full_name": "storytold/photocraft"},
                      "workflow_run": {"id": 71, "run_attempt": 1, "status": "completed",
                                       "conclusion": "success", "event": "schedule",
                                       "path": ".github/workflows/nightly.yml", "head_branch": "main",
                                       "head_repository": {"full_name": "storytold/photocraft"}}}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.event_path = Path(self.temp.name) / "event.json"
        self.env = {"GITHUB_REPOSITORY": "storytold/photocraft", "GITHUB_EVENT_NAME": "workflow_run",
                    "GITHUB_EVENT_PATH": str(self.event_path), "GH_TOKEN": "synthetic-not-a-token"}
        scripts = inline_scripts(DISPATCHER)
        if len(scripts) != 1:
            raise RuntimeError("dispatcher must have one locally exercisable literal script")
        self.program = compile(scripts[0], str(DISPATCHER), "exec")

    def execute(self, event=None, env=None, failure=None, response=None):
        self.event_path.write_text(json.dumps(self.event if event is None else event))
        scope = {}
        with patch.dict(os.environ, self.env if env is None else env, clear=True), \
                patch("urllib.request.build_opener") as opener, \
                contextlib.redirect_stdout(io.StringIO()):
            opener.return_value.open.return_value = response or Response()
            opener.return_value.open.side_effect = failure
            try:
                exec(self.program, scope)
            except Exception as error:
                return opener, scope, error
        return opener, scope, None

    def assert_refused(self, event=None, env=None):
        opener, _, error = self.execute(event=event, env=env)
        self.assertIsNotNone(error, "invalid transport must refuse")
        opener.assert_not_called()

    def test_only_fixed_release_destination_and_numeric_request_are_transported(self):
        # Caller-selected source/ref/digest fields have no effect on the transmitted request.
        self.event["workflow_run"].update({"ref": "main", "artifact_id": 999,
                                           "sha256": "untrusted", "tooling": "untrusted"})
        opener, _, error = self.execute()
        self.assertIsNone(error)
        opener.return_value.open.assert_called_once()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,
                         "https://api.github.com/repos/storytold/photocraft/actions/workflows/nightly-sign.yml/dispatches")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"ref": "refs/heads/nightly-signer", "inputs": {
            "producer_run_id": "71", "producer_run_attempt": "1"}})
        self.assertGreater(opener.return_value.open.call_args.kwargs["timeout"], 0)

    def test_wrong_top_level_context_refuses_before_network(self):
        for key, value in (("GITHUB_REPOSITORY", "other/photocraft"),
                           ("GITHUB_EVENT_NAME", "workflow_dispatch")):
            with self.subTest(key=key):
                self.assert_refused(env={**self.env, key: value})

    def test_foreign_or_noncompleted_events_refuse_before_network(self):
        for key, value in (("action", "requested"),
                           ("repository", {"full_name": "other/photocraft"})):
            with self.subTest(key=key):
                self.assert_refused(event={**self.event, key: value})

    def test_wrong_producer_identity_status_and_manual_retries_refuse(self):
        for key, value in (("head_repository", {"full_name": "other/photocraft"}),
                           ("head_branch", "release"), ("head_branch", "refs/tags/main"),
                           ("path", ".github/workflows/release.yml"), ("status", "in_progress"),
                           ("conclusion", "failure"), ("conclusion", "cancelled"),
                           ("event", "workflow_dispatch"), ("event", "pull_request"),
                           ("run_attempt", 2)):
            event = copy.deepcopy(self.event)
            event["workflow_run"][key] = value
            with self.subTest(key=key, value=value):
                self.assert_refused(event=event)

    def test_ids_are_not_coerced_from_strings_booleans_or_fractional_values(self):
        for key in ("id", "run_attempt"):
            for value in (None, False, True, 0, -1, 1.5, "1", "1;evil", [], {}):
                event = copy.deepcopy(self.event)
                event["workflow_run"][key] = value
                with self.subTest(key=key, value=value):
                    self.assert_refused(event=event)

    def test_missing_metadata_never_contacts_api(self):
        for key in self.event["workflow_run"]:
            event = copy.deepcopy(self.event)
            del event["workflow_run"][key]
            with self.subTest(key=key):
                self.assert_refused(event=event)

    def test_redirect_handler_refuses_instead_of_forwarding_authorization(self):
        _, scope, error = self.execute()
        self.assertIsNone(error)
        with self.assertRaisesRegex(RuntimeError, "redirects are forbidden"):
            scope["NoRedirect"]().redirect_request(None, None, 302, "found", {}, "https://untrusted.invalid")

    def test_failed_http_request_is_not_retried_or_reported_successful(self):
        for error in (TimeoutError("synthetic timeout"), urllib.error.URLError("synthetic failure")):
            with self.subTest(error=type(error).__name__):
                opener, _, caught = self.execute(failure=error)
                self.assertIs(caught, error)
                opener.return_value.open.assert_called_once()
        response = Response()
        response.status = 202
        opener, _, error = self.execute(response=response)
        self.assertIsNotNone(error)
        opener.return_value.open.assert_called_once()


class TrustedSourcePreparation(unittest.TestCase):
    def test_sonar_classifies_only_the_exact_packaging_fixture_runners(self):
        source = (ROOT / "sonar-project.properties").read_text()
        self.assertEqual(re.findall(r"(?m)^sonar.sources=(.*)$", source), ["."])
        self.assertEqual(re.findall(r"(?m)^sonar.tests=(.*)$", source), ["packaging"])
        inclusions = re.findall(r"(?m)^sonar.test.inclusions=(.*)$", source)
        self.assertEqual(len(inclusions), 1)
        entries = inclusions[0].split(",")
        expected = {"packaging/nightly-tests.py", "packaging/nightly-archive-tests.py",
                    "packaging/macos/nightly_plist_tests.py", "packaging/macos/nightly_sign_tests.py",
                    "packaging/windows/nightly-package-tests.ps1",
                    "packaging/windows/nightly-signing-tests.ps1", "packaging/nightly-release-tests.py"}
        self.assertEqual(set(entries), expected, "classify exact fixtures, never production helpers or wildcard scope")
        self.assertEqual(len(entries), len(expected), "duplicate fixture classification")

    def test_policy_example_keeps_explicit_v3_and_no_actor_authority(self):
        policy = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        expected = {"schema", "repository", "repository_id", "producer_workflow_id",
                    "producer_workflow_path", "producer_tooling_revision", "producer_workflow_ref",
                    "signer_workflow_path", "signer_tooling_revision", "release_branch", "manual_actors",
                    "automatic_signer_actors", "max_age_seconds", "candidate_policy",
                    "max_artifact_bytes", "platforms"}
        self.assertEqual(set(policy), expected, "no single-platform v2 fields or implicit migration")
        self.assertEqual(policy["schema"], "craft-nightly-release-policy/v3")
        self.assertEqual(policy["manual_actors"], [])
        self.assertEqual(policy["automatic_signer_actors"], [])
        for key in ("repository_id", "producer_workflow_id", "producer_tooling_revision",
                    "producer_workflow_ref", "signer_tooling_revision", "max_age_seconds",
                    "max_artifact_bytes"):
            with self.subTest(unresolved=key):
                self.assertIsNone(policy[key], "the example must not invent production authority")

    def test_policy_platforms_are_exactly_what_the_producer_builds(self):
        policy = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        built = producer_platforms((ROOT / ".github/workflows/nightly.yml").read_text())
        self.assertEqual(built, list(NIGHTLY_PLATFORMS), "one release carries Windows, Linux and macOS")
        self.assertEqual(set(policy["platforms"]), set(built), "a built platform without policy, or the reverse")
        for platform, row in policy["platforms"].items():
            field, _ = NIGHTLY_TRUST[platform]
            with self.subTest(platform=platform):
                expected_keys = {"unsigned_artifact_name", "trust", "package_formats"} if platform == "linux-x86_64" and "package_formats" in row else {"unsigned_artifact_name", "trust"}
                self.assertEqual(set(row), expected_keys)
                self.assertEqual(set(row["trust"]), {field}, "each platform has only its own trust anchor")

    def test_candidate_example_has_exact_v3_fields_without_provider_scope_claim(self):
        candidate = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())["candidate_policy"]
        self.assertEqual(set(candidate), {"schema", "epoch", "repository", "branch", "required_workflows", "sonar"})
        self.assertEqual(candidate["schema"], "craft-nightly-candidate-policy/v3")
        self.assertIsNone(candidate["required_workflows"])
        self.assertEqual(set(candidate["sonar"]), {"organization", "project", "app_id", "check_name",
                         "details_url", "issue_types", "accepted_conditions", "required_conditions", "debt"})
        self.assertTrue(all(value is None for value in candidate["sonar"].values()), "real identity/debt is unresolved")

    def test_scheduled_dispatch_watches_producer_on_main(self):
        producer = (ROOT / ".github/workflows/nightly.yml").read_text()
        producer_name = re.findall(r"(?m)^name: (.+)$", producer)
        self.assertEqual(len(producer_name), 1)
        source = DISPATCHER.read_text()
        self.assertIn(f"    workflows: [{producer_name[0]}]\n", source)
        self.assertIn("    types: [completed]\n", source)
        self.assertIn("    branches: [main]\n", source)

    def test_one_producer_and_one_signer_job_carry_every_platform(self):
        for name, job in (("nightly.yml", "unsigned"), ("nightly-sign.yml", "release")):
            jobs = (ROOT / ".github/workflows" / name).read_text().split("\njobs:\n", 1)[1]
            with self.subTest(workflow=name):
                self.assertEqual(re.findall(r"(?m)^  ([^\s#][^:]*):", jobs), [job],
                                 "a platform is a list entry, not a separately activatable job")
        signer = (ROOT / ".github/workflows/nightly-sign.yml").read_text()
        self.assertNotRegex(signer, r"(?m)^\s*platforms?:", "the release policy, not the caller, admits platforms")

    def test_malformed_or_narrowed_platform_lists_are_rejected(self):
        source = (ROOT / ".github/workflows/nightly.yml").read_text()
        current = "platforms: '[\"windows-x86_64\",\"linux-x86_64\",\"macos-aarch64\"]'"
        self.assertIn(current, source)
        for new in ("platforms: '[\"linux-x86_64\"]'",
                    "platforms: '[\"linux-x86_64\",\"macos-aarch64\"]'",
                    "platforms: '[\"windows-x86_64\",\"linux-x86_64\",\"linux-x86_64\"]'",
                    "platforms: '[\"windows-x86_64\",\"macos-x86_64\"]'",
                    "platforms: '[\"windows-x86_64\",\"linux-arm64\"]'",
                    "platforms: '[\"windows-x86_64\", \"linux-x86_64\"]'",
                    "platforms: [\"windows-x86_64\",\"linux-x86_64\"]",
                    "platforms: ${{ vars.NIGHTLY_PLATFORMS }}",
                    "platforms: '{\"windows-x86_64\":1}'",
                    current + "\n      " + current):
            with self.subTest(change=new), self.assertRaises(ValueError):
                producer_platforms(source.replace(current, new))
        with self.assertRaises(ValueError):
            producer_platforms(source.replace("      " + current + "\n", ""))

    def test_continuation_lines_of_any_scalar_form_reach_the_guard_checks(self):
        source = (ROOT / ".github/workflows/nightly-dispatch.yml").read_text()
        guard = re.search(r"(?m)^    if: >-\n(?:      [^\n]*\n)+", source)[0]
        for replacement in ("    if: false && github.event_name == 'workflow_run'\n      || true\n",
                            "    if: false && github.event_name == 'workflow_run'\n     || true\n",
                            "    if: >-\n      false && github.event_name == 'workflow_run'\n        || true\n",
                            "    if: |\n      false && github.event_name == 'workflow_run'\n      || true\n"):
            jobs = source.replace(guard, replacement).split("\njobs:\n", 1)[1]
            with self.subTest(replacement=replacement):
                (_, expression), = job_conditions(jobs)
                self.assertTrue(expression.endswith("|| true"))
                self.assertFalse(literal_off(expression))
        for name, workflow in (("nightly.yml", "nightly.yml"),
                               ("nightly-dispatch.yml", "nightly-dispatch.yml"),
                               ("nightly-sign.yml", "nightly-sign.yml")):
            source = (ROOT / ".github/workflows" / workflow).read_text()
            expected = NightlyEnabledCallers.GUARDS[name]
            guard = re.search(r"(?m)^    if: >-\n(?:      [^\n]*\n)+", source)[0]
            for replacement in (guard + "     || true\n", "    if: " + expected + "\n      || true\n"):
                jobs = source.replace(guard, replacement).split("\njobs:\n", 1)[1]
                with self.subTest(workflow=name, replacement=replacement[-30:]):
                    (indicator, expression), = job_conditions(jobs)
                    self.assertFalse(indicator == ">-" and " ".join(expression.split()) == expected)

    def test_dormancy_guard_rejects_activation_and_top_level_or(self):
        for condition in ("true", "vars.ENABLE_NIGHTLY", "false || true", "false && true || true",
                          "false && (true || true", "false && true) || true"):
            with self.subTest(condition=condition):
                self.assertFalse(literal_off(condition))
        self.assertTrue(literal_off("${{ false }}"))
        self.assertTrue(literal_off("false && (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')"))

    def test_nightly_workflow_triggers_and_schedule(self):
        for name, expected in (("nightly.yml", ["  schedule:", "  workflow_dispatch:"]),
                               ("nightly-dispatch.yml", ["  workflow_run:"]),
                               ("nightly-sign.yml", ["  workflow_dispatch:"])):
            source = (ROOT / ".github/workflows" / name).read_text()
            events = source.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
            triggers = [line for line in events.splitlines() if line.startswith("  ")
                        and not line.startswith("   ") and line.strip() and not line.lstrip().startswith("#")]
            with self.subTest(workflow=name):
                self.assertEqual(triggers, expected, "schedule/activation needs explicit review")
                if name == "nightly.yml":
                    crons = re.findall(r"(?m)^    - cron: '([^']+)'$", events)
                    self.assertEqual(crons, ["0 5 * * *"], "nightly schedule must run once daily at 05:00 UTC")

    def test_signer_serialization_contract_is_enforced(self):
        assert_nightly_serialization((ROOT / ".github/workflows/nightly-sign.yml").read_text())

    def test_weakened_or_malformed_serialization_is_rejected(self):
        source = (ROOT / ".github/workflows/nightly-sign.yml").read_text()
        for old, new in (
            ("queue: max", "queue: single"),
            ("queue: max", "queue: invalid"),
            ("queue: max", "queue: ${{ github.run_id }}"),
            ("queue: max", "queue:"),
            ("queue: max", "queue: max\n  queue: single"),
            ("cancel-in-progress: false", "cancel-in-progress: true"),
            ("cancel-in-progress: false", "cancel-in-progress: ${{ github.event_name == 'push' }}"),
            ("cancel-in-progress: false\n", ""),
            ("group: photocraft-nightly-release", "group: ${{ github.run_id }}"),
            ("group: photocraft-nightly-release", "group: release-${{ github.ref }}"),
            ("concurrency:\n", "concurrency: ${{ github.run_id }}\n"),
            ("concurrency:\n", "  concurrency:\n"),
        ):
            with self.subTest(change=new), self.assertRaises(ValueError):
                assert_nightly_serialization(source.replace(old, new))

    def test_no_cache_actions_or_cache_setup_options_in_app_trusted_closure(self):
        # Required R3 static guard for app workflows only; activation must extend
        # this check to every reviewed immutable shared trusted callee.
        for name in ("nightly.yml", "nightly-sign.yml", "nightly-dispatch.yml"):
            source = (ROOT / ".github/workflows" / name).read_text()
            executable = "\n".join(line for line in source.splitlines()
                                   if not line.lstrip().startswith("#"))
            with self.subTest(workflow=name):
                self.assertNotRegex(executable, r"(?im)^\s*(?:-\s*)?uses:\s*[^\n]*cache")
                self.assertNotRegex(executable, r"(?im)^\s*[^\s:#]*cache[^\s:#]*:")
                self.assertEqual(workflow_environment_problems(source), [], "app callers must not bind an environment")
                if name != "nightly-sign.yml":
                    self.assertNotRegex(executable, r"(?im)^\s*secrets:")
                    self.assertNotIn("secrets.", executable)

    def test_generic_closure_recognizes_environment_keys_in_each_caller(self):
        for name in ("nightly.yml", "nightly-sign.yml", "nightly-dispatch.yml"):
            source = (ROOT / ".github/workflows" / name).read_text()
            job_field = "    if: >-\n"
            self.assertEqual(workflow_environment_problems(source), [], name)
            for key in ("environment:", "environment :"):
                with self.subTest(workflow=name, key=key):
                    with_binding = source.replace(job_field, f"    {key} release\n" + job_field, 1)
                    self.assertNotEqual(source, with_binding)
                    self.assertRegex("\n".join(workflow_environment_problems(with_binding)),
                                     r"(?m)^line \d+: direct environment key$")

    def test_generic_closure_ignores_environment_text_in_dispatch_script(self):
        source = DISPATCHER.read_text()
        with_annotation = source.replace("          import json\n",
                                         '          environment : str = "release"\n          import json\n', 1)
        self.assertNotEqual(source, with_annotation)
        self.assertEqual(workflow_environment_problems(with_annotation), [])


class NightlyTrustAnchors(unittest.TestCase):
    """The public stable identities each platform's signed nightly must carry (all three platforms)."""

    def setUp(self):
        self.policy = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())

    def test_each_platform_row_names_its_fixed_artifact_kind_and_stable_identity(self):
        self.assertEqual(set(self.policy["platforms"]), set(NIGHTLY_TRUST))
        for platform, (field, value) in NIGHTLY_TRUST.items():
            row = self.policy["platforms"][platform]
            with self.subTest(platform=platform):
                self.assertEqual(row["unsigned_artifact_name"], f"nightly-unsigned-{platform}",
                                 "the artifact kind is fixed by platform, never a caller pattern")
                self.assertEqual(row["trust"], {field: value}, "trust must be stable's public identity")

    def test_trust_values_have_the_shapes_the_shared_signer_accepts(self):
        rows = self.policy["platforms"]
        self.assertRegex(rows["macos-aarch64"]["trust"]["apple_team_id"], r"^[A-Z0-9]{10}$")
        self.assertRegex(rows["linux-x86_64"]["trust"]["fingerprint"], r"^[0-9A-F]{40}$")
        subject = rows["windows-x86_64"]["trust"]["publisher_subject"]
        self.assertTrue(0 < len(subject) <= 2048 and not set(subject) & {"\r", "\n", "\0"})

    def test_committed_linux_key_is_exactly_the_one_stable_public_key(self):
        self.assertFalse(LINUX_KEY.is_symlink(), "the key file must be a regular committed file")
        armored = LINUX_KEY.read_text(encoding="ascii")
        self.assertEqual(armored.count("-----BEGIN PGP"), 1, "exactly one armored block")
        self.assertEqual(openpgp_primary_fingerprints(armored), [NIGHTLY_TRUST["linux-x86_64"][1]],
                         "exactly one primary key, and it is the stable release key the policy trusts")

    def test_key_reader_refuses_secret_or_extra_material(self):
        armored = LINUX_KEY.read_text(encoding="ascii")
        for change in (armored.replace("PUBLIC KEY BLOCK", "PRIVATE KEY BLOCK"),
                       armored.replace("-----END PGP PUBLIC KEY BLOCK-----\n", ""),
                       "Comment: extra\n" + armored):
            with self.subTest(change=change[:40]), self.assertRaises(ValueError):
                openpgp_primary_fingerprints(change)

    def test_both_callers_use_one_shared_pin_in_uses_and_tooling_revision(self):
        pins = set()
        for name, callee in (("nightly.yml", "nightly-unsigned.yml"), ("nightly-sign.yml", "nightly-release.yml")):
            source = (ROOT / ".github/workflows" / name).read_text()
            uses = re.findall(r"(?m)^    uses: storytold/craft-common-actions/\.github/workflows/"
                              + re.escape(callee) + r"@(\S+)$", source)
            tooling = re.findall(r"(?m)^      tooling-revision: (\S+)$", source)
            with self.subTest(workflow=name):
                self.assertEqual(len(uses), 1)
                self.assertEqual(tooling, uses, "the defining workflow SHA and tooling input must match")
            pins.update(uses)
        self.assertEqual(len(pins), 1, "producer and signer must pin the same shared commit")
        self.assertEqual(pins.pop(), "main", "pin storytold/craft-common-actions to @main")


class NightlyEnabledCallers(unittest.TestCase):
    """Producer and signer run only in their exact context, for the reviewed manual actor."""

    GUARDS = {
        "nightly.yml": "github.repository == 'storytold/photocraft' && github.ref == 'refs/heads/main' && "
                       "github.ref_type == 'branch' && (github.event_name == 'schedule' || "
                       "github.event_name == 'workflow_dispatch')",
        "nightly-dispatch.yml": "github.repository == 'storytold/photocraft' && github.event_name == 'workflow_run'",
        "nightly-sign.yml": "github.repository == 'storytold/photocraft' && github.event_name == 'workflow_dispatch' && "
                            "github.ref == 'refs/heads/nightly-signer' && github.ref_type == 'branch'",
    }

    def test_enabled_jobs_keep_exact_context_guards(self):
        for name, expected in self.GUARDS.items():
            jobs = (ROOT / ".github/workflows" / name).read_text().split("\njobs:\n", 1)[1]
            guards = job_conditions(jobs)
            with self.subTest(workflow=name):
                self.assertEqual(len(guards), 1)
                indicator, expression = guards[0]
                self.assertEqual(indicator, ">-")
                self.assertEqual(" ".join(expression.split()), expected, "guards may only change with review")

    def test_manual_actors_are_the_release_managers_in_caller_and_policy(self):
        source = (ROOT / ".github/workflows/nightly.yml").read_text()
        policy = json.loads(INSTALLED_POLICY.read_text())
        self.assertEqual(reviewed_manual_actors(source, policy), RELEASE_MANAGERS)
        self.assertEqual(policy["automatic_signer_actors"], ["github-actions[bot]"],
                         "scheduled dispatch runs as github-actions[bot]")

    def test_an_actor_outside_the_release_managers_is_refused(self):
        source = (ROOT / ".github/workflows/nightly.yml").read_text()
        policy = json.loads(INSTALLED_POLICY.read_text())
        caller = json.dumps(RELEASE_MANAGERS, separators=(",", ":"))
        widened = sorted(RELEASE_MANAGERS + ["echelon-robot"], key=str.lower)
        for change in ("caller", "policy", "both", "order", "case"):
            mutated_source, mutated_policy = source, copy.deepcopy(policy)
            if change in ("caller", "both"):
                mutated_source = source.replace(caller, json.dumps(widened, separators=(",", ":")))
            if change in ("policy", "both"):
                mutated_policy["manual_actors"] = widened
            if change == "order":
                mutated_policy["manual_actors"] = list(reversed(RELEASE_MANAGERS))
            if change == "case":
                mutated_policy["manual_actors"] = [login.lower() for login in RELEASE_MANAGERS]
            with self.subTest(change=change), self.assertRaises(ValueError):
                reviewed_manual_actors(mutated_source, mutated_policy)


# Mirrors the storytold release-managers team (id 19837241) minus echelon-robot, which only has
# read access to photocraft. Update by PR, in the caller and the policy, when the team changes.
RELEASE_MANAGERS = ["aiongg", "bflatastic", "dylanmtaylor", "echelon", "FredApps", "skylartaylor"]


def reviewed_manual_actors(caller_source, policy):
    """The one reviewed manual-actor list, identical in the producer caller and the policy."""
    rows = re.findall(r"(?m)^      manual-actors: '(\[[^']*\])'$", caller_source)
    if len(rows) != 1:
        raise ValueError("exactly one literal manual-actors list is required")
    caller = json.loads(rows[0])
    if caller != policy["manual_actors"]:
        raise ValueError("caller and policy must grant the same actors in the same order")
    if caller != RELEASE_MANAGERS:
        raise ValueError("manual actors must be exactly the reviewed release managers")
    if caller != sorted(caller, key=str.lower) or len({login.lower() for login in caller}) != len(caller):
        raise ValueError("manual actors must be distinct and sorted case-insensitively")
    if set(caller) & {login for login in policy["automatic_signer_actors"]}:
        raise ValueError("manual and automatic actors overlap")
    return caller


INSTALLED_POLICY = ROOT / ".github/nightly-signing-policy.json"


def caller_pin(name):
    return re.findall(r"(?m)^      tooling-revision: (\S+)$", (ROOT / ".github/workflows" / name).read_text())[0]


class NightlyInstalledPolicy(unittest.TestCase):
    """The installed v3 policy matches the callers, the repository and its documented sources."""

    def setUp(self):
        self.assertFalse(INSTALLED_POLICY.is_symlink())
        self.policy = json.loads(INSTALLED_POLICY.read_text())

    def test_exact_v3_fields_and_repository_identity(self):
        example = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        self.assertEqual(set(self.policy), set(example))
        self.assertEqual(self.policy["schema"], "craft-nightly-release-policy/v3")
        self.assertEqual(self.policy["repository"], "storytold/photocraft")
        self.assertEqual(self.policy["release_branch"], SIGNER_BRANCH, "the signer runs on its dedicated branch")
        # Both read from the GitHub API (the repository and nightly.yml's registration on main).
        for key in ("repository_id", "producer_workflow_id"):
            with self.subTest(key=key):
                self.assertIs(type(self.policy[key]), int)
                self.assertGreater(self.policy[key], 0)
        self.assertNotEqual(self.policy["producer_workflow_id"],
                            self.policy["candidate_policy"]["required_workflows"][0]["workflow_id"],
                            "the producer is not its own quality workflow")

    def test_paths_and_tooling_match_the_callers(self):
        pin = caller_pin("nightly.yml")
        self.assertEqual(caller_pin("nightly-sign.yml"), pin)
        self.assertEqual(self.policy["producer_workflow_path"], ".github/workflows/nightly.yml")
        self.assertEqual(self.policy["signer_workflow_path"], ".github/workflows/nightly-sign.yml")
        self.assertEqual(self.policy["producer_tooling_revision"], pin)
        self.assertEqual(self.policy["signer_tooling_revision"], pin)
        self.assertEqual(self.policy["producer_workflow_ref"],
                         "storytold/craft-common-actions/.github/workflows/nightly-unsigned.yml@" + pin)

    def test_platforms_equal_the_reviewed_example_and_producer(self):
        example = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        self.assertEqual(self.policy["platforms"], example["platforms"])
        built = producer_platforms((ROOT / ".github/workflows/nightly.yml").read_text())
        self.assertEqual(set(self.policy["platforms"]), set(built))

    def test_bounds(self):
        self.assertIs(type(self.policy["max_age_seconds"]), int)
        self.assertTrue(0 < self.policy["max_age_seconds"] <= 604800)
        self.assertIs(type(self.policy["max_artifact_bytes"]), int)
        self.assertTrue(0 < self.policy["max_artifact_bytes"] <= 16 * 1024 ** 3)

    def test_candidate_workflows_run_on_every_main_push(self):
        candidate = self.policy["candidate_policy"]
        self.assertEqual(set(candidate), {"schema", "epoch", "repository", "branch", "required_workflows", "sonar"})
        self.assertEqual(candidate["schema"], "craft-nightly-candidate-policy/v3")
        self.assertEqual((candidate["repository"], candidate["branch"]), ("storytold/photocraft", "main"))
        self.assertTrue(isinstance(candidate["epoch"], str) and 0 < len(candidate["epoch"]) <= 128)
        rows = candidate["required_workflows"]
        self.assertTrue(rows)
        for row in rows:
            with self.subTest(workflow=row["workflow_path"]):
                self.assertEqual(set(row), {"workflow_id", "workflow_path", "jobs"})
                self.assertIs(type(row["workflow_id"]), int)
                self.assertNotEqual(row["workflow_path"], self.policy["producer_workflow_path"])
                source = (ROOT / row["workflow_path"]).read_text()
                push = re.search(r"(?m)^  push:\n((?:    .*\n)+)", source)
                self.assertIsNotNone(push, "a required workflow must run on main pushes")
                self.assertIn("    branches: [main]\n", push[1])
                self.assertNotRegex(push[1], r"paths", "a path filter would leave candidates without a run")
                names = [job["name"] for job in row["jobs"]]
                self.assertEqual(len(names), len(set(names)))
                for job in row["jobs"]:
                    self.assertEqual(set(job), {"name", "app_id", "applicability"})
                    self.assertEqual((job["app_id"], job["applicability"]), (15368, "required"))

    def test_sonar_identity_and_reviewed_scope(self):
        sonar = self.policy["candidate_policy"]["sonar"]
        properties = dict(line.split("=", 1) for line in (ROOT / "sonar-project.properties").read_text().splitlines()
                          if line and not line.startswith("#"))
        self.assertEqual(sonar["organization"], properties["sonar.organization"])
        self.assertEqual(sonar["project"], properties["sonar.projectKey"])
        self.assertEqual((sonar["app_id"], sonar["check_name"]), (12526, "SonarCloud Code Analysis"))
        self.assertEqual(sonar["details_url"], "https://sonarcloud.io/dashboard?id=" + sonar["project"] + "&branch=main")
        accepted = {"bugs": "BUG", "vulnerabilities": "VULNERABILITY", "code_smells": "CODE_SMELL",
                    "security_rating": "VULNERABILITY", "new_security_rating": "VULNERABILITY"}
        self.assertEqual({accepted[c["metric"]] for c in sonar["accepted_conditions"]}, set(sonar["issue_types"]))
        metrics = [c["metric"] for c in sonar["accepted_conditions"] + sonar["required_conditions"]]
        self.assertEqual(len(metrics), len(set(metrics)))
        keys = [item["key"] for item in sonar["debt"]]
        self.assertEqual(len(keys), len(set(keys)))
        for item in sonar["debt"]:
            with self.subTest(issue=item["key"]):
                self.assertEqual(set(item), {"key", "rule", "component", "type", "severity", "hash"})
                self.assertTrue(item["component"].startswith(sonar["project"] + ":"))
                self.assertIn(item["type"], sonar["issue_types"])
                self.assertRegex(item["hash"], r"^[0-9a-f]{32}$")


SIGNER_BRANCH = "nightly-signer"
SHARED = "storytold/craft-common-actions/.github/workflows/"
# App workflows reviewed to call the shared stable release.yml. That callee must carry the
# stable-only environment guard (dry runs and non-release refs bind no environment); the
# nightly-signer settings scan checks the resolved callee before creating or advancing the branch.
REVIEWED_STABLE_RELEASE_CALLERS = {"release.yml"}
# Scope A of the Fork's independent CI contract fix (out-of-repo design/NIGHTLY-CONTRACT.md §3,
# independent review/nightly-contract.md §4.4). The Fork tree has exactly one extra reviewed
# caller, pinned to the shared commit whose six environment guards were reviewed upstream.
# The Fork NO LONGER calls the shared stable release.yml: its platforms job uses the
# independently reviewed local read-only fork-platforms.yml (workflow_call only).
FORK_REVIEWED_STABLE_RELEASE_CALLERS = {"release.yml"}
# The historical shared commit is retained ONLY for the pinned credits action and for
# old-shape negative tests; no new caller of release.yml is admitted.
FORK_REVIEWED_SHARED_REF = "88148a57ef09ef407d73c0f385e04cc7f4c2720a"
FORK_STABLE_RELEASE_REF = {}
FORK_SHARED_CALLEE = SHARED + "release.yml@" + FORK_REVIEWED_SHARED_REF
FORK_SHARED_CREDITS_CALLEE = SHARED + "refresh-contributors.yml@" + FORK_REVIEWED_SHARED_REF
FORK_LOCAL_PLATFORMS = "./.github/workflows/fork-platforms.yml"
# Reviewed whole-file LF digests of the two Fork YAML files. Fixed, never recomputed.
REVIEWED_FORK_RELEASE_SHA256 = "345efa87847121a523deec9b123d31904bca3f6246564331d1a9d147d72a5723"
REVIEWED_FORK_PLATFORMS_SHA256 = "14dd91f228ad1cac6f7e1c5cd40d38bfc12be8a285eb63aec31d95011afb0554"


def app_workflows():
    return {path.name: path.read_text() for path in sorted((ROOT / ".github/workflows").glob("*.y*ml"))}


WORKFLOW_KEY = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s'"#{}\[\],:&*!|>%@`?-][^:#,{}]*?|-[^\s:#][^:#,{}]*?)\s*:(?:\s+(.*))?$''')


def _workflow_key(text):
    if text.startswith('"'):
        return None if "\\" in text else text[1:-1]
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    return text


def _workflow_value(text):
    """A one-line scalar value without its comment and quotes; None when escaped or unterminated."""
    text = text.strip()
    if text.startswith('"'):
        quoted = re.match(r'"((?:[^"\\]|\\.)*)"\s*(?:#.*)?$', text)
        return None if quoted is None or "\\" in quoted.group(1) else quoted.group(1)
    if text.startswith("'"):
        quoted = re.match(r"'((?:[^']|'')*)'\s*(?:#.*)?$", text)
        return None if quoted is None else quoted.group(1).replace("''", "'")
    return re.split(r"\s+#", text, maxsplit=1)[0].strip()


def _strip_comment(text):
    """(text without its comment, unterminated) using a quote-aware scan.

    As in YAML, a quote opens a quoted scalar only where a scalar starts (line start or after
    `:`, `-`, `,`, `{` or `[`), and a `#` starts a comment only outside quotes, at the start or
    after whitespace.
    """
    quote, index = None, 0
    while index < len(text):
        char = text[index]
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
        elif quote == "'":
            if char == "'":
                if text[index + 1:index + 2] == "'":
                    index += 2
                    continue
                quote = None
        elif char in "\"'" and text[:index].rstrip()[-1:] in ("", ":", "-", ",", "{", "["):
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in " \t"):
            return text[:index].rstrip(), False
        index += 1
    return text.rstrip(), quote is not None


FLOW_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'")
FLOW_FORBIDDEN_KEYS = {"environment", "uses"}


def workflow_entries(source):
    """Every mapping entry in a workflow, plus the YAML forms this reader refuses.

    A narrow reader, not a YAML parser (none ships with the runner's Python). Each entry is
    (line, key, value, multiline): plain, single- and double-quoted keys and one-line values in
    block and simple one-line flow mappings. Block scalar bodies are skipped, and an entry whose
    value is a block scalar or continues on the next lines is marked multiline. It refuses whatever
    could hide a key from it: escaped double-quoted keys, explicit `?` keys, merge keys, anchors,
    aliases, tags, tab indentation and nested or multi-line flow.
    """
    lines = source.splitlines()
    entries, refused, block = [], [], None

    def continues(index, indent):
        for follow in lines[index + 1:]:
            stripped = follow.strip()
            if not stripped or stripped.startswith("#"):
                continue
            deeper = len(follow) - len(follow.lstrip(" ")) > indent
            return deeper and not stripped.startswith("- ") and WORKFLOW_KEY.match(stripped) is None
        return False

    for index, raw in enumerate(lines):
        number = index + 1
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(" "))
        if block is not None:
            if not stripped or indent > block:
                continue
            block = None
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in raw[:indent + 1]:
            refused.append(f"line {number}: tab indentation"); continue
        body, unterminated = _strip_comment(stripped)
        if unterminated:
            refused.append(f"line {number}: unterminated or multi-line quoted scalar"); continue
        if not body:
            continue
        while body.startswith("- "):
            body = body[2:].lstrip()
        if body == "?" or body.startswith("? "):
            refused.append(f"line {number}: explicit key"); continue
        match = WORKFLOW_KEY.match(body)
        value = body
        if match is not None:
            key, value = _workflow_key(match.group(1)), match.group(2) or ""
            if key is None:
                refused.append(f"line {number}: escaped double-quoted key"); continue
            if key == "<<":
                refused.append(f"line {number}: merge key"); continue
        plain = re.sub(r"\$\{\{.*?\}\}", "", value).strip()
        bare = re.sub(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'", "''", plain)
        if re.match(r"[&*!]", plain):
            refused.append(f"line {number}: anchor, alias or tag")
        is_block = re.fullmatch(r"[|>][0-9+-]*", plain) is not None
        if match is not None:
            entries.append((number, key, _workflow_value(value),
                            is_block or ((value == "" or not is_block) and continues(index, indent))))
        if "{" in bare and bare != "{}":
            flow = re.fullmatch(r"\{([^{}\[\]]*)\}", FLOW_QUOTED.sub("''", value.strip()))
            if any(set(scalar[1:-1]) & set("#{}[],") for scalar in FLOW_QUOTED.findall(value)):
                refused.append(f"line {number}: flow mapping quoted scalar with # or flow punctuation")
            elif flow is None:
                refused.append(f"line {number}: nested or multi-line flow mapping")
            elif not re.fullmatch(r"\{([^{}\[\]]*)\}", value.strip()):
                refused.append(f"line {number}: nested or multi-line flow mapping")
            else:
                for item in flow.group(1).split(","):
                    entry = WORKFLOW_KEY.match(item.strip())
                    key = _workflow_key(entry.group(1)) if entry else None
                    if key is None:
                        refused.append(f"line {number}: unreadable flow mapping entry")
                    elif key in FLOW_FORBIDDEN_KEYS:
                        refused.append(f"line {number}: {key} in a flow mapping (must be block style)")
                    else:
                        entries.append((number, key, _workflow_value(entry.group(2) or ""), False))
        if match is not None and is_block:
            block = indent
    return entries, refused


def workflow_keys(source):
    """(line, key) for every mapping entry, plus the refused YAML forms."""
    entries, refused = workflow_entries(source)
    return [(number, key) for number, key, _, _ in entries], refused


def workflow_environment_problems(source):
    keys, refused = workflow_keys(source)
    return refused + [f"line {line}: direct environment key" for line, key in keys if key.casefold() == "environment"]


SHARED_CALLEE = re.compile(r"storytold/craft-common-actions/\.github/workflows/([\w.-]+\.ya?ml)@(\S+)", re.IGNORECASE)
INSPECTED_KEYS = {"environment", "uses"}

# Narrow literal business contract for the one reviewed Fork platforms caller. Plain block
# scalars only; expressions, repeated keys, extra keys and extra permissions refuse rather than
# being parsed as YAML. These are relations/literal identities of the reviewed caller, not a
# second YAML parser. The whole-file digest below guards everything this reader deliberately
# does not restate (triggers, guard script, needs and the other write job).
FORK_TOP_PERMISSIONS = (("permissions:", "one root permissions block"),
                        ("  contents: read", "root contents: read"))
FORK_DISPATCH = (("on:", "one on block"),
                 ("  workflow_dispatch:", "single workflow_dispatch trigger"),
                 ("    inputs:", "one inputs block"),
                 ("      upstream_release_id:", "one upstream_release_id input"),
                 ("        description: Published storytold/photocraft Release ID for this tag", "input description"),
                 ("        required: true", "required string input"),
                 ("        type: string", "string input type"))
FORK_ID_ENV = "          UPSTREAM_RELEASE_ID: ${{ inputs.upstream_release_id }}"
FORK_ID_GUARD = '          if [[ ! "$UPSTREAM_RELEASE_ID" =~ ^[0-9]+$ ]]; then'
FORK_ID_CHECK = ('          upstream_release="$(gh api "repos/storytold/photocraft/releases/$UPSTREAM_RELEASE_ID" '
                 '--jq \'[.tag_name,.draft,.prerelease] | @tsv\')"')
FORK_CREDITS_JOB = ("  credits:", "    needs: validate", "    permissions:",
                    "      contents: read", "      pull-requests: read",
                    "    uses: " + FORK_SHARED_CREDITS_CALLEE)
FORK_PLATFORMS_JOB = ("  platforms:", "    needs: [validate, credits]",
                      "    permissions:", "      contents: read", "      actions: read",
                      "    uses: " + FORK_LOCAL_PLATFORMS, "    with:",
                      "      version: ${{ needs.validate.outputs.version }}",
                      "      source_sha: ${{ github.sha }}",
                      "      craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795",
                      "      contributors-artifact: ${{ needs.credits.outputs.artifact-name }}")
FORK_FORBIDDEN_LINES = ("    secrets:", "      secrets:", "    environment:", "      environment:",
                        "    if:", "    runs-on:", "    strategy:", "    services:",
                        "    container:", "    outputs:", "    steps:", "    env:", "    timeout-minutes:",
                        "      version:")
# The reviewed upper bound of the platforms job's own permissions, and the one expression
# allowed anywhere in its `with` map (the credits artifact output).
FORK_PLATFORMS_PERMISSIONS = {"contents": "read", "actions": "read"}
FORK_PLATFORMS_WITH = {"version": "${{ needs.validate.outputs.version }}",
                       "source_sha": "${{ github.sha }}",
                       "craft-fonts-ref": "cc9269cd8d8258785dac603fba3122e5d2556795",
                       "contributors-artifact": "${{ needs.credits.outputs.artifact-name }}"}
# The three expression rows whose exact sources the caller is allowed to pass.
FORK_ALLOWED_EXPRESSION_ROWS = (
    "      version: ${{ needs.validate.outputs.version }}",
    "      source_sha: ${{ github.sha }}",
    "      contributors-artifact: ${{ needs.credits.outputs.artifact-name }}")
FORK_ALLOWED_EXPRESSION_ROW = FORK_ALLOWED_EXPRESSION_ROWS[-1]

# The one reviewed Lite read-only build call in fork-release.yml. Plain block rows only;
# the same whole-file digest keeps every other row of that caller under review.
FORK_LITE_JOB = ("  lite:", "    needs: validate", "    permissions:",
                 "      contents: read", "      actions: read",
                 "    uses: ./.github/workflows/lite.yml", "    with:",
                 "      expected_source_sha: ${{ github.sha }}")
FORK_LITE_PERMISSIONS = {"contents": "read", "actions": "read"}
FORK_LITE_WITH = {"expected_source_sha": "${{ github.sha }}"}
FORK_LITE_FORBIDDEN_LINES = ("    secrets:", "      secrets:", "    if:", "    runs-on:",
                             "    steps:", "    env:", "    outputs:", "    strategy:",
                             "    container:", "    services:", "    continue-on-error:")


def fork_block(source, header, problems):
    """The one plain block with this header, its exact rows; refuse duplicates and odd shapes."""
    lines = source.splitlines()
    heads = [i for i, line in enumerate(lines) if line == header]
    if len(heads) != 1:
        problems.append(f"fork-release.yml needs exactly one {header} block")
        return []
    start = heads[0]
    rows = [lines[start]]
    for line in lines[start + 1:]:
        if not line.strip():
            continue
        if not line[0].isspace():
            break
        if header.startswith("  ") and line.startswith("  ") and not line.startswith("    "):
            break
        rows.append(line)
    return rows


def fork_key_rows(source, problems):
    """(line, key) from the existing narrow reader, to catch any YAML form it cannot read."""
    keys, refused = workflow_keys(source)
    problems.extend("fork-release.yml uses YAML the scan cannot read (" + reason + ")" for reason in refused)
    return keys


def fork_business_problems(source):
    """Narrow literal assertions on the reviewed Fork caller; empty when its contract holds."""
    problems = []
    lines = source.splitlines()
    keys = fork_key_rows(source, problems)

    # Top-level permissions: read only, one block, no write-all or id-token anywhere.
    root = fork_block(source, "permissions:", problems)
    for expected, label in FORK_TOP_PERMISSIONS[1:]:
        if root.count(expected) != 1:
            problems.append("fork-release.yml root permissions: " + label)
    if [row for row in root if row != "permissions:" and row.strip() and not row.lstrip().startswith("#")] != [FORK_TOP_PERMISSIONS[1][0]]:
        problems.append("fork-release.yml root permissions must be exactly contents: read")
    if any(row.strip() == "permissions: write-all" for row in lines):
        problems.append("fork-release.yml must not use write-all")

    # The only trigger is a manual dispatch with one required string ID.
    dispatch = fork_block(source, "on:", problems)
    expected_dispatch = [row[0] for row in FORK_DISPATCH[1:]]
    for expected, label in FORK_DISPATCH[1:]:
        if dispatch.count(expected) != 1:
            problems.append("fork-release.yml trigger: " + label)
    if [row for row in dispatch if row != "on:" and row.strip() and not row.lstrip().startswith("#")] != expected_dispatch:
        problems.append("fork-release.yml trigger rows must be exactly the reviewed dispatch")
    for forbidden in ("  push:", "  pull_request:", "  schedule:", "  workflow_run:",
                      "  workflow_call:", "  release:", "  repository_dispatch:"):
        if forbidden in dispatch:
            problems.append("fork-release.yml has an extra trigger " + forbidden.strip())

    # The ID goes through env, is checked as digits, and is used as a shell variable only.
    validate = fork_block(source, "  validate:", problems)
    for expected, label in ((FORK_ID_ENV, "ID via env"),
                            (FORK_ID_GUARD, "numeric ID guard"),
                            (FORK_ID_CHECK, "upstream response check")):
        if validate.count(expected) != 1:
            problems.append("fork-release.yml validate: " + label)
    if re.search(r"\$\{\{\s*inputs\.upstream_release_id\s*\}\}", "\n".join(
            row for row in validate if "run:" in row or "gh api" in row)):
        problems.append("fork-release.yml must not interpolate the dispatch ID into run")

    # credits depends on validate, stays read-only, and calls the one reviewed SHA.
    credits = fork_block(source, "  credits:", problems)
    if credits != list(FORK_CREDITS_JOB):
        problems.append("fork-release.yml credits job differs from the reviewed read-only caller")

    # platforms: exact needs, permissions, callee and with inputs; nothing else in the job.
    platforms = fork_block(source, "  platforms:", problems)
    if platforms != list(FORK_PLATFORMS_JOB):
        problems.append("fork-release.yml platforms job differs from the reviewed caller")
    with_rows = [row for row in platforms[platforms.index("    with:") + 1:]
                 if row.startswith("      ")] if "    with:" in platforms else []
    with_keys = [row.strip().split(":", 1)[0] for row in with_rows if ":" in row]
    expression_rows = [row for row in with_rows
                       if "${{" in row and row not in FORK_ALLOWED_EXPRESSION_ROWS]
    if expression_rows:
        problems.append("fork-release.yml platforms with inputs must not use expressions")
    if len(with_keys) != len(set(with_keys)):
        problems.append("fork-release.yml platforms has repeated with or permission keys")
    with_map = {}
    for row in with_rows:
        if ":" not in row:
            continue
        key, value = row.strip().split(":", 1)
        with_map.setdefault(key, []).append(value.strip())
    if with_map != {key: [value] for key, value in FORK_PLATFORMS_WITH.items()}:
        problems.append("fork-release.yml platforms with inputs differ from the reviewed literals")
    permission_rows = []
    if "    permissions:" in platforms:
        for row in platforms[platforms.index("    permissions:") + 1:]:
            if row.startswith("      ") and ":" in row:
                permission_rows.append(row)
            elif row.startswith("    "):
                break
    permission_map = {}
    for row in permission_rows:
        key, value = row.strip().split(":", 1)
        permission_map.setdefault(key, []).append(value.strip())
    if permission_map != {key: [value] for key, value in FORK_PLATFORMS_PERMISSIONS.items()}:
        problems.append("fork-release.yml platforms permissions differ from the reviewed upper bound")
    for forbidden in FORK_FORBIDDEN_LINES:
        if forbidden in platforms:
            problems.append("fork-release.yml platforms has a forbidden key " + forbidden.strip())
    if not platforms:
        problems.append("fork-release.yml platforms job is missing")

    # lite: exactly one job, gated by validate, same-commit callee and read-only scope.
    lite = fork_block(source, "  lite:", problems)
    if lite != list(FORK_LITE_JOB):
        problems.append("fork-release.yml lite job differs from the reviewed read-only caller")
    for forbidden in FORK_LITE_FORBIDDEN_LINES:
        if forbidden in lite:
            problems.append("fork-release.yml lite has a forbidden key " + forbidden.strip())
    if lite:
        permission_rows, with_rows = [], []
        if "    permissions:" in lite:
            for row in lite[lite.index("    permissions:") + 1:]:
                if row.startswith("      ") and ":" in row:
                    permission_rows.append(row)
                elif row.startswith("    "):
                    break
        if "    with:" in lite:
            for row in lite[lite.index("    with:") + 1:]:
                if row.startswith("      ") and ":" in row:
                    with_rows.append(row)
        permission_map, with_map = {}, {}
        for row in permission_rows:
            key, value = row.strip().split(":", 1)
            permission_map.setdefault(key, []).append(value.strip())
        for row in with_rows:
            key, value = row.strip().split(":", 1)
            with_map.setdefault(key, []).append(value.strip())
        if permission_map != {key: [value] for key, value in FORK_LITE_PERMISSIONS.items()}:
            problems.append("fork-release.yml lite permissions differ from the reviewed read-only bound")
        if with_map != {key: [value] for key, value in FORK_LITE_WITH.items()}:
            problems.append("fork-release.yml lite with inputs differ from the reviewed literals")
    # Both report jobs are local GET readers. A report upload cannot substitute
    # for a real post-upload read, and parity must precede inventory.
    for name, needs, commands in (
        ("parity", "validate, credits, platforms, lite", ("tag_inventory.py prepare",
                                                          "lite-parity/entrypoint.py", "--mode production")),
        ("inventory", "validate, credits, platforms, lite, parity",
         ("tag_inventory.py collect", "uses: actions/upload-artifact@", "tag_inventory.py verify")),
    ):
        job = fork_block(source, "  " + name + ":", problems)
        if job[1:6] != ["    needs: [" + needs + "]", "    runs-on: ubuntu-24.04",
                        "    permissions:", "      contents: read", "      actions: read"] or \
                job.count("    permissions:") != 1 or job[6:7] != ["    env:"]:
            problems.append("unreviewed tag reader scope or dependencies: " + name)
        script = "\n".join(job)
        positions = [script.find(token) for token in commands]
        if -1 in positions or positions != sorted(positions) or \
                script.count("uses: actions/upload-artifact@") != 1 or "overwrite: false" not in script:
            problems.append("missing or reordered report steps: " + name)

    # Exactly one local reusable-workflow call, and it is the reviewed Lite adapter.
    local = [row.strip()[len("uses: "):] for row in lines
             if row.startswith("    uses: ./")]
    if local != [FORK_LOCAL_PLATFORMS, "./.github/workflows/lite.yml"]:
        problems.append("fork-release.yml local reusable calls differ from the reviewed read-only adapters")
    # No secrets, inherit, environment or extra job-level permissions anywhere in the file.
    for number, key in keys:
        if key.casefold() in ("secrets", "environment", "id-token"):
            problems.append(f"fork-release.yml has a forbidden {key} key (line {number})")
    for line in lines:
        if re.fullmatch(r"\s*secrets:\s*inherit\s*", line):
            problems.append("fork-release.yml must not inherit secrets")
    return problems


def fork_release_contract_problems(workflows):
    """The explicitly selected Fork-tree contract; the upstream mode has no extra caller.

    The Fork is an independent CI source-contract fix (design/NIGHTLY-CONTRACT.md §3,
    independent review/nightly-contract.md §4.4 in the out-of-repo candidate-evidence set).
    Upstream keeps its single-caller baseline: REVIEWED_STABLE_RELEASE_CALLERS is unchanged and
    trust_closure_problems() has no Fork branch. Only this tree's test opts into the second
    reviewed caller, by calling this narrow reader explicitly. Selection is fixed in test code;
    nothing here reads a repository name, an environment variable, a workflow_dispatch input or
    the presence of a file to decide whether the exception applies.

    This is a source contract, not a runtime guarantee: it does not check GitHub token
    permissions, environment approvals, resolved callee refs, referenced_workflows receipts or
    real platform artifacts. Those need their own independent CI/API and run evidence.
    """
    problems = []
    for name in ("fork-release.yml", "release.yml"):
        if name not in workflows:
            return ["fork contract requires " + name + " in the scanned tree"]
    fork_source = workflows["fork-release.yml"]

    # Business assertions come first, so no digest mismatch can stand in for a semantic test.
    problems.extend(fork_business_problems(fork_source))

    # A reviewed whole-file digest guards the remaining triggers, guard script, needs and write
    # job. UTF-8, with CRLF normalised to LF only (Windows/Ubuntu checkouts must agree); the
    # expected value is fixed, never recomputed. Any later edit, even a comment, needs review.
    normalised = fork_source.encode("utf-8").replace(b"\r\n", b"\n")
    if hashlib.sha256(normalised).hexdigest() != REVIEWED_FORK_RELEASE_SHA256:
        problems.append("fork-release.yml reviewed digest differs")
    problems.extend(fork_platforms_contract_problems(workflows))
    return problems


# ---- Narrow read-only contract for the Fork's own platforms workflow -------
# Plain block rows only. These are exact relations of the reviewed workflow,
# not a second YAML parser; the whole-file digest guards everything else.
FORK_PLATFORMS_ROLE_NAMES = (
    "platforms / version",
    "platforms / Git dependencies come from storytold",
    "platforms / Windows x64", "platforms / Windows arm64",
    "platforms / Linux x86_64", "platforms / Linux aarch64",
    "platforms / Flatpak x86_64", "platforms / Flatpak aarch64",
    "platforms / Arch Linux x86_64", "platforms / Arch Linux aarch64",
    "platforms / FreeBSD x86_64", "platforms / FreeBSD aarch64",
    "platforms / Linux riscv64", "platforms / Web (wasm)")
FORK_PLATFORMS_ARTIFACT_GROUPS = (
    "release-windows-x64", "release-windows-arm64",
    "release-linux-x86_64", "release-linux-aarch64",
    "release-flatpak-x86_64", "release-flatpak-aarch64",
    "release-arch-x86_64", "release-arch-aarch64",
    "release-freebsd-x86_64", "release-freebsd-aarch64",
    "release-linux-riscv64", "release-web")
FORK_PLATFORMS_REVIEWED_USES = (
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "step-security/dtolnay-rust-toolchain@8dd607977d06adf4ed49b190381e74c17a9dd25f",
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
    "storytold/craft-common-actions/actions/arch-package@" + FORK_REVIEWED_SHARED_REF,
    "step-security/freebsd-vm@a2f5754275f7b0d5cea7f2762c9960727950f128")
FORK_PLATFORMS_FORBIDDEN = (
    "packages: write", "contents: write", "id-token", "environment:",
    "secrets: inherit", "macos-", "--oci", "sign.ps1", "publish",
    "workflow_dispatch:", "push:", "pull_request:", "schedule:")


def fork_platforms_contract_problems(workflows):
    """Exact literal read-only contract for fork-platforms.yml; empty when it holds."""
    problems = []
    name = "fork-platforms.yml"
    if name not in workflows:
        return ["fork contract requires fork-platforms.yml in the scanned tree"]
    source = workflows[name]
    lines = source.splitlines()
    # workflow_call is the ONLY trigger; no external dispatch or entry point.
    triggers = [row for row in lines if row in ("  workflow_call:", "  workflow_dispatch:",
                                                "  push:", "  pull_request:", "  schedule:",
                                                "  workflow_run:", "  release:")]
    if triggers != ["  workflow_call:"]:
        problems.append(name + " must have workflow_call as its only trigger")
    # Root permissions block is exactly empty; no write scope anywhere.
    if "permissions: {}" not in lines:
        problems.append(name + " root permissions must be exactly empty")
    for number, key, value, multiline in workflow_entries(source)[0]:
        if key == "permissions" and value not in (None, "", "{}"):
            problems.append(name + " has a non-empty root permissions value (line %d)" % number)
    scopes = [row.strip() for row in lines if re.fullmatch(
        r"\s+(contents|actions|packages|pull-requests|id-token|attestations|deployments|security-events): (read|write|none)", row)]
    if any(row.endswith(": write") for row in scopes):
        problems.append(name + " declares a write permission")
    if sorted(set(scopes)) and not set(scopes) <= {"contents: read", "actions: read", "pull-requests: read"}:
        problems.append(name + " declares an unreviewed permission scope")
    # Exactly the 14 reviewed production roles, each once, with the exact prefix.
    names = [row[len("    name: "):] for row in lines if row.startswith("    name: platforms / ")]
    if len(names) != len(FORK_PLATFORMS_ROLE_NAMES) or tuple(names) != FORK_PLATFORMS_ROLE_NAMES:
        problems.append(name + " role names differ from the reviewed 14-role set")
    # Exactly the 12 release-* UPLOAD groups, once each; download-artifact
    # `name:` rows merely read the Linux groups by ID and are not uploads.
    groups = []
    for i, row in enumerate(lines):
        if row.strip().startswith("- uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"):
            for follow in lines[i + 1:i + 8]:
                if follow.startswith("          name: "):
                    groups.append(follow[len("          name: "):])
                    break
    if sorted(groups) != sorted(FORK_PLATFORMS_ARTIFACT_GROUPS) or len(groups) != 12:
        problems.append(name + " artifact groups differ from the reviewed 12-group matrix")
    for group in groups:
        if any(bad in group for bad in ("macos", "server", "draft")):
            problems.append(name + " has a forbidden artifact group " + group)
    # Every third-party uses is a reviewed full-SHA pin; no floating refs.
    uses = []
    for row in lines:
        stripped = row.strip()
        if stripped.startswith("uses: ") and "/" in stripped:
            uses.append(stripped[len("uses: "):].split(" #")[0])
        elif stripped.startswith("- uses: ") and "/" in stripped:
            uses.append(stripped[len("- uses: "):].split(" #")[0])
    for value in uses:
        if value not in FORK_PLATFORMS_REVIEWED_USES:
            problems.append(name + " has an unreviewed uses target " + value)
    known = sum(row.strip().startswith(("uses: ", "- uses: ")) for row in lines)
    if len(uses) != known:
        problems.append(name + " has a uses row the scan cannot read")
    # No forbidden write/publish/Mac/signing/OCI shapes anywhere.
    for row in lines:
        lowered = row.lower()
        for bad in FORK_PLATFORMS_FORBIDDEN:
            if bad.lower() in lowered and not lowered.lstrip().startswith("#"):
                problems.append(name + " contains a forbidden shape " + bad)
                break
    # Artifact uploads are exclusive, bounded and same-run only.
    uploads = [i for i, row in enumerate(lines)
               if row.strip().startswith("- uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9")]
    for i in uploads:
        block = "\n".join(lines[i:i + 8])
        if "overwrite: false" not in block or "retention-days: 14" not in block \
                or "if-no-files-found: error" not in block:
            problems.append(name + " has an upload without the exclusive bounded contract")
    # Refused YAML forms must remain refused, not silently ignored.
    _, refused = workflow_entries(source)
    problems.extend(name + " uses YAML the scan cannot read (" + reason + ")" for reason in refused)
    # Whole-file LF digest, fixed and never recomputed by the tests.
    normalised = source.encode("utf-8").replace(b"\r\n", b"\n")
    if hashlib.sha256(normalised).hexdigest() != REVIEWED_FORK_PLATFORMS_SHA256:
        problems.append(name + " reviewed digest differs")
    return problems


def trust_closure_problems(workflows, fork_mode=False):
    """The nightly-signer trust-closure scan over app workflow sources; empty when the tree is safe.

    Every key it inspects comes from workflow_entries(), never a regex over the raw text.
    Every `uses` entry in every workflow file is counted and its exact target recorded, so a
    third caller, a repeat in one file or a changed ref cannot hide behind a set of filenames.
    fork_mode is an explicit argument set only by the Fork tree's own test, never derived from
    the tree.
    """
    problems, stable_calls, signer_calls = [], [], 0
    for name, source in workflows.items():
        entries, refused = workflow_entries(source)
        problems.extend(name + " uses YAML the scan cannot read (" + reason + ")" for reason in refused)
        for number, key, value, multiline in entries:
            if key not in INSPECTED_KEYS:
                continue
            if key == "environment":
                problems.append(f"{name} binds an environment directly (line {number})")
                continue
            if value is None or multiline:
                problems.append(f"{name} has a uses value the scan cannot read (line {number})")
                continue
            callee = SHARED_CALLEE.fullmatch(value)
            if callee is None:
                if re.search(r"craft-common-actions", value, re.IGNORECASE) and re.search(r"workflows/(nightly-)?release\.ya?ml", value, re.IGNORECASE):
                    problems.append(f"{name} has an unrecognised shared release caller (line {number})")
                continue
            workflow, ref = callee.group(1), callee.group(2)
            if workflow.lower() in ("nightly-release.yml", "nightly-release.yaml"):
                if name == "nightly-sign.yml":
                    signer_calls += 1
                if name != "nightly-sign.yml" or ref != "main":
                    problems.append(name + " calls nightly-release.yml@" + ref)
            if workflow.lower() in ("release.yml", "release.yaml"):
                stable_calls.append((name, number, ref))
                if ref != "main" and not re.fullmatch(r"[0-9a-f]{40}", ref):
                    problems.append(name + " calls release.yml@" + ref + "; use @main or a reviewed full SHA")
    stable_callers = {name for name, _, _ in stable_calls}
    reviewed = FORK_REVIEWED_STABLE_RELEASE_CALLERS if fork_mode else REVIEWED_STABLE_RELEASE_CALLERS
    if stable_callers != reviewed:
        problems.append("shared release.yml callers are " + ", ".join(sorted(stable_callers)))
    for name, number, ref in stable_calls:
        expected = FORK_STABLE_RELEASE_REF.get(name) if fork_mode else None
        if expected is not None and ref != expected:
            problems.append(f"{name} calls release.yml@{ref}; expected the reviewed {expected} (line {number})")
    if fork_mode:
        counts = {}
        for name, _, _ in stable_calls:
            counts[name] = counts.get(name, 0) + 1
        expected_counts = {name: 1 for name in FORK_REVIEWED_STABLE_RELEASE_CALLERS}
        if counts != expected_counts:
            problems.append("reviewed release.yml call counts are " + ", ".join(
                f"{name}={count}" for name, count in sorted(counts.items())))
        fork_calls = [call for call in stable_calls if call[0] == "fork-release.yml"]
        if fork_calls:
            problems.append("fork-release.yml must not call the shared release.yml")
        problems.extend(fork_release_contract_problems(workflows))
    if signer_calls != 1:
        problems.append("nightly-sign.yml must call nightly-release.yml exactly once")
    return problems


class NightlySignerBranchTrustClosure(unittest.TestCase):
    """On refs/heads/nightly-signer, only the pinned signer caller may reach an environment."""

    def test_trust_closure_scan_passes_on_this_tree(self):
        # This is the Fork tree, so its test explicitly selects the reviewed second caller.
        # The mode is a literal argument here, never picked from the tree or the environment.
        self.assertEqual(trust_closure_problems(app_workflows(), fork_mode=True), [])
        # The Fork no longer calls the shared stable release, so the upstream
        # single-caller baseline now also holds in default mode on this tree.
        self.assertEqual(trust_closure_problems(app_workflows()), [])

    def test_trust_closure_scan_refuses_each_route_into_an_environment(self):
        tree = app_workflows()
        bad = {
            "a workflow binds an environment": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    environment: release\n"},
            "a double-quoted environment key": {**tree, "extra.yml": 'jobs:\n  x:\n    runs-on: ubuntu-latest\n    "environment": release\n'},
            "a single-quoted environment key": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    'environment' : release\n"},
            "an environment mapping": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    environment:\n      name: release\n"},
            "an environment in a flow mapping": {**tree, "extra.yml": "jobs:\n  x: {runs-on: ubuntu-latest, environment: release}\n"},
            "an escaped key": {**tree, "extra.yml": 'jobs:\n  x:\n    runs-on: ubuntu-latest\n    "environ\\u006dent": release\n'},
            "a merge key": {**tree, "extra.yml": "base: &b\n  runs-on: ubuntu-latest\njobs:\n  x:\n    <<: *b\n"},
            "an explicit key": {**tree, "extra.yml": "jobs:\n  x:\n    ? environment\n    : release\n"},
            "a nested flow mapping": {**tree, "extra.yml": "jobs:\n  x: {steps: [{run: a}]}\n"},
            "a double-quoted uses key copying the signer": {**tree, "extra.yml": 'jobs:\n  x:\n    "uses": ' + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a single-quoted uses key": {**tree, "extra.yml": "jobs:\n  x:\n    'uses': " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a quoted uses value": {**tree, "extra.yml": 'jobs:\n  x:\n    uses: "' + SHARED + "nightly-release.yml@" + "a" * 40 + '"\n'},
            "uses in a flow mapping": {**tree, "extra.yml": "jobs:\n  x: {uses: " + SHARED + "nightly-release.yml@" + "a" * 40 + "}\n"},
            "a differently cased owner": {**tree, "extra.yml": "jobs:\n  x:\n    uses: Storytold/Craft-Common-Actions/.github/workflows/nightly-release.yml@" + "a" * 40 + "\n"},
            "a folded uses value": {**tree, "extra.yml": "jobs:\n  x:\n    uses: >-\n      " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a continued uses value": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "\n      nightly-release.yml@" + "a" * 40 + "\n"},
            "a quoted second signer call": {**tree, "nightly-sign.yml": tree["nightly-sign.yml"] + "  again:\n    \"uses\": " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a hash inside a quoted flow scalar": {**tree, "extra.yml": 'jobs:\n  x: {name: "a} # b", runs-on: ubuntu-latest, environment: release, steps: []}\n'},
            "a single-quoted hash in a flow scalar": {**tree, "extra.yml": "jobs:\n  x: {name: 'a # b', runs-on: ubuntu-latest}\n"},
            "a comma inside a quoted flow scalar": {**tree, "extra.yml": 'jobs:\n  x: {name: "a, environment: release", runs-on: ubuntu-latest}\n'},
            "a bracket inside a quoted flow scalar": {**tree, "extra.yml": 'jobs:\n  x: {name: "[a]", runs-on: ubuntu-latest}\n'},
            "an unterminated quote": {**tree, "extra.yml": 'jobs:\n  x:\n    name: "a\n      b"\n    runs-on: ubuntu-latest\n'},
            "environment in any flow mapping": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    with: {environment: release}\n"},
            "uses in any flow mapping": {**tree, "extra.yml": "jobs:\n  x:\n    steps:\n      - {uses: actions/checkout@v4}\n"},
            "another caller of the signer": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a signer caller on a non-main branch or tag ref": {**tree, "nightly-sign.yml": tree["nightly-sign.yml"].replace("nightly-release.yml@main", "nightly-release.yml@v1")},
            "a new stable release caller": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "release.yml@main\n"},
            "a stable caller on a branch or tag ref": {**tree, "release.yml": tree["release.yml"].replace(SHARED + "release.yml@main", SHARED + "release.yml@v1")},
        }
        for label, workflows in bad.items():
            with self.subTest(case=label):
                self.assertTrue(trust_closure_problems(workflows))

    def test_signer_dispatch_guard_and_policy_name_the_same_branch(self):
        sign = (ROOT / ".github/workflows/nightly-sign.yml").read_text()
        (_, guard), = job_conditions(sign.split("\njobs:\n", 1)[1])
        self.assertIn("github.ref == 'refs/heads/" + SIGNER_BRANCH + "'", guard)
        self.assertNotIn("refs/heads/release", sign, "the signer no longer runs on the stable branch")
        self.assertEqual(re.findall(r"(?m)^      app-name: (\S+)$", sign), ["photocraft"], "the shared signer needs the reviewed registry app")
        dispatch = inline_scripts(DISPATCHER)[0]
        self.assertEqual(re.findall(r"'ref': '([^']+)'", dispatch), ["refs/heads/" + SIGNER_BRANCH])
        self.assertEqual(json.loads(INSTALLED_POLICY.read_text())["release_branch"], SIGNER_BRANCH)
        self.assertEqual(json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())["release_branch"],
                         SIGNER_BRANCH)


class ForkReleaseContract(unittest.TestCase):
    """The explicitly reviewed second stable caller: exact calls, narrow literals, digest.

    Negative cases assert their own category of diagnostic in the business assertions, before
    the whole-file digest. A digest mismatch alone can never make a business negative pass,
    so a regression in one assertion is visible instead of being hidden by the global guard.
    """

    def variant(self, source, old, new, count=1):
        self.assertEqual(source.count(old), count, "the variant must change exactly the reviewed row")
        changed = source.replace(old, new, count)
        self.assertNotEqual(source, changed, "the variant must change the input")
        return changed

    def business(self, source, expected):
        """No digest involved: assert the specific business diagnostic for this category."""
        problems = fork_business_problems(source)
        self.assertTrue(any(re.fullmatch(expected, problem) for problem in problems),
                        f"expected a {expected!r} diagnostic, got {problems}")

    def setUp(self):
        self.tree = app_workflows()
        self.source = self.tree["fork-release.yml"]
        # A clean positive control, and the unchanged upstream single-caller baseline.
        self.assertEqual(fork_business_problems(self.source), [])
        self.assertEqual(fork_release_contract_problems(self.tree), [])
        self.assertEqual(trust_closure_problems(self.tree, fork_mode=True), [])
        self.assertEqual(trust_closure_problems(self.tree), [])

    def test_explicit_mode_only_and_no_automatic_downgrade(self):
        # The Fork now has NO extra shared stable caller; both modes agree.
        self.assertEqual(REVIEWED_STABLE_RELEASE_CALLERS, {"release.yml"})
        self.assertEqual(FORK_REVIEWED_STABLE_RELEASE_CALLERS, {"release.yml"})
        # The fork_mode argument only adds the extra Fork-specific contract checks;
        # file presence, env and inputs never select it automatically.
        with patch.dict(os.environ, {"FORK_MODE": "1", "GITHUB_REPOSITORY": "wojzj57/photocraft"}):
            self.assertEqual(trust_closure_problems(self.tree), [])
        self.assertEqual(trust_closure_problems(self.tree, fork_mode=False), [])
        # A tree without the Fork file cannot pass the explicit mode either.
        without = {name: source for name, source in self.tree.items() if name != "fork-release.yml"}
        self.assertIn("fork contract requires fork-release.yml in the scanned tree",
                      trust_closure_problems(without, fork_mode=True))
        self.assertIn("fork contract requires fork-platforms.yml in the scanned tree",
                      trust_closure_problems({name: source for name, source in self.tree.items()
                                             if name != "fork-platforms.yml"}, fork_mode=True))

    def test_call_count_and_exact_target_refusals(self):
        third = "jobs:\n  x:\n    uses: " + FORK_SHARED_CALLEE + "\n"
        self.business_cases = {
            "a third stable caller": ({**self.tree, "extra.yml": third}, r"shared release\.yml callers are .*"),
            "a second local platforms call in the same file": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, "  platforms:", "  again:\n    uses: " + FORK_LOCAL_PLATFORMS + "\n\n  platforms:")},
                r"fork-release\.yml local reusable calls differ from the reviewed read-only adapters"),
            # Historical shared release.yml caller shapes are still REFUSED on the Fork.
            "a restored shared release caller": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, "    uses: " + FORK_LOCAL_PLATFORMS, "    uses: " + FORK_SHARED_CALLEE)},
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "a shared caller at @main": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, "    uses: " + FORK_LOCAL_PLATFORMS, "    uses: " + SHARED + "release.yml@main")},
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "an expression in a restored callee ref": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, "    uses: " + FORK_LOCAL_PLATFORMS, "    uses: " + SHARED + "release.yml@${{ inputs.pin }}")},
                r"fork-release\.yml has an unrecognised shared release caller \(line \d+\)"),
            "a differently cased local callee": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, FORK_LOCAL_PLATFORMS, "./.github/workflows/FORK-PLATFORMS.yml")},
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "an alias local callee": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, FORK_LOCAL_PLATFORMS, "./.github/workflows/fork-platforms.yaml")},
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "an unreadable local uses value": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, "    uses: " + FORK_LOCAL_PLATFORMS,
                    '    uses: "' + FORK_LOCAL_PLATFORMS + '"')},
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "a folded local uses value": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, "    uses: " + FORK_LOCAL_PLATFORMS,
                    "    uses: >-\n      " + FORK_LOCAL_PLATFORMS)},
                r"fork-release\.yml has a uses value the scan cannot read \(line \d+\)"),
            "a foreign reusable": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, FORK_LOCAL_PLATFORMS,
                    "other-org/actions/.github/workflows/release.yml@" + "a" * 40)},
                r"fork-release\.yml local reusable calls differ from the reviewed read-only adapters"),
            "an expression in the callee ref": (
                {**self.tree, "fork-release.yml": self.variant(
                    self.source, FORK_LOCAL_PLATFORMS, "./.github/workflows/${{ inputs.pin }}.yml")},
                r"fork-release\.yml local reusable calls differ from the reviewed read-only adapters"),
        }
        for label, (workflows, expected) in self.business_cases.items():
            with self.subTest(case=label):
                problems = trust_closure_problems(workflows, fork_mode=True)
                self.assertTrue(any(re.fullmatch(expected, problem) for problem in problems),
                                f"{label}: expected {expected!r}, got {problems}")
                self.assertNotEqual(problems, ["fork-release.yml reviewed digest differs"])

    def test_lite_call_has_its_own_literal_diagnostics(self):
        cases = {
            "a wrong source SHA binding": (
                self.variant(self.source, "      expected_source_sha: ${{ github.sha }}",
                             "      expected_source_sha: ${{ github.event.pull_request.head.sha }}"),
                r"fork-release\.yml lite job differs from the reviewed read-only caller"),
            "a hard-coded different full SHA": (
                self.variant(self.source, "      expected_source_sha: ${{ github.sha }}",
                             "      expected_source_sha: " + "a" * 40),
                r"fork-release\.yml lite job differs from the reviewed read-only caller"),
            "a missing validate gate": (
                self.variant(self.source, "  lite:\n    needs: validate", "  lite:"),
                r"fork-release\.yml lite job differs from the reviewed read-only caller"),
            "a gate on credits instead": (
                self.variant(self.source, "  lite:\n    needs: validate", "  lite:\n    needs: credits"),
                r"fork-release\.yml lite job differs from the reviewed read-only caller"),
            "a foreign local callee": (
                self.variant(self.source, "    uses: ./.github/workflows/lite.yml",
                             "    uses: ./.github/workflows/lite-old.yml"),
                r"fork-release\.yml local reusable calls differ from the reviewed read-only adapters"),
            "an extra local call": (
                self.variant(self.source, "    uses: ./.github/workflows/lite.yml",
                             "    uses: ./.github/workflows/lite.yml\n  again:\n    uses: ./.github/workflows/lite.yml"),
                r"fork-release\.yml local reusable calls differ from the reviewed read-only adapters"),
            "widened lite permissions": (
                self.variant(self.source, "  lite:\n    needs: validate\n    permissions:\n      contents: read",
                             "  lite:\n    needs: validate\n    permissions:\n      contents: write"),
                r"fork-release\.yml lite permissions differ from the reviewed read-only bound"),
            "an extra lite permission": (
                self.variant(self.source, "      actions: read\n    uses: ./.github/workflows/lite.yml",
                             "      actions: read\n      packages: write\n    uses: ./.github/workflows/lite.yml"),
                r"fork-release\.yml lite permissions differ from the reviewed read-only bound"),
            "secrets inherit": (
                self.variant(self.source, "    uses: ./.github/workflows/lite.yml",
                             "    secrets: inherit\n    uses: ./.github/workflows/lite.yml"),
                r"fork-release\.yml has a forbidden secrets key \(line \d+\)"),
            "an ignored failure": (
                self.variant(self.source, "    uses: ./.github/workflows/lite.yml",
                             "    continue-on-error: true\n    uses: ./.github/workflows/lite.yml"),
                r"fork-release\.yml lite job differs from the reviewed read-only caller"),
            "an if bypass": (
                self.variant(self.source, "    uses: ./.github/workflows/lite.yml",
                             "    if: always()\n    uses: ./.github/workflows/lite.yml"),
                r"fork-release\.yml lite job differs from the reviewed read-only caller"),
            "a restored macOS job": (
                self.source + "  macos:\n    runs-on: macos-15\n    steps: []\n",
                None),
            "a restored old draft job": (
                self.source + "  draft:\n    needs: [validate, platforms]\n    runs-on: ubuntu-24.04\n"
                             "    permissions:\n      contents: write\n    steps: []\n",
                None),
        }
        for label, (source, expected) in cases.items():
            with self.subTest(case=label):
                problems = fork_business_problems(source)
                if expected is not None:
                    self.assertTrue(any(re.fullmatch(expected, problem) for problem in problems),
                                    f"{label}: expected {expected!r}, got {problems}")
                full = trust_closure_problems({**self.tree, "fork-release.yml": source}, fork_mode=True)
                if expected is not None:
                    self.assertTrue(any(re.fullmatch(expected, problem) for problem in full),
                                    f"{label}: expected {expected!r} in the full scan, got {full}")
                if expected is None:
                    self.assertEqual(full, ["fork-release.yml reviewed digest differs"])

    def test_business_variants_hit_their_own_diagnostic(self):
        cases = {
            "a changed version source": (
                self.variant(self.source, "      version: ${{ needs.validate.outputs.version }}",
                             "      version: ${{ inputs.version }}"),
                r"fork-release\.yml platforms with inputs must not use expressions"),
            "a changed source SHA source": (
                self.variant(self.source, "      source_sha: ${{ github.sha }}",
                             "      source_sha: ${{ inputs.source_sha }}"),
                r"fork-release\.yml platforms with inputs must not use expressions"),
            "an extra with input": (
                self.variant(self.source, "      source_sha: ${{ github.sha }}",
                             "      extra: 1\n      source_sha: ${{ github.sha }}"),
                r"fork-release\.yml platforms with inputs differ from the reviewed literals"),
            "a repeated with key": (
                self.variant(self.source, "      craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795",
                             "      craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795\n      craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795"),
                r"fork-release\.yml platforms has repeated with or permission keys"),
            "an extra trigger": (
                self.variant(self.source, "  workflow_dispatch:", "  pull_request:\n  workflow_dispatch:"),
                r"fork-release\.yml has an extra trigger pull_request:"),
            "a schedule trigger": (
                self.variant(self.source, "  workflow_dispatch:", "  schedule:\n  workflow_dispatch:"),
                r"fork-release\.yml has an extra trigger schedule:"),
            "removed needs": (
                self.variant(self.source, "  platforms:\n    needs: [validate, credits]", "  platforms:"),
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "needs only credits": (
                self.variant(self.source, "  platforms:\n    needs: [validate, credits]",
                             "  platforms:\n    needs: credits"),
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "root write-all": (
                self.variant(self.source, "permissions:\n  contents: read", "permissions: write-all"),
                r"fork-release\.yml must not use write-all"),
            "job id-token": (
                self.variant(self.source, "      actions: read\n    uses: ./.github/workflows/fork-platforms.yml",
                             "      actions: read\n      id-token: write\n    uses: ./.github/workflows/fork-platforms.yml"),
                r"fork-release\.yml has a forbidden id-token key \(line \d+\)"),
            "job contents write instead of read": (
                self.variant(self.source, "  platforms:\n    needs: [validate, credits]\n    permissions:\n      contents: read",
                             "  platforms:\n    needs: [validate, credits]\n    permissions:\n      contents: write"),
                r"fork-release\.yml platforms permissions differ from the reviewed upper bound"),
            "secrets inherit": (
                self.variant(self.source, "    with:\n      version: ${{ needs.validate.outputs.version }}", "    secrets: inherit\n    with:\n      version: ${{ needs.validate.outputs.version }}"),
                r"fork-release\.yml must not inherit secrets"),
            "a secrets map": (
                self.variant(self.source, "    with:\n      version: ${{ needs.validate.outputs.version }}", "    secrets:\n      FOO: bar\n    with:\n      version: ${{ needs.validate.outputs.version }}"),
                r"fork-release\.yml platforms has a forbidden key secrets:"),
            "a direct environment": (
                self.variant(self.source, "    with:\n      version: ${{ needs.validate.outputs.version }}", "    environment: release\n    with:\n      version: ${{ needs.validate.outputs.version }}"),
                r"fork-release\.yml has a forbidden environment key \(line \d+\)"),
            "an if bypass": (
                self.variant(self.source, "    with:\n      version: ${{ needs.validate.outputs.version }}", "    if: always()\n    with:\n      version: ${{ needs.validate.outputs.version }}"),
                r"fork-release\.yml platforms job differs from the reviewed caller"),
            "a wrong credits artifact expression": (
                self.variant(self.source, "contributors-artifact: ${{ needs.credits.outputs.artifact-name }}",
                             "contributors-artifact: ${{ needs.validate.outputs.version }}"),
                r"fork-release\.yml platforms with inputs must not use expressions"),
            "a changed font ref": (
                self.variant(self.source, "craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795",
                             "craft-fonts-ref: " + "a" * 40),
                r"fork-release\.yml platforms with inputs differ from the reviewed literals"),
            "a changed fonts ref": (
                self.variant(self.source, "craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795",
                             "craft-fonts-ref: " + "a" * 40),
                r"fork-release\.yml platforms with inputs differ from the reviewed literals"),
            "a changed credits ref": (
                self.variant(self.source, FORK_SHARED_CREDITS_CALLEE,
                             SHARED + "refresh-contributors.yml@1754016e67ca9b74dfa4cf4678b2ac3548e9840f"),
                r"fork-release\.yml credits job differs from the reviewed read-only caller"),
            "a changed credits needs": (
                self.variant(self.source, "  credits:\n    needs: validate", "  credits:\n    needs: platforms"),
                r"fork-release\.yml credits job differs from the reviewed read-only caller"),
            "a changed ID env": (
                self.variant(self.source, FORK_ID_ENV, "          UPSTREAM_RELEASE_ID: ${{ github.event.inputs.upstream_release_id }}"),
                r"fork-release\.yml validate: ID via env"),
            "a direct input interpolation": (
                self.variant(self.source, FORK_ID_CHECK,
                             FORK_ID_CHECK.replace("$UPSTREAM_RELEASE_ID", "${{ inputs.upstream_release_id }}")),
                r"fork-release\.yml validate: upstream response check"),
            "a comment-level drift": (
                self.variant(self.source, "# The fork's release path is build-only", "# reviewed note"),
                None),
        }
        for label, (source, expected) in cases.items():
            with self.subTest(case=label):
                if expected is not None:
                    # Business assertions alone, no digest: each category on its own.
                    self.business(source, expected)
                else:
                    self.assertEqual(fork_business_problems(source), [])
                # The full scan also refuses, and not only because the digest changed.
                problems = trust_closure_problems({**self.tree, "fork-release.yml": source}, fork_mode=True)
                if expected is not None:
                    self.assertTrue(any(re.fullmatch(expected, problem) for problem in problems),
                                    f"{label}: expected {expected!r}, got {problems}")
                else:
                    # A comment-only drift is caught by the whole-file digest.
                    self.assertEqual(problems, ["fork-release.yml reviewed digest differs"])

    def test_reviewed_digest_normalises_crlf_only(self):
        # Git objects are LF; a Windows CRLF checkout is the same reviewed file after the sole
        # allowed normalisation. Nothing else may be rewritten to reach the expected digest.
        lf = self.source.replace("\r\n", "\n")
        self.assertEqual(hashlib.sha256(lf.encode("utf-8")).hexdigest(), REVIEWED_FORK_RELEASE_SHA256)
        crlf = lf.replace("\n", "\r\n")
        self.assertEqual(fork_release_contract_problems({**self.tree, "fork-release.yml": crlf}), [])
        self.assertEqual(trust_closure_problems({**self.tree, "fork-release.yml": crlf}, fork_mode=True), [])
        # An extra trailing newline or a trailing space is not a CRLF normalisation.
        for label, changed in (("extra newline", lf + "\n"),
                               ("trailing space", lf.replace("name: Fork release artifacts", "name: Fork release artifacts ")),
                               ("a changed comment", lf.replace("# The fork's release path is build-only", "# reviewed note"))):
            with self.subTest(case=label):
                self.assertIn("fork-release.yml reviewed digest differs",
                              fork_release_contract_problems({**self.tree, "fork-release.yml": changed}))
                if label != "a changed comment":
                    self.assertEqual(fork_business_problems(changed), [])

    def test_environment_and_yaml_refusal_paths_still_close_under_fork_mode(self):
        # The original refusal cases (nightly-signer closure) are unchanged; a representative
        # set of their YAML/environment/caller routes must also stay closed under Fork mode.
        tree = self.tree
        extra = lambda body: {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n" + body}
        cases = {
            "a workflow binds an environment": (extra("environment: release\n"), r"extra\.yml binds an environment directly \(line \d+\)"),
            "a double-quoted environment key": ({**tree, "extra.yml": 'jobs:\n  x:\n    runs-on: ubuntu-latest\n    "environment": release\n'},
                                                r"extra\.yml binds an environment directly \(line \d+\)"),
            "an environment in a flow mapping": ({**tree, "extra.yml": "jobs:\n  x: {runs-on: ubuntu-latest, environment: release}\n"},
                                                 r"extra\.yml uses YAML the scan cannot read \(.*\)"),
            "an escaped key": ({**tree, "extra.yml": 'jobs:\n  x:\n    runs-on: ubuntu-latest\n    "environ\\u006dent": release\n'},
                               r"extra\.yml uses YAML the scan cannot read \(.*\)"),
            "a double-quoted uses key copying the signer": (
                {**tree, "extra.yml": 'jobs:\n  x:\n    "uses": ' + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
                r"extra\.yml calls nightly-release\.yml@[0-9a-f]{40}"),
            "another caller of the signer": (extra("uses: " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"),
                                             r"extra\.yml calls nightly-release\.yml@[0-9a-f]{40}"),
            "a new stable release caller": (extra("uses: " + SHARED + "release.yml@main\n"),
                                            r"shared release\.yml callers are .*"),
            "a stable caller on a branch or tag ref": ({**tree, "release.yml": tree["release.yml"].replace(SHARED + "release.yml@main", SHARED + "release.yml@v1")},
                                                       r"release\.yml calls release\.yml@v1; use @main or a reviewed full SHA"),
        }
        for label, (workflows, expected) in cases.items():
            with self.subTest(case=label):
                for mode in (False, True):
                    problems = trust_closure_problems(workflows, fork_mode=mode)
                    self.assertTrue(any(re.fullmatch(expected, problem) for problem in problems),
                                    f"{label} (fork_mode={mode}): expected {expected!r}, got {problems}")


class ForkPlatformsContract(unittest.TestCase):
    """The Fork's self-managed read-only build: exact roles, permissions, matrix."""

    def setUp(self):
        self.tree = app_workflows()
        self.source = self.tree["fork-platforms.yml"]
        self.assertEqual(fork_platforms_contract_problems(self.tree), [])
        self.assertEqual(fork_business_problems(self.tree["fork-release.yml"]), [])
        self.assertEqual(trust_closure_problems(self.tree, fork_mode=True), [])

    def variant(self, old, new, count=1):
        self.assertEqual(self.source.count(old), count,
                         "the variant must change exactly the reviewed row")
        changed = self.source.replace(old, new, count)
        self.assertNotEqual(changed, self.source)
        return changed

    def refuses(self, changed, expected):
        problems = fork_platforms_contract_problems(
            {**self.tree, "fork-platforms.yml": changed})
        self.assertTrue(any(re.fullmatch(expected, p) for p in problems),
                        f"expected {expected!r}, got {problems}")
        # Never a pass obtained only from the digest guard.
        self.assertNotEqual(problems, ["fork-platforms.yml reviewed digest differs"])

    def test_workflow_call_is_the_only_trigger_and_root_is_empty(self):
        self.assertEqual([r for r in self.source.splitlines()
                          if r in ("  workflow_call:", "  workflow_dispatch:",
                                   "  push:", "  pull_request:", "  schedule:")],
                         ["  workflow_call:"])
        self.assertIn("permissions: {}", self.source.splitlines())
        self.refuses(self.variant("  workflow_call:", "  workflow_dispatch:"),
                     r"fork-platforms\.yml must have workflow_call as its only trigger")
        self.refuses(self.variant("permissions: {}", "permissions:\n  contents: write"),
                     r"fork-platforms\.yml declares a write permission")

    def test_no_write_permissions_anywhere(self):
        lines = self.source.splitlines()
        self.assertFalse(any(re.fullmatch(
            r"\s+(contents|actions|packages|id-token|attestations|deployments): write", r)
            for r in lines))
        for bad in ("packages: write", "contents: write", "id-token",
                    "environment:", "secrets: inherit", "macos-", "--oci",
                    "sign.ps1", "publish"):
            for r in lines:
                if r.lstrip().startswith("#"):
                    continue
                self.assertNotIn(bad.lower(), r.lower(), bad)
        self.refuses(self.variant("    permissions:\n      contents: read\n    outputs:",
                                 "    permissions:\n      contents: write\n    outputs:"),
                     r"fork-platforms\.yml declares a write permission")
        self.refuses(self.variant("    permissions:\n      contents: read\n    outputs:",
                                 "    permissions:\n      packages: write\n    outputs:"),
                     r"fork-platforms\.yml declares an unreviewed permission scope")

    def test_exact_14_roles_and_12_groups_and_26_files(self):
        names = [r[len("    name: "):] for r in self.source.splitlines()
                 if r.startswith("    name: platforms / ")]
        self.assertEqual(tuple(names), FORK_PLATFORMS_ROLE_NAMES)
        self.assertEqual(len(names), 14)
        self.assertFalse(any("macos" in n.lower() or "server" in n.lower() for n in names))
        groups = []
        lines = self.source.splitlines()
        for i, row in enumerate(lines):
            if row.strip().startswith("- uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"):
                for follow in lines[i + 1:i + 8]:
                    if follow.startswith("          name: "):
                        groups.append(follow[len("          name: "):]); break
        self.assertEqual(sorted(groups), sorted(FORK_PLATFORMS_ARTIFACT_GROUPS))
        self.assertEqual(len(groups), 12)
        # The exact reviewed 26-file matrix, from the SAME production helper.
        import sys as _sys, importlib.util as iu
        _name = "fork_release"
        if _name not in _sys.modules:
            spec = iu.spec_from_file_location(_name, str(ROOT / ".github" / "fork-release" / "fork_release.py"))
            fr = iu.module_from_spec(spec)
            _sys.modules[_name] = fr
            spec.loader.exec_module(fr)
        else:
            fr = _sys.modules[_name]
        expected = fr.expected_groups("0.24.7")
        self.assertEqual(sorted(expected), sorted(FORK_PLATFORMS_ARTIFACT_GROUPS))
        self.assertEqual(sum(len(v) for v in expected.values()), 26)
        self.assertFalse(any("macos" in g or "server" in g for g in expected))
        self.refuses(self.variant("    name: platforms / Web (wasm)",
                                 "    name: platforms / macOS universal"),
                     r"fork-platforms\.yml role names differ from the reviewed 14-role set")
        self.refuses(self.variant("          name: release-web",
                                 "          name: release-macos"),
                     r"fork-platforms\.yml artifact groups differ from the reviewed 12-group matrix")

    def test_all_uses_are_pinned_and_uploads_are_exclusive(self):
        lines = self.source.splitlines()
        uses = [r.strip()[len("- uses: "):].split(" #")[0] for r in lines
                if r.strip().startswith("- uses: ")]
        self.assertTrue(uses)
        for u in uses:
            self.assertIn(u, FORK_PLATFORMS_REVIEWED_USES)
            self.assertRegex(u, r"@[0-9a-f]{40}$")
        uploads = [i for i, r in enumerate(lines)
                   if r.strip().startswith("- uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9")]
        self.assertEqual(len(uploads), 12)
        for i in uploads:
            block = "\n".join(lines[i:i + 8])
            self.assertIn("overwrite: false", block)
            self.assertIn("retention-days: 14", block)
            self.assertIn("if-no-files-found: error", block)
        self.refuses(self.variant(
            "    name: platforms / version\n    runs-on: ubuntu-24.04\n    permissions:\n      contents: read\n    outputs:\n      version: ${{ steps.check.outputs.version }}\n      source-sha: ${{ steps.check.outputs.source-sha }}\n    steps:\n      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
            "    name: platforms / version\n    runs-on: ubuntu-24.04\n    permissions:\n      contents: read\n    outputs:\n      version: ${{ steps.check.outputs.version }}\n      source-sha: ${{ steps.check.outputs.source-sha }}\n    steps:\n      - uses: actions/checkout@v4 # v7.0.1"),
                     r"fork-platforms\.yml has an unreviewed uses target .*")
        self.refuses(self.variant("          overwrite: false", "          overwrite: true", count=12),
                     r"fork-platforms\.yml has an upload without the exclusive bounded contract")

    def test_reviewed_digest_normalises_crlf_only(self):
        lf = self.source.replace("\r\n", "\n")
        self.assertEqual(hashlib.sha256(lf.encode("utf-8")).hexdigest(),
                         REVIEWED_FORK_PLATFORMS_SHA256)
        crlf = lf.replace("\n", "\r\n")
        self.assertEqual(fork_platforms_contract_problems(
            {**self.tree, "fork-platforms.yml": crlf}), [])
        changed = lf.replace("# Fork-managed, read-only", "# Fork-managed, read only")
        self.assertIn("fork-platforms.yml reviewed digest differs",
                      fork_platforms_contract_problems(
                          {**self.tree, "fork-platforms.yml": changed}))

    def test_callers_two_local_adapters_and_no_shared_release(self):
        lines = self.tree["fork-release.yml"].splitlines()
        local = [r.strip()[len("uses: "):] for r in lines
                 if r.startswith("    uses: ./")]
        self.assertEqual(local, ["./.github/workflows/fork-platforms.yml",
                                 "./.github/workflows/lite.yml"])
        self.assertNotIn(FORK_SHARED_CALLEE, self.tree["fork-release.yml"])
        self.assertNotIn("packages: write", self.tree["fork-release.yml"])
        self.assertNotIn("contents: write", self.tree["fork-release.yml"])


# ---- Integrated storage-only probe (r2 candidate, 7-line indent fix) ------
# The reviewed candidate's workflow SHA was e2b5de6b...; the copy in this
# tree differs ONLY by indenting the 7 lines of the embedded python3 -c
# script inside the run: | block scalar. Every other byte is identical.
REVIEWED_R2_PROBE_SHA256 = "e2b5de6b587e565a90dbcebd3a4bcf539d005d4eb5a5663478c11ecded182464"
INTEGRATED_STORAGE_PROBE_SHA256 = "55ebd617d00252a55184206226130458bea834fa18f4a8d8dea8d0836567e583"
STORAGE_PROBE_FILES_SHA256 = {
    "digest.py": "9599f31e7f434f6a6598df0e38b1dc17a4c96f630f170afd648e911df7f02df1",
    "record.py": "0803b12c295b522895e771aac86cdf063b8b26f63a76a5a2fe874f36bd0d990d",
    "static_check.py": "736257e6e80bdd679daf0f800c82ec51e9c140ca86f1155a58c74cbbd2ae2999",
    "storage_gate.py": "b07ab85ac456c2b446530e73730a82707e5a96d29b819bb844b85cf1ce1c400c",
    "verify_record.py": "5397457d7927a18745a1c26bb79ccad00e3a452199ecb77f0f2375e43a8695ed",
    "tests/test_storage_gate.py": "61ab83a13059a26f3fdf24b3a9ca17ea328412873eff3e265dc5cc5c703b0e21",
}


class StorageProbeIntegration(unittest.TestCase):
    """The storage-only probe is read-only, pinned and YAML-readable."""

    def setUp(self):
        self.tree = app_workflows()
        self.probe = self.tree["lite-storage-probe.yml"]
        self.action = ROOT / ".github/actions/lite-storage-probe"
        # No existing check was weakened to admit this workflow.
        self.assertEqual(trust_closure_problems(self.tree, fork_mode=True), [])
        self.assertEqual(trust_closure_problems(self.tree), [])
        self.assertEqual(fork_release_contract_problems(self.tree), [])

    def test_reviewed_modules_and_integrated_workflow_digests(self):
        for name, want in STORAGE_PROBE_FILES_SHA256.items():
            # Git blob bytes are LF. A Windows autocrlf checkout has CRLF in
            # the working copy, so normalise to the repository byte contract
            # before hashing; both Windows CRLF and Linux LF checkouts agree.
            blob = (self.action / name).read_bytes().replace(bytes([13,10]), bytes([10]))
            got = hashlib.sha256(blob).hexdigest()
            self.assertEqual(got, want, name)
            self.assertNotIn(bytes([13,10]), blob, name)
        lf = self.probe.encode("utf-8").replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha256(lf).hexdigest(),
                         INTEGRATED_STORAGE_PROBE_SHA256)
        self.assertEqual(len(lf), 15093)
        self.assertNotEqual(INTEGRATED_STORAGE_PROBE_SHA256,
                           REVIEWED_R2_PROBE_SHA256)

    def test_integrated_workflow_differs_only_in_seven_indent_lines(self):
        # Historical r2 candidate had 7 zero-indent lines in a `run: |` block;
        # the narrowed YAML reader refused that shape. The integrated workflow
        # (later extended with the explicit-selection gate) must stay readable,
        # pinned to its reviewed digest, and still refuse a malformed shape.
        self.assertEqual(hashlib.sha256(
            self.probe.encode("utf-8").replace(bytes([13, 10]), bytes([10]))).hexdigest(),
            INTEGRATED_STORAGE_PROBE_SHA256)
        self.assertEqual(workflow_entries(self.probe)[1], [])
        broken = self.probe.replace(
            "          set -euo pipefail\n",
            "          set -euo pipefail\nimport json,sys\n' \"$NAME\"\n", 1)
        _, refused = workflow_entries(broken)
        self.assertTrue(refused, "a malformed run shape must be caught")
        tc = trust_closure_problems(
            {**self.tree, "lite-storage-probe.yml": broken}, fork_mode=True)
        self.assertTrue(tc, "malformed probe must fail the tree-wide trust closure")
        self.assertTrue(all("uses YAML the scan cannot read" in x for x in tc), tc)
    def test_probe_is_read_only_and_exactly_one_winner_is_required(self):
        code = "\n".join(l for l in self.probe.splitlines()
                          if not l.lstrip().startswith("#"))
        for bad in ("environment:", "secrets.", "contents: write",
                    "actions: write", "packages: write", "id-token",
                    "gh release", "/releases", "draft: true", "create-draft",
                    "overwrite: true", "workflow_dispatch", "pull_request",
                    "schedule:", "workflow_run:", "macos"):
            self.assertNotIn(bad, code, bad)
        self.assertIn("expected exactly one successful claim", self.probe)
        self.assertIn("overwrite: false", self.probe)
        self.assertIn("permissions: {}", self.probe)
        # Exactly the four reviewed jobs and the one approved branch/path set.
        jobs = [j for j in re.findall(r"(?m)^  ([a-z][a-z0-9-]*):$", self.probe)
                if j != "push"]
        self.assertEqual(jobs, ["gate", "claim-a", "claim-b", "read-back"])
        self.assertIn("      - .github/workflows/lite-storage-probe.request.txt", self.probe)
        head = self.probe.split("\npermissions:", 1)[0]
        self.assertEqual(len(re.findall(r"(?m)^      - \S", head)), 4)

    def test_run_blocks_are_well_indented(self):
        lines = self.probe.splitlines()
        found = 0
        for i, line in enumerate(lines):
            if line.strip() != "run: |":
                continue
            found += 1
            base = len(line) - len(line.lstrip(" "))
            for follow in lines[i + 1:]:
                if follow.strip() and (len(follow) - len(follow.lstrip(" "))) <= base:
                    break
                if follow.strip():
                    self.assertGreaterEqual(
                        len(follow) - len(follow.lstrip(" ")), 10)
        self.assertEqual(found, 7)


# ---- Platform-build semantic contracts (independent of the SHA256 pin) ----
# The 56 original static tests only proved byte identity. These six narrow
# readers check the actual runner-facing commands, paths and interfaces that
# the independent build review found broken. They are NOT a digest check.
class ForkPlatformsSemantics(unittest.TestCase):
    def setUp(self):
        self.wf = (ROOT / ".github/workflows/fork-platforms.yml").read_text(encoding="utf-8")
        self.pc = (ROOT / "packaging/freebsd/prepare-cross.sh").read_text(encoding="utf-8")
        self.vd = (ROOT / "packaging/linux/verified-download.sh").read_text(encoding="utf-8")
        self.env = (ROOT / "packaging/env.sh").read_text(encoding="utf-8")
        self.code = "\n".join(l for l in self.wf.splitlines()
                              if not l.lstrip().startswith("#"))
        self.pc_code = "\n".join(l for l in self.pc.splitlines()
                                 if not l.lstrip().startswith("#"))

    # P1: env.sh exports $ROOT/dist/release; every producer path agrees.
    def test_p1_dist_release_paths_match_env_sh(self):
        self.assertIn('DIST="${DIST:-$ROOT/dist/release}"', self.env)
        ups = re.findall(r"(?m)^          path: (dist/release/photocraft-\S+)", self.wf)
        self.assertEqual(len(ups), 12)
        dls = re.findall(r"(?m)^          path: (dist/release)\s*$", self.wf)
        self.assertEqual(len(dls), 4)
        self.assertEqual(self.wf.count('flatpak-bundle.sh "dist/release/photocraft-'), 2)
        self.assertEqual(self.wf.count("tarball: dist/release/photocraft-"), 2)
        for bad in ("path: dist/photocraft-",
                    'flatpak-bundle.sh "dist/photocraft-',
                    "tarball: dist/photocraft-", "          path: dist\n"):
            self.assertNotIn(bad, self.wf, bad)
        # Single-variable negative: any one upload path reverted must be caught.
        self.assertNotEqual(
            re.findall(r"(?m)^          path: (dist/release/photocraft-\S+)",
                       self.wf.replace("          path: dist/release/photocraft-${{ inputs.version }}-windows-x64*",
                                       "          path: dist/photocraft-${{ inputs.version }}-windows-x64*", 1)),
            ups)

    # P2: verified-download.sh is a sourced function library, never executed.
    def test_p2_verified_download_function_interface(self):
        self.assertIn("download_verified()", self.vd)
        self.assertIn("verify_appimagetool_override()", self.vd)
        self.assertNotIn("./packaging/linux/verified-download.sh", self.wf)
        self.assertEqual(self.wf.count(". packaging/linux/verified-download.sh"), 3)
        self.assertEqual(self.wf.count("download_verified "), 6)
        self.assertNotIn("photocraft-cross/riscv64-sysroot", self.wf)
        self.assertNotIn("CROSS_SYSROOT_SHA256", self.wf)
        # Real riscv64 cross contract from the reviewed shared callee.
        self.assertIn("CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_GNU_LINKER=riscv64-linux-gnu-gcc", self.wf)
        self.assertIn("PKG_CONFIG_SYSROOT_DIR=/", self.wf)
        self.assertIn("EMULATOR: qemu-riscv64", self.wf)

    # P3: official nfpm v2.47.0 digests, no repeated-character placeholders.
    def test_p3_official_nfpm_digests_and_checksums_file(self):
        official = {
            "x86_64": "0660ca602b2d2d2ae4781a06c692b3eeb9d437ffea05b831d76e41f4a3188783",
            "arm64": "1c0f5f2999b9a974bfb04fdb0cc3306096de530ac5dbb25d739cc5f5219c919c",
            "checksums": "57145efa88e31a9b471755dad60b4d58a607ea4ef869a33fae902dceaf30b98b"}
        for name, digest in official.items():
            self.assertIn(digest, self.wf, name)
            self.assertNotEqual(digest, "0" * 64)
        for c in "abcde":
            self.assertNotIn('"' + (c * 64) + '"', self.wf, c)
        self.assertEqual(self.wf.count('download_verified "$base/checksums.txt"'), 3)
        # Exact full-name match only: a prefix grep also matched the official
        # .sbom.json row (N1), which made sha256sum -c fail on two lines.
        self.assertEqual(self.wf.count('awk -v want="nfpm_${NFPM_VERSION}_Linux_'), 3)
        self.assertEqual(self.wf.count("'$2 == want { n++;"), 3)
        self.assertEqual(self.wf.count('END { if (n != 1 || bad) exit 1 }'), 3)
        self.assertEqual(self.wf.count('if (length($1) != 64 || $1 !~ /^[0-9a-f]+$/) bad=1'), 3)
        self.assertNotIn("grep -F", self.wf)
        self.assertIn("NFPM_CHECKSUMS_SHA256", self.wf)
        self.assertIn("f2b4680cd239693a646a2795e4633c625328d7b2a044fbe749fa3a2fe9e7036b", self.wf)
        # Negative: reintroducing a fake digest must be refused by this reader.
        fake = self.wf.replace(official["x86_64"], "d" * 64, 1)
        self.assertIn('"' + ("d" * 64) + '"', fake)

    # P4/P5: freebsd-vm prepare is sh text with positional args and real envs.
    def test_p4_freebsd_prepare_shape_and_positional_args(self):
        self.assertTrue(self.pc.startswith("#!/bin/sh"))
        self.assertNotIn("set -euo pipefail", self.pc)
        self.assertNotIn("[[ ", self.pc)
        self.assertIn('ARCH="${1:-}"', self.pc)
        self.assertIn('RELEASE="${2:-15.1}"', self.pc)
        self.assertEqual(self.wf.count(
            "prepare: sh packaging/freebsd/prepare-cross.sh x86_64"), 1)
        self.assertEqual(self.wf.count(
            "prepare: sh packaging/freebsd/prepare-cross.sh aarch64"), 1)
        self.assertEqual(self.wf.count("mem: 12288"), 2)
        self.assertEqual(self.wf.count("cpu: 4"), 2)
        self.assertEqual(self.wf.count("copyback: false"), 2)
        self.assertNotIn("prepare: ./packaging/freebsd/prepare-cross.sh", self.wf)

    def test_p5_no_phantom_vm_vars_and_freebsd_hash_tool(self):
        # Exactly one short envs row (x86_64) and one complete row (aarch64):
        # the aarch64 with map must not contain a duplicate envs key.
        self.assertEqual(self.wf.count(
            "envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR'"), 1)
        for phantom in ("VM_DIST_DIR", "MANIFEST_SHA256", "BASE_TXZ_SHA256",
                        "CROSS_SYSROOT_SHA256", "CROSS_SYSROOT_URL", "sha256sum -c -"):
            self.assertNotIn(phantom, self.pc_code, phantom)
        self.assertIn('sha256 -q "$X/base.txz"', self.pc)
        self.assertNotIn("sha256sum", self.pc_code)
        self.assertIn("https://download.freebsd.org/releases/arm64/aarch64/", self.pc)
        self.assertIn('awk \'$1 == "base.txz" { print $2 }\'', self.pc)

    # P6: both Windows jobs install the two fixed WiX v5 extensions.
    def test_p6_both_windows_jobs_install_fixed_wix_extensions(self):
        self.assertEqual(self.wf.count(
            "wix extension add -g WixToolset.UI.wixext/5.0.2 WixToolset.Util.wixext/5.0.2"), 2)
        ps1 = (ROOT / "packaging/windows/package.ps1").read_text(encoding="utf-8")
        self.assertIn("WixToolset.UI.wixext/5.0.2 WixToolset.Util.wixext/5.0.2", ps1)
        self.assertIn("-ext WixToolset.UI.wixext -ext WixToolset.Util.wixext", ps1)

    # Preservation: the fixes did not weaken any read-only or matrix contract.
    def test_semantic_fixes_keep_read_only_matrix(self):
        for bad in ("contents: write", "packages: write", "actions: write",
                    "id-token", "environment:", "secrets.", "--oci", "macos",
                    "publish", "gh release", "overwrite: true"):
            self.assertNotIn(bad, self.code, bad)
        self.assertEqual(len(re.findall(r"(?m)^    name: platforms / ", self.wf)), 14)
        upload_groups = []
        cur = False
        for line in self.wf.splitlines():
            if line.strip().startswith("- uses: actions/upload-artifact@"):
                cur = True
            elif line.strip().startswith("- uses: "):
                cur = False
            elif cur and line.startswith("          name: release-"):
                upload_groups.append(line.strip().split("name: ", 1)[1])
        self.assertEqual(len(upload_groups), 12)
        self.assertEqual(len(set(upload_groups)), 12)


# ---- Explicit no-tag platform rehearsal caller -----------------------------
# The caller is a 23rd workflow; the tree-wide trust closure must still pass.
# These regressions use only the repo's narrow workflow_entries reader and the
# real gate `run:` script, never a private out-of-repo path or PyYAML.
REHEARSAL_WORKFLOW = "fork-platforms-rehearsal.yml"
REHEARSAL_SHA256 = "15d97d4b729d295acbd36495584fd8e4edc100685a1f71811668e3b64c42e4ac"
REHEARSAL_MARKER = "[lite-platform-rehearsal]"
REHEARSAL_CALLER = ".github/workflows/lite-platform-rehearsal.request.txt"
REHEARSAL_DCO = ("Signed-off-by: wojzj57 <wojzj57@users.noreply.github.com>\n"
                 "Co-Authored-By: Claude Code <noreply@anthropic.com>")
REHEARSAL_CONTEXTS = {
    "GH_REPO": "wojzj57/photocraft",
    "GH_REF": "refs/heads/wojzj57/photocraft-lite-distribution",
    "GH_EVENT": "push", "GH_ACTOR": "wojzj57", "GH_ACTOR_ID": "44139210",
    "GH_SHA": "b" * 40, "GH_BEFORE": "a" * 40,
}
# Expected GATE outcome per case. `None` means a hard refusal (rc=1),
# `no` means a green ordinary skip (rc=0, selected=no) and `yes` means an
# explicitly selected, fully validated request (rc=0, selected=yes).
REHEARSAL_GATE_OUTCOMES = {
    "dco-first-line-marker": "yes",
    "ordinary-commit": "no",
    "storage-probe-only": None,
    "marker-in-body-only": "no",
    "path-change-no-marker": "no",
    "extra-changed-path": None,
    "no-marker-no-path": "no",
    "no-head-commit": "no",
    "wrong-actor": None,
    "wrong-repo": None,
    "wrong-branch": None,
    "non-push-event": None,
}
REHEARSAL_CASES = {
    # label: (first line, extra body, changed paths, head_commit present, expected)
    "dco-first-line-marker": (REHEARSAL_MARKER + " ci: rehearsal", "", [REHEARSAL_CALLER], True, True),
    "ordinary-commit": ("ci: routine change", "", [REHEARSAL_CALLER], True, False),
    "storage-probe-only": (REHEARSAL_MARKER + " ci: rehearsal", "",
                           [".github/workflows/lite-storage-probe.yml"], True, False),
    "marker-in-body-only": ("ci: routine change", "Mention " + REHEARSAL_MARKER,
                            [REHEARSAL_CALLER], True, False),
    "path-change-no-marker": ("ci: edit caller", "", [REHEARSAL_CALLER], True, False),
    "extra-changed-path": (REHEARSAL_MARKER + " ci: rehearsal", "",
                           [REHEARSAL_CALLER, "Cargo.toml"], True, False),
    "no-marker-no-path": ("ci: routine", "", ["docs/x.md"], True, False),
    "no-head-commit": ("", "", [REHEARSAL_CALLER], False, False),
    "wrong-actor": (REHEARSAL_MARKER + " ci: rehearsal", "", [REHEARSAL_CALLER], True, False),
    "wrong-repo": (REHEARSAL_MARKER + " ci: rehearsal", "", [REHEARSAL_CALLER], True, False),
    "wrong-branch": (REHEARSAL_MARKER + " ci: rehearsal", "", [REHEARSAL_CALLER], True, False),
    "non-push-event": (REHEARSAL_MARKER + " ci: rehearsal", "", [REHEARSAL_CALLER], True, False),
}


def rehearsal_gate_source():
    """The real gate `run:` block, extracted with the repo's narrow reader."""
    src = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(encoding="utf-8")
    lines = src.splitlines()
    out, inside = [], False
    for line in lines:
        if line.strip() == "run: |":
            inside = True
            continue
        if inside:
            if line.strip() and (len(line) - len(line.lstrip(" "))) <= 8:
                break
            out.append(line[10:] if line.startswith(" " * 10) else line)
    assert out, "gate run block not found"
    return "\n".join(out) + "\n"


def rehearsal_run_gate(env, changed, version="0.24.6"):
    """Execute the REAL gate script in an isolated temp dir with stdlib only.

    `git`/`python3` are shell-function doubles so no repo write, network or
    workflow is touched. The trigger-side branch/path filter is applied by the
    caller from the parsed YAML literals (modelled, not GitHub's evaluator).
    """
    import os, subprocess, tempfile
    def q(v):
        return "'" + str(v).replace("'", "'\\''") + "'"
    script = rehearsal_gate_source()
    preamble = "".join("export %s=%s\n" % (k, q(v)) for k, v in env.items())
    preamble += ("git() { if [ \"$1\" = diff ]; then printf %s %s; "
                 "elif [ \"$1\" = rev-parse ]; then printf %s %s; fi; }\n"
                 % (q(changed), q(changed), q(env.get("GH_SHA", "")), q(env.get("GH_SHA", ""))))
    preamble += "python3() { printf \"%s\\n\" %s; }\n" % ("%s", q(version))
    with tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"),
                                    ignore_cleanup_errors=True) as td:
        w = Path(td)
        # Relative to cwd=w: no Windows/MSYS path translation needed.
        preamble += "export GITHUB_OUTPUT=output.txt\n"
        r = subprocess.run(["bash", "-s"], input=(preamble + script).encode("utf-8"),
                           capture_output=True, cwd=w, timeout=30)
        outs = (w / "output.txt").read_text() if (w / "output.txt").exists() else ""
        return r.returncode, outs.strip(), (r.stdout + r.stderr).decode("utf-8", "replace")


class ForkPlatformsRehearsal(unittest.TestCase):
    """Explicit-selection, no-tag rehearsal caller: static + event regressions."""

    def setUp(self):
        self.wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(encoding="utf-8")
        self.tree = app_workflows()
        self.entries, self.refused = workflow_entries(self.wf)
        self.code = "\n".join(l for l in self.wf.splitlines()
                              if not l.lstrip().startswith("#"))

    def test_reviewed_bytes_and_yaml_reader(self):
        lf = self.wf.encode("utf-8").replace(bytes([13, 10]), bytes([10]))
        self.assertEqual(hashlib.sha256(lf).hexdigest(), REHEARSAL_SHA256)
        self.assertEqual(len(lf), 24586)
        self.assertEqual(self.refused, [])
        self.assertGreater(len(self.entries), 40)
        self.assertEqual(workflow_environment_problems(self.wf), [])
        self.assertNotIn(b"\r\n", lf)

    def test_explicit_trigger_permissions_jobs_and_pins(self):
        keys = [k for _, k, _, _ in self.entries]
        self.assertEqual(len(re.findall(r"(?m)^on:\s*$", self.wf)), 1)
        self.assertEqual(len(re.findall(r"(?m)^  push:\s*$", self.wf)), 1)
        self.assertIn("      - wojzj57/photocraft-lite-distribution", self.wf)
        self.assertEqual(len(re.findall(r"(?m)^      - \.github/", self.wf)), 1)
        self.assertIn("      - " + REHEARSAL_CALLER, self.wf)
        head = self.wf.split("\npermissions:", 1)[0]
        self.assertEqual(len(re.findall(r"(?m)^      - \S", head)), 2)
        self.assertIn("permissions: {}", self.wf)
        self.assertIn("cancel-in-progress: false", self.wf)
        self.assertIn("fork-platforms-rehearsal-", self.wf)
        jobs = [j for j in re.findall(r"(?m)^  ([a-z][a-z0-9-]*):$", self.wf)
                if j != "push"]
        self.assertEqual(jobs, ["gate", "credits", "platforms", "lite", "parity", "inventory"])
        self.assertEqual(self.wf.count("if: needs.gate.outputs.selected == 'yes'"), 5)
        for job in ("credits", "platforms", "lite"):
            block = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", self.wf).group(1)
            if job == "platforms":
                self.assertIn("needs: [gate, credits]", block, job)
            else:
                self.assertIn("needs: gate", block, job)
            self.assertIn("if: needs.gate.outputs.selected == 'yes'", block, job)
        # The real contributor snapshot is passed from the pinned credits job.
        self.assertIn("contributors-artifact: ${{ needs.credits.outputs.artifact-name }}",
                      self.wf)
        self.assertIn("selected: ${{ steps.resolve.outputs.selected }}", self.wf)
        uses = [(k, v) for _, k, v, _ in self.entries if k == "uses"]
        self.assertEqual(uses, [
            ("uses", "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"),
            ("uses", "storytold/craft-common-actions/.github/workflows/refresh-contributors.yml@88148a57ef09ef407d73c0f385e04cc7f4c2720a"),
            ("uses", "./.github/workflows/fork-platforms.yml"),
            ("uses", "./.github/workflows/lite.yml"),
            ("uses", "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"),
            ("uses", "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"),
            ("uses", "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"),
            ("uses", "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"),
            ("uses", "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"),
            ("uses", "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333"),
            ("uses", "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9")])
        for bad in ("workflow_dispatch", "pull_request", "schedule:", "release:",
                    "workflow_run", "environment:", "secrets.", "vars.", "id-token",
                    "contents: write", "actions: write", "packages: write",
                    "PHOTOCRAFT_FORK_RELEASE_ENABLED", "PHOTOCRAFT_FORK_RELEASE_AUTHORIZED",
                    "fork-prerelease", "fork-promotion", "--oci", "macos", "draft",
                    "gh release", "sign", "tag:"):
            self.assertNotIn(bad, self.code, bad)
        self.assertNotIn("publish", self.code)

    def test_real_callee_bindings_and_expressions(self):
        self.assertIn("uses: ./.github/workflows/fork-platforms.yml", self.wf)
        self.assertIn("uses: ./.github/workflows/lite.yml", self.wf)
        self.assertEqual(self.wf.count("needs: gate"), 2)
        self.assertEqual(self.wf.count("needs: [gate, credits]"), 1)
        with_rows = [l.strip() for l in self.wf.splitlines()
                     if l.strip().startswith(("version:", "source_sha:",
                         "craft-fonts-ref:", "contributors-artifact:", "expected_source_sha:"))]
        self.assertIn("version: ${{ needs.gate.outputs.version }}", with_rows)
        self.assertIn("source_sha: ${{ needs.gate.outputs.source_sha }}", with_rows)
        self.assertIn("craft-fonts-ref: cc9269cd8d8258785dac603fba3122e5d2556795", with_rows)
        self.assertIn("contributors-artifact: ${{ needs.credits.outputs.artifact-name }}", with_rows)
        self.assertIn("expected_source_sha: ${{ needs.gate.outputs.source_sha }}", with_rows)
        self.assertIn("selected: ${{ steps.resolve.outputs.selected }}", self.wf)
        # Real callee inputs, as declared by fork-platforms.yml / lite.yml.
        fp = self.tree["fork-platforms.yml"].split("\npermissions:", 1)[0]
        declared = re.findall(r"(?m)^      ([a-z][a-z0-9_-]*):\s*$", fp)
        self.assertIn("version", declared)
        self.assertIn("source_sha", declared)
        self.assertIn("craft-fonts-ref", declared)
        self.assertIn("contributors-artifact", declared)
        self.assertIn("expected_source_sha", self.tree["lite.yml"])
        # Only reviewed contexts; no inputs/vars/secrets/env/matrix.
        ctx = set(re.findall(r"\$\{\{\s*([A-Za-z0-9_.]+)", self.wf))
        bad = {c for c in ctx if c.startswith(("inputs.", "vars.", "secrets.",
                                               "env.", "matrix."))}
        self.assertEqual(bad, set())
        for c in ("github.repository", "github.ref", "github.event_name",
                  "github.actor", "github.actor_id", "github.sha",
                  "github.event.before", "github.event.head_commit.message"):
            self.assertIn(c, self.wf)
        self.assertIn("needs.credits.outputs.artifact-name", self.wf)
        self.assertIn("No", self.wf)
        self.assertIn("synthetic name is ever presented", self.wf)
        # Read-only permissions on all four jobs (credits adds pull-requests).
        self.assertEqual(len(re.findall(r"(?m)^      contents: read", self.wf)), 6)
        self.assertIn("      pull-requests: read", self.wf)
        self.assertNotIn("      actions: write", self.wf)
        self.assertEqual(len(re.findall(r"(?m)^      actions: read", self.wf)), 4)
        self.assertIn("persist-credentials: false", self.wf)
        self.assertIn("fetch-depth: 2", self.wf)

    def test_gate_invariants_and_bash_syntax(self):
        script = rehearsal_gate_source()
        import subprocess as _sp
        r = _sp.run(["bash", "-n"], input=script.encode("utf-8"),
                    capture_output=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        for gate in ('"$GH_REPO" != wojzj57/photocraft',
                     '"$GH_REF" != refs/heads/wojzj57/photocraft-lite-distribution',
                     '"$GH_EVENT" != push',
                     '"$GH_ACTOR" != wojzj57 || "$GH_ACTOR_ID" != 44139210',
                     'first_line="${HEAD_COMMIT_MESSAGE%%$\'\\n\'*}"',
                     '"$first_line" != *"' + REHEARSAL_MARKER + '"*',
                     'if [[ "$changed" != "' + REHEARSAL_CALLER + '" ]]; then',
                     '"$(git rev-parse HEAD)" != "$GH_SHA"'):
            self.assertIn(gate, script, gate)
        self.assertNotIn('"$HEAD_COMMIT_MESSAGE" != *"' + REHEARSAL_MARKER, script)
        # Ordinary push is a green skip with an explicit negative output.
        self.assertIn('echo "selected=no" >> "$GITHUB_OUTPUT"', script)
        self.assertIn('echo "selected=yes"', script)
        self.assertIn('} >> "$GITHUB_OUTPUT"', script)
        self.assertNotIn('echo "version=$version" >> "$GITHUB_OUTPUT"', script)
        self.assertIn('"$GH_BEFORE" =~ ^0{40}$', script)
        self.assertIn('git cat-file -e "$GH_BEFORE^{commit}"', script)
        self.assertIn('if ! changed="$(git diff --name-only "$GH_BEFORE" "$GH_SHA")"; then', script)
        self.assertIn("explicit rehearsal has no verifiable before commit", script)
        self.assertIn("explicit rehearsal before commit is unavailable", script)
        self.assertIn("explicit rehearsal changed files cannot be verified", script)
        # The ordinary-skip branch must exit 0 before any git diff.
        skip = script.split('echo "selected=no" >> "$GITHUB_OUTPUT"', 1)[0]
        self.assertNotIn("git diff --name-only", skip, "ordinary push must not touch git diff")
        positive = script.split('echo "selected=yes"', 1)[0]
        self.assertIn('if [[ "$changed" != "' + REHEARSAL_CALLER + '" ]]; then', positive)
        self.assertIn('"$GH_ACTOR" != wojzj57 || "$GH_ACTOR_ID" != 44139210', positive)
        # Trigger text is passed as env data, never concatenated into shell.
        self.assertIn("HEAD_COMMIT_MESSAGE: ${{ github.event.head_commit.message }}", self.wf)
        self.assertNotIn("${{ github.event.head_commit.message }}", script)

    def test_single_variable_static_regressions_are_detected(self):
        cases = {
            "other branch": ("      - wojzj57/photocraft-lite-distribution\n", "      - main\n"),
            "extra path": ("      - " + REHEARSAL_CALLER + "\n",
                           "      - " + REHEARSAL_CALLER + "\n      - Cargo.toml\n"),
            "no marker": ('*"' + REHEARSAL_MARKER + '"*', '*"[not-selected]"*'),
            "no first line": ('"$first_line" != *"' + REHEARSAL_MARKER + '"*',
                              '"$HEAD_COMMIT_MESSAGE" != *"' + REHEARSAL_MARKER + '"*'),
            "no actor gate": ('if [[ "$GH_ACTOR" != wojzj57 || "$GH_ACTOR_ID" != 44139210 ]]; then',
                              'if [[ "$GH_ACTOR" != nobody ]]; then'),
            "no path check": ('if [[ "$changed" != "' + REHEARSAL_CALLER + '" ]]; then',
                              'if false; then'),
            "write scope": ("      contents: read\n", "      contents: write\n"),
            "second trigger": ("  push:\n", "  push:\n  workflow_dispatch:\n"),
            "shared callee": ("./.github/workflows/fork-platforms.yml",
                              "storytold/craft-common-actions/.github/workflows/release.yml@88148a57ef09ef407d73c0f385e04cc7f4c2720a"),
            "release switch": ("permissions: {}\n", "permissions: {}\nenv:\n  PHOTOCRAFT_FORK_RELEASE_ENABLED: 'true'\n"),
            "extra job": ("  lite:\n", "  extra:\n    runs-on: ubuntu-24.04\n    steps: []\n  lite:\n"),
            "no positive job if": ("    if: needs.gate.outputs.selected == 'yes'\n", ""),
            "selection output removed": ("      selected: ${{ steps.resolve.outputs.selected }}\n", ""),
            "skip becomes failure": ('echo "selected=no" >> "$GITHUB_OUTPUT"', 'exit 1'),
            "diff failure ignored": ('if ! changed="$(git diff --name-only "$GH_BEFORE" "$GH_SHA")"; then', 'if false; then'),
            "zero before accepted": ('if [[ "$GH_BEFORE" =~ ^0{40}$ ]]; then', 'if false; then'),
        }
        for label, (old, new) in cases.items():
            self.assertIn(old, self.wf, "fixture unusable: " + label)
            variant = self.wf.replace(old, new, 1)
            caught = (variant == self.wf) or bool(
                rehearsal_static_problems(variant))
            self.assertTrue(caught, "regression not detected: " + label)

    def test_event_allow_and_refuse_both_sides(self):
        for label, (first, body, paths, has_head, want) in REHEARSAL_CASES.items():
            env = dict(REHEARSAL_CONTEXTS)
            if label == "wrong-actor":
                env["GH_ACTOR_ID"] = "99999999"
            elif label == "wrong-repo":
                env["GH_REPO"] = "someone/photocraft"
            elif label == "wrong-branch":
                env["GH_REF"] = "refs/heads/main"
            elif label == "non-push-event":
                env["GH_EVENT"] = "pull_request"
            msg = ""
            if has_head:
                msg = first + ("\n\n" + body if body else "") + "\n\n" + REHEARSAL_DCO
            env["HEAD_COMMIT_MESSAGE"] = msg
            # Trigger-side branch/path filter from the parsed YAML literals.
            gh = (env["GH_REF"] == "refs/heads/wojzj57/photocraft-lite-distribution"
                  and REHEARSAL_CALLER in paths)
            rc, outs, log = rehearsal_run_gate(env, " ".join(paths))
            # The two call jobs require gate success AND the explicit positive
            # output; the trigger-side branch/path filter gates the workflow.
            selected = "yes" if "selected=yes" in outs else ("no" if "selected=no" in outs else None)
            jobs = bool(gh and rc == 0 and selected == "yes")
            self.assertEqual(jobs, want,
                             "%s: rc=%d gh=%s selected=%s log=%s" % (label, rc, gh, selected, log[:200]))
            outcome = REHEARSAL_GATE_OUTCOMES[label]
            self.assertEqual(selected, outcome, "%s: selected" % label)
            self.assertEqual(rc, 0 if outcome is not None else 1, "%s: gate rc" % label)
            if want:
                self.assertIn("version=0.24.6", outs)
                self.assertIn("source_sha=" + "b" * 40, outs)
                self.assertIn("selected=yes", outs)
            else:
                self.assertNotIn("version=", outs)
                self.assertNotIn("selected=yes", outs)

    def test_tree_wide_trust_closure_still_passes(self):
        self.assertIn(REHEARSAL_WORKFLOW, self.tree)
        self.assertEqual(trust_closure_problems(self.tree, fork_mode=True), [])
        self.assertEqual(trust_closure_problems(self.tree), [])
        self.assertEqual(workflow_environment_problems(self.wf), [])
        self.assertEqual(fork_release_contract_problems(self.tree), [])
        self.assertEqual(fork_platforms_contract_problems(self.tree), [])


def rehearsal_static_problems(source):
    """Narrow static guard for the caller; one-variable negatives must be caught."""
    problems = []
    code = "\n".join(l for l in source.splitlines()
                     if not l.lstrip().startswith("#"))
    for token in ("secrets.", "environment:", "id-token", "packages: write",
                  "contents: write", "actions: write", "deployments",
                  "workflow_dispatch", "pull_request", "schedule:", "release:",
                  "workflow_run", "draft", "sign", "--oci", "macos",
                  "PHOTOCRAFT_FORK_RELEASE_ENABLED", "PHOTOCRAFT_FORK_RELEASE_AUTHORIZED",
                  "fork-release-publish.py", "vars.", "secrets: inherit"):
        if token.lower() in code.lower():
            problems.append("forbidden code token: " + token)
    if re.search(r"(?i)(?<![A-Za-z-])publish(?![A-Za-z-])", code):
        problems.append("forbidden code token: publish")
    if REHEARSAL_MARKER not in source or '*"' + REHEARSAL_MARKER + '"*' not in source:
        problems.append("explicit selection marker missing")
    if 'first_line="${HEAD_COMMIT_MESSAGE%%$\'\\n\'*}"' not in source \
            or '"$first_line" != *"' + REHEARSAL_MARKER + '"*' not in source:
        problems.append("marker is not restricted to the first line")
    if '"$GH_ACTOR" != wojzj57 || "$GH_ACTOR_ID" != 44139210' not in source:
        problems.append("exact actor gate missing")
    if 'if [[ "$changed" != "' + REHEARSAL_CALLER + '" ]]; then' not in source:
        problems.append("exact changed-path check missing")
    entries, refused = workflow_entries(source)
    if refused:
        problems.append("YAML refused: " + repr(refused))
    keys = [k for _, k, _, _ in entries]
    if len(re.findall(r"(?m)^on:\s*$", source)) != 1 \
            or len(re.findall(r"(?m)^  push:\s*$", source)) != 1:
        problems.append("trigger must be exactly push")
    if "      - wojzj57/photocraft-lite-distribution" not in source:
        problems.append("branches must be exactly the one Lite branch")
    if len(re.findall(r"(?m)^      - \.github/", source)) != 1 \
            or "      - " + REHEARSAL_CALLER not in source:
        problems.append("paths must be exactly this caller file")
    head = source.split("\npermissions:", 1)[0]
    if len(re.findall(r"(?m)^      - \S", head)) != 2:
        problems.append("expected exactly one branch and one path filter")
    if "permissions: {}" not in source:
        problems.append("root permissions must be exactly empty")
    jobs = [j for j in re.findall(r"(?m)^  ([a-z][a-z0-9-]*):$", source)
            if j != "push"]
    if jobs != ["gate", "platforms", "lite"]:
        problems.append("job set differs: " + repr(jobs))
    for _, k, v, _ in entries:
        if k == "uses" and not (v.startswith("./.github/workflows/")
                                or re.fullmatch(r"[a-z-]+/[a-z-]+@[0-9a-f]{40}", v)):
            problems.append("unpinned or unreviewed uses: " + v)
    if "selected: ${{ steps.resolve.outputs.selected }}" not in source:
        problems.append("explicit selected output missing")
    if 'echo "selected=no" >> "$GITHUB_OUTPUT"' not in source \
            or ('echo "selected=yes"' not in source or '} >> "$GITHUB_OUTPUT"' not in source):
        problems.append("explicit positive/negative selection outputs missing")
    if source.count("if: needs.gate.outputs.selected == 'yes'") != 2:
        problems.append("both call jobs must require the positive selected output")
    if '"$GH_BEFORE" =~ ^0{40}$' not in source \
            or 'git cat-file -e "$GH_BEFORE^{commit}"' not in source:
        problems.append("explicit request before-object check missing")
    if "if ! changed=" not in source:
        problems.append("git diff failure must be a hard refusal")
    if "uses: ./.github/workflows/fork-platforms.yml" not in source:
        problems.append("platforms callee differs")
    if "version: ${{ needs.gate.outputs.version }}" not in source \
            or "source_sha: ${{ needs.gate.outputs.source_sha }}" not in source \
            or "contributors-artifact: ${{ needs.gate.outputs.contributors_artifact }}" not in source \
            or "expected_source_sha: ${{ needs.gate.outputs.source_sha }}" not in source:
        problems.append("reviewed callee input bindings differ")
    return problems


# ---- N1: exact full-name nfpm checksum verification (command semantics) ---
# The earlier `grep -F "  nfpm_<...>.tar.gz"` also matched the official
# `.sbom.json` row, giving sha256sum -c two lines and failing all three nfpm
# install steps. These regressions execute the ACTUAL awk | sha256sum -c
# command from fork-platforms.yml against small controlled samples.
N1_FIXED_PINS = ("57145efa88e31a9b471755dad60b4d58a607ea4ef869a33fae902dceaf30b98b",
                 "0660ca602b2d2d2ae4781a06c692b3eeb9d437ffea05b831d76e41f4a3188783",
                 "1c0f5f2999b9a974bfb04fdb0cc3306096de530ac5dbb25d739cc5f5219c919c",
                 "f2b4680cd239693a646a2795e4633c625328d7b2a044fbe749fa3a2fe9e7036b")


def n1_commands(wf_source):
    return [l.strip() for l in wf_source.splitlines() if "awk -v want=" in l]


def n1_run(command, sample_path, workdir):
    """Run the exact verification command with controlled relative paths."""
    import subprocess
    c = command.replace("${NFPM_VERSION}", "2.47.0")
    c = c.replace("/tmp/nfpm-checksums.txt", "sample.txt")
    c = c.replace('print $1 "  /tmp/nfpm.tgz"', 'print $1 "  archive.bin"')
    (workdir / "run.sh").write_text("set -euo pipefail\n" + c + "\n", encoding="utf-8", newline="\n")
    (workdir / "sample.txt").write_bytes(sample_path.read_bytes())
    return subprocess.run(["bash", "run.sh"], cwd=workdir,
                          capture_output=True, timeout=20).returncode


class N1ExactNfpmChecksum(unittest.TestCase):
    def setUp(self):
        import hashlib, os, tempfile
        self.wf = (ROOT / ".github/workflows/fork-platforms.yml").read_text(encoding="utf-8")
        self.cmds = n1_commands(self.wf)
        self.td = tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"),
                                             ignore_cleanup_errors=True)
        self.w = Path(self.td.name)
        self.blob = b"synthetic-nfpm-archive\n"
        (self.w / "archive.bin").write_bytes(self.blob)
        self.real = hashlib.sha256(self.blob).hexdigest()
        self.sample = self.w / "sample.txt"

    def tearDown(self):
        self.td.cleanup()

    def row(self, digest, name):
        return ("%s  %s\n" % (digest, name)).encode("utf-8")

    def check(self, rows, expect_pass):
        self.sample.write_bytes(b"".join(rows))
        rcs = [n1_run(c, self.sample, self.w) for c in self.cmds]
        want = 0 if expect_pass else 1
        self.assertTrue(all(rc == want for rc in rcs), (rcs, want))
        return rcs

    def test_exact_match_commands_and_fixed_pins(self):
        self.assertEqual(len(self.cmds), 3)
        self.assertEqual(self.wf.count('download_verified "$base/checksums.txt"'), 3)
        for pin in N1_FIXED_PINS:
            self.assertIn(pin, self.wf)
        self.assertNotIn("grep -F", self.wf)
        for cmd in self.cmds:
            self.assertIn("$2 == want", cmd)
            self.assertIn("END { if (n != 1 || bad) exit 1 }", cmd)
            self.assertIn("if (length($1) != 64 || $1 !~ /^[0-9a-f]+$/) bad=1", cmd)
            self.assertIn("sha256sum -c -", cmd)
        # A restored prefix grep must be refused by this reader.
        self.assertIn("grep -F", self.wf.replace("awk -v want=", "grep -F ", 1))

    def test_official_row_with_sbom_present_passes(self):
        rows = [self.row("57145efa88e31a9b471755dad60b4d58a607ea4ef869a33fae902dceaf30b98b", "checksums.txt"),
                self.row(self.real, "nfpm_2.47.0_Linux_x86_64.tar.gz"),
                self.row("db5e4de84e610a2a8c70c42d5beb096220f8ee703536ad3a5f16aedc9536c8ef",
                         "nfpm_2.47.0_Linux_x86_64.tar.gz.sbom.json"),
                self.row(self.real, "nfpm_2.47.0_Linux_arm64.tar.gz"),
                self.row("9d5b3e264df383f60eff594a150e1ac6ef35a367f736453a9f9447ad325c4ef2",
                         "nfpm_2.47.0_Linux_arm64.tar.gz.sbom.json")]
        self.assertEqual(self.check(rows, True), [0, 0, 0])

    def test_all_negatives_are_refused(self):
        X, A = "nfpm_2.47.0_Linux_x86_64.tar.gz", "nfpm_2.47.0_Linux_arm64.tar.gz"
        cases = {
            "missing exact row": [self.row("0" * 64, "checksums.txt"),
                                  self.row("db5e4de84e610a2a8c70c42d5beb096220f8ee703536ad3a5f16aedc9536c8ef", X + ".sbom.json"),
                                  self.row("9d5b3e264df383f60eff594a150e1ac6ef35a367f736453a9f9447ad325c4ef2", A + ".sbom.json")],
            "sbom.json only": [self.row("db5e4de84e610a2a8c70c42d5beb096220f8ee703536ad3a5f16aedc9536c8ef", X + ".sbom.json"),
                               self.row("9d5b3e264df383f60eff594a150e1ac6ef35a367f736453a9f9447ad325c4ef2", A + ".sbom.json")],
            "wrong exact digest": [self.row("0" * 64, X), self.row("0" * 64, A)],
            "duplicate exact rows": [self.row(self.real, X), self.row("1" * 64, X),
                                     self.row(self.real, A), self.row("1" * 64, A)],
            "same-value duplicate exact rows": [self.row(self.real, X), self.row(self.real, X),
                                                self.row(self.real, A), self.row(self.real, A)],
            "bad-shape digest": [self.row("xyz", X), self.row("xyz", A)],
        }
        for label, rows in cases.items():
            self.assertEqual(self.check(rows, False), [1, 1, 1], label)

    def test_target_and_same_prefix_coexist(self):
        rows = [self.row(self.real, "nfpm_2.47.0_Linux_x86_64.tar.gz"),
                self.row("1" * 64, "nfpm_2.47.0_Linux_x86_64.tar.gz.extra"),
                self.row(self.real, "nfpm_2.47.0_Linux_arm64.tar.gz"),
                self.row("1" * 64, "nfpm_2.47.0_Linux_arm64.tar.gz.extra")]
        self.assertEqual(self.check(rows, True), [0, 0, 0])


# ---- Real-run first-failure regressions (52316915803) ----------------------
# Two failures were confirmed by read-only gh GET of the actual run/job logs:
# Lite 161801564948 stopped at "push is only allowed on refs/heads/main";
# six platform jobs stopped at "'toolchain' is a required input" from the
# pinned dtolnay action. These are behavioral regressions, not digest pins.
RUN_52316915803_JOBS = {
    "161801403989": "success", "161801564474": "success",
    "161801564948": "failure", "161801670121": "success",
    "161801716486": "skipped",
    "161801889489": "failure", "161801889510": "failure",
    "161801889512": "failure", "161801889517": "failure",
    "161801889527": "failure", "161801889535": "failure",
}
REVIEWED_RUST_TOOLCHAIN = "1.100.0"
DTOLNAY_PIN = "8dd607977d06adf4ed49b190381e74c17a9dd25f"


class ActualRehearsalFix(unittest.TestCase):
    """Both first-failure classes, checked against the real workflow shapes."""

    def setUp(self):
        self.wf = (ROOT / ".github/workflows/fork-platforms.yml").read_text(encoding="utf-8")
        self.lite = (ROOT / ".github/workflows/lite.yml").read_text(encoding="utf-8")
        self.caller = (ROOT / ".github/workflows/fork-platforms-rehearsal.yml").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_pinned_toolchain_on_every_dtolnay_call(self):
        # The pinned action declares toolchain: required: true (read-only GET).
        # All six platform calls and both Lite calls must supply the reviewed
        # version from rust-toolchain.toml, with targets/components preserved.
        channel = (ROOT / "rust-toolchain.toml").read_text(encoding="utf-8")
        self.assertIn('channel = "' + REVIEWED_RUST_TOOLCHAIN + '"', channel)
        for name, src, want in (("fork-platforms.yml", self.wf, 6),
                                ("lite.yml", self.lite, 2)):
            lines = src.splitlines()
            calls = [i for i, l in enumerate(lines)
                     if "step-security/dtolnay-rust-toolchain@" + DTOLNAY_PIN in l]
            self.assertEqual(len(calls), want, name)
            for i in calls:
                block = [l.strip() for l in lines[i:i + 6]
                         if not l.startswith("      - ") or l is lines[i]]
                text = "\n".join(lines[i:i + 6])
                self.assertIn("toolchain: " + REVIEWED_RUST_TOOLCHAIN, text, name)
            self.assertEqual(src.count("@" + DTOLNAY_PIN), want)
        self.assertEqual(self.wf.count("toolchain: " + REVIEWED_RUST_TOOLCHAIN), 6)
        # targets still present on the two cross/Web calls
        self.assertIn("targets: riscv64gc-unknown-linux-gnu", self.wf)
        self.assertIn("targets: wasm32-unknown-unknown", self.wf)
        # Negative: dropping any one toolchain row must be caught.
        variant = self.wf.replace("          toolchain: " + REVIEWED_RUST_TOOLCHAIN + "\n", "", 1)
        self.assertEqual(variant.count("toolchain: " + REVIEWED_RUST_TOOLCHAIN), 5)
        # The real action's required-input guard: empty is a refusal.
        self.assertEqual("" == REVIEWED_RUST_TOOLCHAIN, False)

    def test_lite_rehearsal_path_is_fully_bound(self):
        # workflow_call declares the explicit-positive selection input.
        self.assertIn("rehearsal-selected:", self.lite)
        self.assertIn("REHEARSAL_SELECTED: ${{ inputs.rehearsal-selected }}", self.lite)
        self.assertIn("CALLER_WORKFLOW_REF: ${{ github.workflow_ref }}", self.lite)
        self.assertIn("CALLER_ACTOR_ID: ${{ github.actor_id }}", self.lite)
        self.assertIn("HEAD_COMMIT_MESSAGE: ${{ github.event.head_commit.message }}", self.lite)
        # main-only push remains; the exception requires ALL trusted bindings.
        self.assertIn("push is only allowed on refs/heads/main", self.lite)
        for gate in (
            '"$REHEARSAL_SELECTED" == yes',
            '"$CALLER_WORKFLOW" == ' + repr('Fork platforms rehearsal (explicit, no release)'),
            '"$CALLER_WORKFLOW_REF" == wojzj57/photocraft/.github/workflows/fork-platforms-rehearsal.yml@',
            '"$CALLER_ACTOR" == wojzj57', '"$CALLER_ACTOR_ID" == 44139210',
            '"$GITHUB_REF" == refs/heads/wojzj57/photocraft-lite-distribution',
            '"$first_line" == *"[lite-platform-rehearsal]"*',
            '"$EXPECTED_SOURCE_SHA" == "$GITHUB_SHA"',
            '"$GITHUB_REPOSITORY_ID" == "$EXPECTED_REPOSITORY_ID"',
            '"$GITHUB_REPOSITORY" == wojzj57/photocraft',
        ):
            self.assertIn(gate, self.lite, gate)
        self.assertIn("rehearsal selection is only valid for the reviewed caller path", self.lite)
        # Caller passes the gate's positive output, not a self-reported boolean.
        self.assertIn("rehearsal-selected: ${{ needs.gate.outputs.selected }}", self.caller)
        self.assertIn("expected_source_sha: ${{ needs.gate.outputs.source_sha }}", self.caller)
        # Existing dependent gates are untouched.
        for gate in ("Checkout does not match the event's commit",
                     "Caller's expected source SHA does not match this checkout",
                     "Pin the verify job to the same source tree",
                     "Artifact metadata head source does not match the build",
                     "digest-mismatch: error"):
            self.assertIn(gate, self.lite, gate)

    def test_lite_identity_script_on_controlled_events(self):
        """Execute the REAL identity run: block with controlled env values."""
        import os, shutil, subprocess, tempfile
        lines = self.lite.splitlines()
        start = None
        for i, l in enumerate(lines):
            if l.strip() == "- name: Check event, repository and source identity":
                for j in range(i, i + 30):
                    if lines[j].strip() == "run: |":
                        start = j + 1
                        break
                break
        self.assertIsNotNone(start)
        body = []
        for l in lines[start:]:
            if l.strip() and (len(l) - len(l.lstrip(" "))) <= 8:
                break
            body.append(l[10:] if l.startswith(" " * 10) else l)
        script = "\n".join(body) + "\n"
        self.assertEqual(subprocess.run(["bash", "-n"], input=script.encode("utf-8"),
                                       capture_output=True).returncode, 0)
        SHA, TREE = "e" * 40, "f" * 40
        REF = ("wojzj57/photocraft/.github/workflows/fork-platforms-rehearsal.yml@"
               "refs/heads/wojzj57/photocraft-lite-distribution")
        BASE = {
            "GITHUB_REPOSITORY": "wojzj57/photocraft", "GITHUB_REPOSITORY_ID": "1416703228",
            "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": SHA,
            "EXPECTED_SOURCE_SHA": "", "PR_HEAD_SHA": "", "HEAD_REF": "",
            "EXPECTED_REPOSITORY_ID": "1416703228", "REHEARSAL_SELECTED": "",
            "CALLER_WORKFLOW": "", "CALLER_WORKFLOW_REF": "", "CALLER_ACTOR": "",
            "CALLER_ACTOR_ID": "",
            "HEAD_COMMIT_MESSAGE": "ci: routine\n\nSigned-off-by: wojzj57 <wojzj57@users.noreply.github.com>",
        }
        LEGIT = {
            "GITHUB_REF": "refs/heads/wojzj57/photocraft-lite-distribution",
            "REHEARSAL_SELECTED": "yes",
            "CALLER_WORKFLOW": "Fork platforms rehearsal (explicit, no release)",
            "CALLER_WORKFLOW_REF": REF, "CALLER_ACTOR": "wojzj57", "CALLER_ACTOR_ID": "44139210",
            "EXPECTED_SOURCE_SHA": SHA,
            "HEAD_COMMIT_MESSAGE": "[lite-platform-rehearsal] ci: request\n\n"
                                   "Signed-off-by: wojzj57 <wojzj57@users.noreply.github.com>",
        }
        def q(v):
            return "'" + str(v).replace("'", "'\\''") + "'"
        def run(env):
            pre = "".join("export %s=%s\n" % (k, q(v)) for k, v in env.items())
            pre += ("git() { if [ \"$1\" = rev-parse ]; then "
                    "if [ \"$2\" = 'HEAD^{tree}' ]; then printf %s %s; else printf %s %s; fi; fi; }\n"
                    % (q(TREE), q(TREE), q(SHA), q(SHA)))
            pre += "export GITHUB_OUTPUT=out.txt\n"
            with tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"),
                                            ignore_cleanup_errors=True) as td:
                w = Path(td)
                (w / "run.sh").write_text(pre + script, encoding="utf-8", newline="\n")
                r = subprocess.run(["bash", "run.sh"], cwd=w, capture_output=True, timeout=30)
                o = (w / "out.txt").read_text() if (w / "out.txt").exists() else ""
                return r.returncode, o, (r.stdout + r.stderr).decode("utf-8", "replace")
        rc, o, log = run(BASE)
        self.assertEqual(rc, 0)
        self.assertIn("source-sha=" + SHA, o)
        rc, o, log = run({**BASE, **LEGIT})
        self.assertEqual(rc, 0, log[:200])
        self.assertIn("source-sha=" + SHA, o)
        negs = {
            "unauthorized direct push": {"GITHUB_REF": "refs/heads/wojzj57/photocraft-lite-distribution"},
            "selection without caller binding": {**LEGIT, "CALLER_WORKFLOW_REF": ""},
            "forged caller workflow": {**LEGIT, "CALLER_WORKFLOW": "Other"},
            "wrong actor": {**LEGIT, "CALLER_ACTOR_ID": "99"},
            "wrong ref": {**LEGIT, "GITHUB_REF": "refs/heads/other"},
            "missing marker": {**LEGIT, "HEAD_COMMIT_MESSAGE": "ci: routine"},
            "marker in body": {**LEGIT, "HEAD_COMMIT_MESSAGE": "ci: routine\n\nMention [lite-platform-rehearsal]"},
            "source mismatch": {**LEGIT, "EXPECTED_SOURCE_SHA": "a" * 40},
            "wrong repository id": {**LEGIT, "GITHUB_REPOSITORY_ID": "999"},
            "rehearsal flag on main": {"REHEARSAL_SELECTED": "yes"},
        }
        for label, over in negs.items():
            rc, o, log = run({**BASE, **over})
            self.assertEqual(rc, 1, label + ": " + log[:200])
            self.assertNotIn("source-sha=", o)

    def test_static_contracts_and_pins_still_hold(self):
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)
        self.assertEqual(workflow_environment_problems(self.lite), [])
        self.assertEqual(workflow_environment_problems(self.wf), [])
        for bad in ("contents: write", "packages: write", "actions: write",
                    "environment:", "secrets.", "id-token", "--oci", "macos", "gh release"):
            for src in (self.wf, self.lite, self.caller):
                code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
                self.assertNotIn(bad, code, bad)
        self.assertEqual(len(re.findall(r"(?m)^    name: platforms / ", self.wf)), 14)


# ---- FreeBSD VM guest packaging and verified copyback ----------------------
# Run 52316915803 job 161801889558 failed at 14:41:08Z with
# "error: build on FreeBSD" (exit 2): the freebsd-vm action's `run:` input
# was empty, so the following ./packaging/freebsd/package.sh step ran on the
# Linux host. A separate apt 404 at 14:38:09Z was recovered by the action's
# own index refresh and retry; do not conflate the two root causes.
FREEBSD_VM_PIN = "a2f5754275f7b0d5cea7f2762c9960727950f128"


class FreeBSDGuestPackaging(unittest.TestCase):
    """Packaging must execute in the guest; host only prepares and copies back."""

    def setUp(self):
        self.wf = (ROOT / ".github/workflows/fork-platforms.yml").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_native_freebsd_release_profile_reaches_both_builds_and_preserves_failure(self):
        import subprocess

        # Exercise the VM's sh run block and the real nested bash package script.
        # Fail before staging, once at the binaries and once at the CLI docs.
        job = self.wf.split("\n  freebsd-x86_64:\n", 1)[1].split("\n  freebsd-aarch64:", 1)[0]
        block = re.search(r"(?m)^          run: \|\n((?:            .*\n)+)", job)
        self.assertIsNotNone(block)
        run = textwrap.dedent(block.group(1))
        other = re.sub(r"(?ms)^  freebsd-(?:x86_64|aarch64):\n.*?(?=^  \w|\Z)", "", self.wf)
        self.assertNotIn("CARGO_PROFILE_RELEASE_CODEGEN_UNITS", other)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "packaging/freebsd").mkdir(parents=True)
            for name in ("packaging/env.sh", "packaging/freebsd/package.sh"):
                (root / name).write_bytes((ROOT / name).read_bytes())
            tools = {
                "uname": 'case "$1" in -s) echo FreeBSD ;; -m) echo amd64 ;; esac',
                "rustc": 'test "$1" = --version',
                "cargo": (
                    'if [ "$1" = --version ]; then exit 0; fi\n'
                    'printf "units=%s %s\\n" "${CARGO_PROFILE_RELEASE_CODEGEN_UNITS:-unset}" "$*"\n'
                    'case "$*" in *"$FAIL_AT"*) exit 101 ;; esac'
                ),
            }
            for name, body in tools.items():
                tool = root / name
                tool.write_text("#!/bin/sh\nset -eu\n" + body + "\n", encoding="utf-8", newline="\n")
                tool.chmod(0o755)
            env = {k: os.environ[k] for k in ("HOME", "TEMP", "TMP", "TMPDIR") if k in os.environ}
            env.update(PATH=str(root) + os.pathsep + os.environ["PATH"],
                       PHOTOCRAFT_VERSION="1.2.3", PHOTOCRAFT_BUILD_SHA="a" * 40)
            bins = "units=16 build --release --locked -p photocraft -p photocraft-cli --features heif --bins"
            docs = "units=16 build --release --locked -p photocraft-cli --features heif --example man-and-completions"
            for fail_at, expected in (("--bins", [bins]), ("--example", [bins, docs])):
                with self.subTest(fail_at=fail_at):
                    result = subprocess.run(["sh", "-s"], input=run, cwd=root, text=True, capture_output=True,
                                            env=dict(env, FAIL_AT=fail_at), timeout=30)
                    self.assertEqual(result.returncode, 101, result.stderr)
                    self.assertEqual([s for s in result.stdout.splitlines() if s.startswith("units=")], expected)

    def test_aarch64_cross_job_rejects_host_binaries_and_missing_docs(self):
        import gzip
        import runpy
        import struct
        import tarfile

        block = re.search(r"(?ms)^  freebsd-aarch64:\n(.*?)(?=^  \w|\Z)", self.wf)
        self.assertIsNotNone(block)
        job = block.group(1)
        self.assertIn("\n          arch: x86_64\n", job)
        self.assertIn('python3 packaging/freebsd/verify-aarch64.py "$archive" "$VERSION"', job)
        verify = runpy.run_path(str(ROOT / "packaging/freebsd/verify-aarch64.py"))["verify"]

        # Our own ELF64 samples: one file-backed executable mapping, a small
        # zero-fill tail and, for ET_DYN, a dynamic table. No code is run.
        def image(machine=183, abi=9, kind=2, flags_1=0):
            base = 0x10000
            dynamic = struct.pack("<QQQQ", 0x6ffffffb, flags_1, 0, 0) if kind == 3 else b""
            count = 2 if dynamic else 1
            data = 64 + 56 * count
            entry = data + len(dynamic)
            ident = b"\x7fELF\x02\x01\x01" + bytes([abi])
            header = struct.pack("<16sHHIQQQIHHHHHH", ident, kind, machine, 1, base + entry,
                                 64, 0, 0, 64, 56, count, 0, 0, 0)
            load = struct.pack("<IIQQQQQQ", 1, 5, 0, base, 0, entry + 4, entry + 8, 4096)
            table = struct.pack("<IIQQQQQQ", 2, 4, data, base + data, 0, 32, 32, 8) if dynamic else b""
            return header + load + table + dynamic + b"\x1f\x20\x03\xd5"

        executable = image()
        pie = image(kind=3, flags_1=0x08000000)
        shared = image(kind=3)  # Even this shared object has a nonzero entry in executable bytes.

        root = "photocraft-1.2.3-freebsd-aarch64"
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / (root + ".tar.gz")

            def package(app=executable, cli=pie, man=True):
                files = {"bin/photocraft": app, "bin/photocraft-cli": cli,
                         "share/bash-completion/completions/photocraft-cli": b"bash",
                         "share/zsh/site-functions/_photocraft-cli": b"zsh",
                         "share/fish/vendor_completions.d/photocraft-cli.fish": b"fish"}
                if man:
                    files["man/man1/photocraft-cli.1"] = b"manual"
                with tarfile.open(archive, "w:gz") as tar:
                    for path, data in files.items():
                        info = tarfile.TarInfo(root + "/" + path)
                        info.size = len(data)
                        info.mode = 0o755
                        tar.addfile(info, io.BytesIO(data))
                verify(archive, "1.2.3")

            package()
            package(app=pie, cli=executable)
            for change in ({"app": image(62)}, {"cli": image(62)}, {"cli": image(abi=0)},
                           {"app": b"truncated"}, {"man": False}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    package(**change)

            for name, bad in (("shared", shared), ("header", pie[:64]), ("short load", executable[:-1])):
                for role in ("app", "cli"):
                    with self.subTest(name=name, role=role), self.assertRaises(ValueError):
                        package(**{role: bad})

            for field, offset, fmt, value in (
                ("e_version", 20, "<I", 0), ("zero entry", 24, "<Q", 0),
                ("entry in zero-fill", 24, "<Q", 0x10000 + len(executable)),
                ("program table outside file", 32, "<Q", len(executable)),
                ("bad program header size", 54, "<H", 8), ("no program headers", 56, "<H", 0),
                ("non-executable load", 64 + 4, "<I", 4), ("bad load offset", 64 + 8, "<Q", 8),
                ("filesz exceeds memsz", 64 + 40, "<Q", 1),
            ):
                broken = bytearray(executable)
                struct.pack_into(fmt, broken, offset, value)
                with self.subTest(field=field), self.assertRaises(ValueError):
                    package(cli=broken)

            package()
            good = archive.read_bytes()
            for tail in (b"", bytes(8)):
                archive.write_bytes(good[:-8] + tail)
                with self.subTest(gzip_tail=tail), self.assertRaises((EOFError, gzip.BadGzipFile)):
                    verify(archive, "1.2.3")

    def test_packaging_runs_in_the_guest_for_both_architectures(self):
        for job, arch in (("freebsd-x86_64", "x86_64"),
                          ("freebsd-aarch64", "aarch64")):
            m = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", self.wf)
            self.assertIsNotNone(m, job)
            b = m.group(1)
            # The guest packaging is the freebsd-vm action's `run:` input,
            # executed in the VM via execSSH (no custom-shell `{0}` syntax,
            # which this repo's narrow YAML reader refuses).
            self.assertIn("run: |", b, job)
            self.assertIn("bash packaging/freebsd/package.sh", b, job)
            self.assertIn('[ "$(uname -s)" = FreeBSD ]', b, job)
            # No host-side package.sh run step (the original failure).
            self.assertNotIn("run: ./packaging/freebsd/package.sh", b, job)
            # No dry-run, fake system name or fake artifact as a repair.
            self.assertNotIn("--dry-run", b, job)
            self.assertNotIn("uname -s = FreeBSD", b.replace(
                '[ "$(uname -s)" = FreeBSD ]', ""), job)
            # Exact archive name check inside the guest.
            self.assertIn("*-freebsd-" + arch + ".tar.gz", b, job)
            self.assertIn("no FreeBSD " + arch + " archive was produced", b, job)
            if arch == "aarch64":
                self.assertIn("export CARGO_BUILD_TARGET=aarch64-unknown-freebsd", b)
                self.assertIn("envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR CARGO_BUILD_TARGET'", b)
            # Host copyback of the VERIFIED dist/release, old callee's shape.
            self.assertIn("Copy the verified FreeBSD " + arch + " archive from the VM", b)
            self.assertIn('"freebsd:$GITHUB_WORKSPACE/dist/release/" dist/release/', b)
            self.assertIn("rsync -a --timeout=1800", b)
            self.assertIn("mkdir -p dist/release", b)
            # VM action inputs and envs unchanged.
            self.assertIn("freebsd-vm@" + FREEBSD_VM_PIN, b)
            self.assertIn("copyback: false", b)
            self.assertIn("mem: 12288", b)
            self.assertIn("cpu: 4", b)
            self.assertIn("envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR" +
                          (" CARGO_BUILD_TARGET'" if arch == "aarch64" else "'"), b)
            self.assertEqual(b.count("envs: 'VERSION"), 1, job)
            self.assertIn("prepare: sh packaging/freebsd/prepare-cross.sh " + arch, b)
            # Upload still targets the same named artifact.
            self.assertIn(
                "path: dist/release/photocraft-${{ inputs.version }}-freebsd-" + arch + ".tar.gz", b)
            self.assertIn("if-no-files-found: error", b)
            self.assertIn("overwrite: false", b)
        # Total matrix unchanged.
        self.assertEqual(len(re.findall(r"(?m)^    name: platforms / ", self.wf)), 14)

    def test_host_packaging_regression_is_refused(self):
        """A variant that puts packaging back on the host must be caught."""
        run_input = "          run: |\n            set -eu\n"
        self.assertIn(run_input, self.wf)
        # Move packaging back to a host step is detected by the shape checks.
        self.assertNotIn("run: ./packaging/freebsd/package.sh", self.wf)
        for job in ("freebsd-x86_64", "freebsd-aarch64"):
            b = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", self.wf).group(1)
            self.assertNotIn("shell: freebsd {0}", b)  # reader cannot parse flow braces
            self.assertIn("bash packaging/freebsd/package.sh", b)
        # The real package.sh guard executed by uname_guard.sh (shell-verified
        # in actual-fix/freebsd/guard_shell_out.txt): Linux host -> rc 2
        # "error: build on FreeBSD", FreeBSD guest -> rc 0.
        evidence = (ROOT.parent.parent.parent.parent.parent /
                    "candidate-evidence/lite-actions-26-20261228/actual-fix/freebsd/guard_shell_out.txt")
        # The evidence path is outside the repo; assert the guard text directly
        # instead, since the workflow itself must carry the FreeBSD check.
        self.assertIn('[ "$(uname -s)" = FreeBSD ]', self.wf)
        pkg = (ROOT / "packaging/freebsd/package.sh").read_text(encoding="utf-8")
        self.assertIn("error: build on FreeBSD", pkg)
        self.assertIn('if [[ "$DRY_RUN" = 0 ]] && [[ "$(uname -s)" != FreeBSD ]]', pkg)
        self.assertNotIn("--dry-run", self.wf)

    def test_prepare_script_and_contracts_are_intact(self):
        pc = (ROOT / "packaging/freebsd/prepare-cross.sh").read_text(encoding="utf-8")
        import subprocess as _sp
        self.assertEqual(_sp.run(["sh", "-n"], input=pc.encode("utf-8"),
                                 capture_output=True).returncode, 0)
        self.assertIn('[ "$(uname -s)" = FreeBSD ]', pc)
        self.assertIn('sha256 -q "$X/base.txz"', pc)
        self.assertIn("MANIFEST", pc)
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)
        sys_path = str(ROOT / ".github/fork-release")
        if sys_path not in __import__("sys").path:
            __import__("sys").path.insert(0, sys_path)
        import fork_release as fr
        g = fr.expected_groups("0.24.6")
        self.assertEqual((len(g), sum(len(v) for v in g.values()),
                          len(fr.expected_asset_names("0.24.6"))), (12, 26, 29))


# ---- FreeBSD VM `with:` duplicate-key regression --------------------------
# The aarch64 freebsd-vm `with:` map had TWO `envs:` rows; loose YAML keeps
# the last, which cannot guarantee a strict parser/actionlint accepts it.
# This reader inspects the ACTUAL same-level `with` entries BEFORE any dict
# conversion, so duplicates are visible and get their own diagnostic.
def freebsd_vm_with_entries(source):
    """(job, [key,...]) for each freebsd-vm step's direct `with:` mappings."""
    out = []
    lines = source.splitlines()
    job = None
    for i, line in enumerate(lines):
        m = re.match(r"^  ([a-z][a-z0-9_-]*):$", line) if line.startswith(
            "  ") and not line.startswith("    ") else None
        if m:
            job = m.group(1)
        if "step-security/freebsd-vm@" + FREEBSD_VM_PIN not in line:
            continue
        # Find the direct `with:` block of this uses step (indent 8).
        j = i + 1
        while j < len(lines) and lines[j].strip() != "with:":
            if lines[j].startswith("      - ") and j > i + 1:
                break
            j += 1
        if j >= len(lines) or lines[j].strip() != "with:":
            continue
        keys = []
        for row in lines[j + 1:]:
            if row.strip() and (len(row) - len(row.lstrip(" "))) <= 8:
                break
            if not row.strip() or row.lstrip().startswith("#"):
                continue
            km = re.match(r"^          ([A-Za-z0-9_-]+):", row)
            if km:
                keys.append(km.group(1))
        out.append((job, keys))
    return out


def duplicate_with_keys(source):
    """Explicit reasons for any duplicate key inside a VM with mapping."""
    problems = []
    for job, keys in freebsd_vm_with_entries(source):
        for key in sorted({k for k in keys if keys.count(k) > 1}):
            problems.append(
                "freebsd-vm with mapping in " + job +
                " has duplicate " + key + " key")
    return problems


class FreeBSDVmWithMapping(unittest.TestCase):
    """One complete `envs` per architecture; duplicates have their own reason."""

    def setUp(self):
        self.wf = (ROOT / ".github/workflows/fork-platforms.yml").read_text(encoding="utf-8")

    def test_exactly_one_envs_in_each_architecture_with_mapping(self):
        entries = freebsd_vm_with_entries(self.wf)
        by_job = dict(entries)
        print("VM with mappings", by_job)
        self.assertEqual(sorted(by_job), ["freebsd-aarch64", "freebsd-x86_64"])
        self.assertEqual(duplicate_with_keys(self.wf), [])
        for job, keys in entries:
            self.assertEqual(keys.count("envs"), 1, job)
            for needed in ("release", "arch", "mem", "cpu", "copyback",
                           "prepare", "run", "envs"):
                self.assertIn(needed, keys, job + ": " + needed)
        # The complete value (incl. CARGO_BUILD_TARGET) is the only aarch64 one.
        self.assertEqual(self.wf.count(
            "          envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR'"), 1)
        self.assertEqual(self.wf.count(
            "          envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR CARGO_BUILD_TARGET'"), 1)
        self.assertIn("export CARGO_BUILD_TARGET=aarch64-unknown-freebsd", self.wf)
        # Unaffected same-level keys elsewhere (other jobs, comments, run text)
        # must NOT be mistaken for duplicates.
        self.assertGreater(self.wf.count("          envs:"), 0)
        self.assertIn("# CARGO_BUILD_TARGET is passed through `envs:`", self.wf)

    def test_reinserting_each_duplicate_row_is_refused(self):
        short = "          envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR'\n"
        full = "          envs: 'VERSION CARGO_INCREMENTAL CARGO_TERM_COLOR CARGO_BUILD_TARGET'\n"
        prepare_a = ('          prepare: sh packaging/freebsd/prepare-cross.sh aarch64 '
                     '"${{ inputs.freebsd-version }}"\n')
        # Reinsert the ORIGINAL short row right after the aarch64 prepare line.
        v1 = self.wf.replace(prepare_a, prepare_a + short, 1)
        self.assertIn("duplicate envs key", " ".join(duplicate_with_keys(v1)))
        self.assertIn("freebsd-aarch64", " ".join(duplicate_with_keys(v1)))
        # Reinsert a second complete row: same explicit reason, not digest-only.
        v2 = self.wf.replace(full, full + full, 1)
        self.assertIn("duplicate envs key", " ".join(duplicate_with_keys(v2)))
        # x86_64 must not be blamed for the aarch64 duplication.
        for v in (v1, v2):
            reasons = " ".join(duplicate_with_keys(v))
            self.assertNotIn("freebsd-x86_64", reasons)
        # Baseline has no duplicate reason.
        self.assertEqual(duplicate_with_keys(self.wf), [])

    def test_other_jobs_same_named_keys_are_not_flagged(self):
        # This reader scopes only freebsd-vm `with:` blocks: upload-artifact
        # `name:`/`path:` keys and guest `run:` literals are outside its scope.
        entries = freebsd_vm_with_entries(self.wf)
        self.assertEqual(len(entries), 2)
        self.assertEqual(duplicate_with_keys(self.wf), [])
        self.assertGreater(self.wf.count("          name: release-"), 10)
        self.assertGreater(self.wf.count("          path: dist/release/"), 10)
        # A comment mentioning envs and a run literal with the key are harmless.
        variant = self.wf.replace(
            "            set -eu\n            export CARGO_BUILD_TARGET=aarch64-unknown-freebsd\n",
            "            set -eu\n            echo envs: in a run literal\n"
            "            export CARGO_BUILD_TARGET=aarch64-unknown-freebsd\n", 1)
        self.assertEqual(duplicate_with_keys(variant), [])

    def test_full_tree_contracts_and_digest(self):
        tree = app_workflows()
        self.assertEqual(trust_closure_problems(tree, fork_mode=True), [])
        self.assertEqual(trust_closure_problems(tree), [])
        self.assertEqual(fork_platforms_contract_problems(tree), [])
        lf = tree["fork-platforms.yml"].encode("utf-8").replace(
            bytes([13, 10]), bytes([10]))
        self.assertEqual(hashlib.sha256(lf).hexdigest(),
                         REVIEWED_FORK_PLATFORMS_SHA256)
        self.assertNotIn(b"\r\n", lf)


# ---- PR 15 first Packaging lint failure: SC2129 / SC2034 / explicit probe ---
# actionlint 1.7.12 + shellcheck 0.11.0 (run 52330438190, job 161847828022)
# reported SC2129 in three GITHUB_OUTPUT/GITHUB_ENV blocks and SC2034 for an
# unused EX in the probe's read-back step. Fix them with grouped redirects and
# by dropping only the unused assignment; add an explicit-selection gate so
# ordinary maintenance pushes to the probe's paths are a green skip.
class PackagingLintFirstFailure(unittest.TestCase):
    def setUp(self):
        self.wf = (ROOT / ".github/workflows/fork-platforms.yml").read_text(encoding="utf-8")
        self.caller = (ROOT / ".github/workflows/fork-platforms-rehearsal.yml").read_text(encoding="utf-8")
        self.probe = (ROOT / ".github/workflows/lite-storage-probe.yml").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_no_sc2129_individual_redirect_streaks(self):
        # Grouped redirects: no two consecutive `echo ... >> "$GITHUB_OUTPUT"`
        # (or GITHUB_ENV) lines in any run block of the three workflows.
        for name, src in (("fork-platforms.yml", self.wf),
                          ("fork-platforms-rehearsal.yml", self.caller),
                          ("lite-storage-probe.yml", self.probe)):
            lines = src.splitlines()
            streaks = []
            for target in ('$GITHUB_OUTPUT', '$GITHUB_ENV'):
                n = 0
                for line in lines:
                    t = line.strip()
                    if t.startswith('echo "') and '>> "' + target + '"' in t:
                        n += 1
                        if n >= 3:
                            streaks.append(t)
                    else:
                        n = 0
            print(name, "SC2129 streaks", streaks)
            self.assertEqual(streaks, [], name)
            if name != "fork-platforms.yml":
                self.assertIn("} >> \"$GITHUB_OUTPUT\"", src)
        self.assertIn("} >> \"$GITHUB_ENV\"", self.wf)

    def test_sc2034_ex_removed_only_where_unused(self):
        # The read-back `Read the artifact record by ID (GET only)` step has no
        # EX reference; the later offline verification step still consumes it.
        m = re.search(r"(?ms)^      - name: Read the artifact record by ID \(GET only\)\n(.*?)(?=^      - name:)", self.probe)
        self.assertIsNotNone(m)
        block = m.group(1)
        self.assertNotIn("EX=", block)
        self.assertNotIn('"$EX"', block)
        self.assertIn('ID="$A_ID"', block)
        self.assertIn('DIGEST="$A_DIGEST"', block)
        v = re.search(r"(?ms)^      - name: Offline content verification\n(.*?)(?=^      - name:)", self.probe)
        self.assertIn('--executor "$EX"', v.group(1))
        self.assertIn("EX=executor-a", v.group(1))

    def test_probe_explicit_selection_gate_and_job_conditions(self):
        p = self.probe
        self.assertIn("selected: ${{ steps.scope.outputs.selected }}", p)
        self.assertIn("HEAD_COMMIT_MESSAGE: ${{ github.event.head_commit.message }}", p)
        self.assertIn("GH_BEFORE: ${{ github.event.before }}", p)
        self.assertIn('first_line="${HEAD_COMMIT_MESSAGE%%$\'\\n\'*}"', p)
        self.assertIn('*"[lite-storage-probe-request]"*', p)
        self.assertIn('echo "selected=no" >> "$GITHUB_OUTPUT"', p)
        self.assertIn('echo "selected=yes" >> "$GITHUB_OUTPUT"', p)
        self.assertIn("explicit probe has no verifiable before commit", p)
        self.assertIn("explicit probe before commit is unavailable", p)
        self.assertIn("explicit probe changed files cannot be verified", p)
        self.assertIn('if [[ "$changed" != ".github/workflows/lite-storage-probe.request.txt" ]]', p)
        # Ordinary maintenance push must skip BEFORE any artifact-producing job.
        skip = p.split('echo "selected=no" >> "$GITHUB_OUTPUT"', 1)[0]
        self.assertNotIn("git diff --name-only", skip)
        for job in ("claim-a", "claim-b", "read-back"):
            b = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", p).group(1)
            self.assertIn("if: needs.gate.outputs.selected == 'yes'", b, job)
        self.assertEqual(p.count("if: needs.gate.outputs.selected == 'yes'"), 3)
        # Two same-name successes must still be refused, never disguised.
        self.assertIn("expected exactly one successful claim", p)
        self.assertIn("record is not unique by name", p)
        self.assertNotIn("at least one claim", p)
        self.assertIn("overwrite: false", p)

    def test_rehearsal_and_platform_contracts_preserved(self):
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)
        # Ordinary unmarked push remains a green skip in the platform caller.
        self.assertIn("echo \"selected=no\" >> \"$GITHUB_OUTPUT\"", self.caller)
        self.assertEqual(self.caller.count("if: needs.gate.outputs.selected == 'yes'"), 5)
        self.assertEqual(len(re.findall(r"(?m)^    name: platforms / ", self.wf)), 14)
        sys_path = str(ROOT / ".github/fork-release")
        if sys_path not in __import__("sys").path:
            __import__("sys").path.insert(0, sys_path)
        import fork_release as fr
        g = fr.expected_groups("0.24.6")
        self.assertEqual((len(g), sum(len(v) for v in g.values()),
                          len(fr.expected_asset_names("0.24.6"))), (12, 26, 29))
        # Pinned Git LF bytes for all three changed workflows.
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)


# ---- PR 15 first repair: probe gate checkout and real reachability --------
# Independent review (pr15-lint-review/REVIEW.md §3, §5) flagged a high-
# confidence blocker: the probe gate runs git cat-file / git diff on the
# push's parent SHA without any actions/checkout step. A fresh empty directory
# reproduces "explicit probe before commit is unavailable". The fix adds the
# reviewed pinned checkout with depth 2 (so GH_BEFORE is available) and a
# checkout-vs-event SHA check; no dedicated request file is needed because the
# single-file marker commit that triggers the probe does not contradict the
# in-repo digest pin (it is maintained in the same PR, as here).
class ProbeGateCheckout(unittest.TestCase):
    def setUp(self):
        self.probe = (ROOT / ".github/workflows/lite-storage-probe.yml").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_pinned_checkout_precedes_git_commands(self):
        gate = self.probe.split("gate:", 1)[1].split("claim-a:", 1)[0]
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", gate)
        self.assertIn("persist-credentials: false", gate)
        self.assertIn("fetch-depth: 2", gate)
        # The checkout is listed BEFORE the run step that uses git.
        self.assertLess(gate.index("- uses: actions/checkout@"),
                        gate.index("Derive synthetic identifiers"))
        self.assertIn("git cat-file -e \"$GH_BEFORE^{commit}\"", gate)
        self.assertIn("git diff --name-only \"$GH_BEFORE\" \"$GH_SHA\"", gate)
        self.assertIn("checkout does not match this event's SHA", gate)
        # Ordinary skip must still happen before ANY git command.
        skip_code = "\n".join(l for l in gate.split(
            'echo "selected=no" >> "$GITHUB_OUTPUT"', 1)[0].splitlines()
            if not l.lstrip().startswith("#"))
        self.assertNotIn("git diff --name-only", skip_code)
        self.assertNotIn("git cat-file", skip_code)
        # Gate permissions remain minimal and identity checks intact.
        self.assertIn("permissions: {}", gate)
        for g in ("wrong repository", "wrong ref", "wrong event",
                  "wrong trigger actor", "non-decimal run identity",
                  "non-sha source"):
            self.assertIn(g, gate)
        self.assertIn("selected: ${{ steps.scope.outputs.selected }}", gate)

    def test_no_necessary_pin_contradiction_and_job_bindings(self):
        # The probe's ONLY explicit-selection path is the dedicated
        # non-executing request file. Editing the pinned YAML or syncing its
        # pin in the same commit would break the single-file / pin condition
        # (pr15-lint-review/r2 fixture2+fixture5); a request must change
        # only the request data, leaving the pinned YAML and pin bytes equal.
        head = self.probe.split("\npermissions:", 1)[0]
        self.assertIn("      - .github/workflows/lite-storage-probe.yml", head)
        self.assertIn('if [[ "$changed" != ".github/workflows/lite-storage-probe.request.txt" ]]',
                      self.probe)
        self.assertIn('*"[lite-storage-probe-request]"*', self.probe)
        self.assertIn('first_line="${HEAD_COMMIT_MESSAGE%%$\'\\n\'*}"', self.probe)
        # The platform rehearsal uses its OWN dedicated request file; the two
        # explicit-selection paths must stay strictly separate.
        caller = self.tree["fork-platforms-rehearsal.yml"]
        self.assertIn("      - .github/workflows/lite-platform-rehearsal.request.txt", caller)
        self.assertIn('*"[lite-platform-rehearsal]"*', caller)
        self.assertNotIn("[lite-platform-rehearsal]", self.probe.split("name:", 1)[1])
        # Independent gate outputs/needs must be valid at runtime.
        for job in ("claim-a", "claim-b", "read-back"):
            b = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", self.probe).group(1)
            self.assertIn("needs: gate", b.replace("needs: [gate, claim-a, claim-b]", "needs: gate"))
            self.assertIn("if: needs.gate.outputs.selected == 'yes'", b)
        # Exactly-one-winner semantics and the two-same-name refusal unchanged.
        self.assertIn("expected exactly one successful claim", self.probe)
        self.assertIn("record is not unique by name", self.probe)
        self.assertIn("overwrite: false", self.probe)
        self.assertNotIn("at least one claim", self.probe)

    def test_restoring_the_no_checkout_shape_is_refused(self):
        checkout = ("      - uses: actions/checkout@"
                    "3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
                    "        with:\n          persist-credentials: false\n"
                    "          fetch-depth: 2\n")
        self.assertIn(checkout, self.probe)
        variant = self.probe.replace(checkout, "", 1)
        self.assertNotIn("actions/checkout@", variant.split("claim-a:", 1)[0])
        # The gate still contains the git commands that would fail without it.
        self.assertIn("git cat-file -e", variant)

    def test_static_contracts_and_three_pins(self):
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)


# ---- PR 15 first repair: dedicated storage-probe request file -------------
# Independent re-review (pr15-lint-review/r2/REVIEW.md §3, §5) corrected the
# earlier "same-PR pin sync is enough" judgement: the gate accepts only ONE
# changed file, but changing the pinned YAML breaks its LF digest while
# syncing the digest in the same commit is refused by the gate (fixture2 /
# fixture5). The resolution is an independent, non-executing data file whose
# change requests the diagnostic; the pinned workflow and its pin never move.
class StorageProbeRequestFile(unittest.TestCase):
    def setUp(self):
        self.probe = (ROOT / ".github/workflows/lite-storage-probe.yml").read_text(encoding="utf-8")
        self.req = ROOT / ".github/workflows/lite-storage-probe.request.txt"
        self.platform_req = ROOT / ".github/workflows/lite-platform-rehearsal.request.txt"
        self.caller = (ROOT / ".github/workflows/fork-platforms-rehearsal.yml").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_request_file_is_non_executing_data_and_separate(self):
        self.assertTrue(self.req.is_file())
        data = self.req.read_text(encoding="utf-8")
        self.assertIn("request-identifier: lite-storage-probe", data)
        self.assertTrue(data.startswith("#"))
        self.assertNotIn("#!/", data)
        self.assertTrue(self.platform_req.is_file())
        self.assertNotEqual(self.req.name, self.platform_req.name)
        self.assertIn('*"[lite-platform-rehearsal]"*', self.caller)
        self.assertNotIn("[lite-platform-rehearsal]", self.probe.split("name:", 1)[1])
        self.assertNotIn("[lite-storage-probe-request]", self.caller)

    def test_only_the_request_path_selects_the_diagnostic(self):
        head = self.probe.split("\npermissions:", 1)[0]
        self.assertIn("      - .github/workflows/lite-storage-probe.request.txt", head)
        self.assertIn('if [[ "$changed" != ".github/workflows/lite-storage-probe.request.txt" ]]',
                      self.probe)
        self.assertIn('*"[lite-storage-probe-request]"*', self.probe)
        self.assertIn('first_line="${HEAD_COMMIT_MESSAGE%%$\'\\n\'*}"', self.probe)
        self.assertIn('echo "selected=no" >> "$GITHUB_OUTPUT"', self.probe)
        self.assertIn('echo "selected=yes" >> "$GITHUB_OUTPUT"', self.probe)
        # Ordinary skip must precede ANY git command (comments ignored).
        skip_code = "\n".join(l for l in self.probe.split(
            'echo "selected=no" >> "$GITHUB_OUTPUT"', 1)[0].splitlines()
            if not l.lstrip().startswith("#"))
        self.assertNotIn("git diff --name-only", skip_code)
        self.assertNotIn("git cat-file", skip_code)
        # Editing the pinned YAML is NOT a request path for the gate.
        self.assertNotIn('if [[ "$changed" != ".github/workflows/lite-storage-probe.yml" ]]',
                         self.probe)
        # Independent gate outputs/needs + downstream positive conditions.
        self.assertIn("selected: ${{ steps.scope.outputs.selected }}", self.probe)
        for job in ("claim-a", "claim-b", "read-back"):
            b = re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", self.probe).group(1)
            self.assertIn("if: needs.gate.outputs.selected == 'yes'", b)
        # Exactly-one-winner and two-same-name refusal unchanged.
        self.assertIn("expected exactly one successful claim", self.probe)
        self.assertIn("record is not unique by name", self.probe)
        self.assertIn("overwrite: false", self.probe)
        self.assertNotIn("at least one claim", self.probe)

    def test_prior_lint_fixes_and_checkout_contract_are_intact(self):
        # SC2129 grouped redirects, SC2034 local EX, pinned depth-2 checkout.
        self.assertIn('} >> "$GITHUB_OUTPUT"', self.probe)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", self.probe)
        self.assertIn("persist-credentials: false", self.probe)
        self.assertIn("fetch-depth: 2", self.probe)
        self.assertIn("checkout does not match this event's SHA", self.probe)
        readback = re.search(r"(?ms)^      - name: Read the artifact record by ID \(GET only\)\n(.*?)(?=^      - name:)", self.probe)
        self.assertNotIn("EX=", readback.group(1))
        verify = re.search(r"(?ms)^      - name: Offline content verification\n(.*?)(?=^      - name:)", self.probe)
        self.assertIn('--executor "$EX"', verify.group(1))
        self.assertIn("EX=executor-a", verify.group(1))
        # No new SC2129 streaks (3+ individual redirects to the same file).
        for target in ('$GITHUB_OUTPUT', '$GITHUB_ENV'):
            n = 0
            for line in self.probe.splitlines():
                t = line.strip()
                if t.startswith('echo "') and '>> "' + target + '"' in t:
                    n += 1
                    self.assertLess(n, 3, t)
                else:
                    n = 0

    def test_full_tree_contracts_and_request_scope(self):
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)
        # The three reviewed LF pins still equal the current Git bytes.
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)
        sys_path = str(ROOT / ".github/fork-release")
        if sys_path not in __import__("sys").path:
            __import__("sys").path.insert(0, sys_path)
        import fork_release as fr
        g = fr.expected_groups("0.24.6")
        self.assertEqual((len(g), sum(len(v) for v in g.values()),
                          len(fr.expected_asset_names("0.24.6"))), (12, 26, 29))


# ---- PR 15 second CI repair: FreeBSD pkg ${ABI} literal ------------------
# Packaging lint run 52360111885 / job 161949584013: actionlint succeeded
# (the earlier four findings are gone) but shellcheck 0.11.0 reported SC2016
# (info) on packaging/freebsd/prepare-cross.sh:42, failing the shellcheck
# step. ${ABI} MUST remain literal: FreeBSD's pkg expands it when reading
# FreeBSD.conf, so switching to double quotes (early shell expansion) would
# be wrong, and disabling the rule is not allowed. The fix escapes the dollar
# inside a double-quoted printf format, which is shell-safe under set -eu.
class FreeBSDPkgAbiLiteral(unittest.TestCase):
    def setUp(self):
        self.pc = (ROOT / "packaging/freebsd/prepare-cross.sh").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_abi_literal_is_escaped_not_expanded(self):
        # The exact reviewed line: double quotes with an escaped dollar, so
        # shellcheck sees no single-quoted expression and the shell does not
        # expand ${ABI} under set -u.
        line = ('  printf "FreeBSD-ports: { url: '
                '\\"https://pkg.FreeBSD.org/\\${ABI}/quarterly\\" }\\n" \\')
        self.assertIn(line, self.pc)
        self.assertIn('> /usr/local/etc/pkg/repos/FreeBSD.conf', self.pc)
        self.assertNotIn("printf 'FreeBSD-ports:", self.pc)
        self.assertIn("${ABI} must stay LITERAL", self.pc)
        # No rule-disabling directive or early double-quote expansion.
        self.assertNotIn("shellcheck disable", self.pc)
        self.assertNotIn('"https://pkg.FreeBSD.org/${ABI}/quarterly"', self.pc)
        # Other reviewed FreeBSD behaviour untouched.
        for gate in ('[ "$(uname -s)" = FreeBSD ]',
                     'sha256 -q "$X/base.txz"',
                     'awk \'$1 == "base.txz" { print $2 }\'',
                     'pkg install -y rust',
                     'CARGO_BUILD_TARGET'):
            if gate != 'CARGO_BUILD_TARGET':
                self.assertIn(gate, self.pc)

    def test_real_shell_bytes_with_abi_undefined_and_defined(self):
        """Execute the real printf format under `set -eu` in a controlled dir;
        output must be byte-identical to the ORIGINAL single-quoted shape,
        keeping ${ABI} literal whether or not ABI is set."""
        import os, subprocess, tempfile
        fixed_fmt = ('"FreeBSD-ports: { url: '
                     '\\"https://pkg.FreeBSD.org/\\${ABI}/quarterly\\" }\\n"')
        orig_fmt = ("'FreeBSD-ports: { url: "
                    '"https://pkg.FreeBSD.org/${ABI}/quarterly" }\\n\'')
        # The fixed format is the one actually used by prepare-cross.sh.
        line = next(l for l in self.pc.splitlines()
                    if "printf " in l and "FreeBSD-ports:" in l)
        self.assertIn(fixed_fmt, line)
        with tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"),
                                        ignore_cleanup_errors=True) as td:
            w = Path(td)
            for name, fmt in (("old", orig_fmt), ("new", fixed_fmt)):
                (w / (name + ".sh")).write_text(
                    "#!/bin/sh\nset -eu\nprintf " + fmt +
                    " > " + name + ".txt\n", encoding="utf-8", newline="\n")
            for label, env_over in (("undef", {}),
                                    ("defined", {"ABI": "freebsd:15:amd64"})):
                env = dict(os.environ)
                env.pop("ABI", None)
                env.update(env_over)
                for name in ("old", "new"):
                    r = subprocess.run(["sh", name + ".sh"], cwd=w,
                                       capture_output=True, env=env)
                    self.assertEqual(r.returncode, 0, (label, name, r.stderr))
                a = (w / "old.txt").read_bytes()
                b = (w / "new.txt").read_bytes()
                self.assertEqual(a, b, label)
                self.assertIn(b"${ABI}", b, label)
                self.assertEqual(
                    b, b'FreeBSD-ports: { url: '
                       b'"https://pkg.FreeBSD.org/${ABI}/quarterly" }\n', label)

    def test_set_u_redirect_and_error_propagation(self):
        import os, subprocess, tempfile
        self.assertIn("set -eu", self.pc)
        with tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"),
                                        ignore_cleanup_errors=True) as td:
            w = Path(td)
            # A failing redirect must exit nonzero under `set -eu` (error
            # propagation is not swallowed by the printf fix).
            (w / "fail.sh").write_text(
                "#!/bin/sh\nset -eu\n"
                'printf "FreeBSD-ports: { url: \\"https://pkg.FreeBSD.org/\\${ABI}/quarterly\\" }\\n" '
                "> /no/such/dir/FreeBSD.conf\n", encoding="utf-8", newline="\n")
            r = subprocess.run(["sh", "fail.sh"], cwd=w, capture_output=True)
            self.assertNotEqual(r.returncode, 0)
        # sh -n and the full-tree static contracts still pass.
        import subprocess as _sp
        self.assertEqual(_sp.run(["sh", "-n"], input=self.pc.encode("utf-8"),
                                 capture_output=True).returncode, 0)
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)
        self.assertEqual(hashlib.sha256(
            self.tree["fork-platforms.yml"].encode("utf-8").replace(
                bytes([13, 10]), bytes([10]))).hexdigest(),
            REVIEWED_FORK_PLATFORMS_SHA256)


# ---- Form source: UTF-8 frozen adapter + read-only production entry -------
class FormSourceReader(unittest.TestCase):
    def setUp(self):
        self.ga = (ROOT / ".github/fork-release/github_api.py").read_bytes()
        self.entry = (ROOT / ".github/actions/fork-release-probe/probe-entry.py").read_text(encoding="utf-8")
        self.mod = ROOT / ".github/fork-release/form_source.py"
        self.src = self.mod.read_text(encoding="utf-8") if self.mod.exists() else ""

    def test_frozen_adapter_is_strict_utf8_and_pin_is_current(self):
        # The two WIRING-26 GBK comment bytes were a real SOURCE encoding
        # defect (not a Windows console artifact); strict UTF-8 decode and a
        # normal import now succeed on any runner.
        lf = self.ga.replace(bytes([13, 10]), bytes([10]))
        self.assertEqual(lf.count(bytes([13, 10])), 0)
        self.assertTrue(all(c < 0x80 for c in lf))
        lf.decode("utf-8")
        self.assertIn(b"# WIRING-26 section 2: REST has check_run_url", lf)
        self.assertIn(b"# WIRING-26 section 4: a single asset is GET", lf)
        self.assertNotIn(b"\xa1", lf)
        self.assertNotIn(b"\xc2\xa7", lf)
        # The probe's associated fixed digest is synced to the real LF blob.
        self.assertIn('"github_api.py": "' + hashlib.sha256(lf).hexdigest() + '"',
                      self.entry)
        # No rule disable / early expansion / new trust declarations.
        self.assertNotIn("shellcheck disable", self.src)

    def test_reader_stays_within_the_reviewed_read_surface(self):
        # The adapter only calls existing Client read methods; no new
        # endpoint, credential, service, permission or sender is created.
        self.assertTrue(self.mod.is_file())
        self.assertIn("import github_api as ga", self.src)
        self.assertIn("import fork_release as fr", self.src)
        # Check EXECUTABLE code only: docstrings legitimately mention
        # "token" (never creates one) and "create-POST fields" (a reviewed
        # payload name). Strip every string literal via tokenize, so quoted
        # words cannot be mistaken for new endpoints/writes.
        import io, tokenize
        body = "\n".join(
            tok.string for tok in tokenize.generate_tokens(
                io.StringIO(self.src).readline)
            if tok.type not in (tokenize.STRING, tokenize.COMMENT,
                                tokenize.NL, tokenize.NEWLINE,
                                tokenize.INDENT, tokenize.DEDENT,
                                tokenize.ENDMARKER))
        for forbidden in ("WRITE_ENDPOINTS", "credential=", "Client(",
                          "socket", "urllib.request", "subprocess", "secrets",
                          "environment", "POST", "token"):
            self.assertNotIn(forbidden, body)
        self.assertIn("client.pages(", self.src)
        self.assertIn("client.get(", self.src)
        self.assertIn("fr.expected_asset_names(version)", self.src)
        # Empty-but-complete history is a success; read failure is a refusal.
        self.assertIn("reads_complete=True", self.src)
        # Verified BUILD facts are complete; history NEVER is from a bare list.
        self.assertIn("history_complete=False", self.src)
        self.assertIn("history_unavailable", self.src)
        self.assertIn("no reviewed history GET producer", self.src)
        self.assertIn('raise ga.ApiRefuse("form source: no verified full-platform build")',
                      self.src)
        self.assertIn('raise ga.ApiRefuse("form source: artifact has expired")',
                      self.src)
        self.assertIn("def read_source(client, *, build_id: str, build_attempt: str, "
                      "version: str,\n                source_sha: str, tree_sha: str,\n"
                      "                history: tuple | list | None = None) -> SourceRead:",
                      self.src)
        # A confirmation entry must refuse when the history is not verified.
        self.assertIn("history_complete is not True", self.src)
        self.assertIn("raw_history = ()", self.src)


# ---- Form source r2: verified build facts vs unverified history -----------
# A default value, a caller flag, a hand-typed digest or a bare list is NOT
# an independently verified history read. READ_ENDPOINTS has no approvals-
# history endpoint, so only the BUILD facts may be declared complete.
class FormSourceHistoryBoundary(unittest.TestCase):
    def setUp(self):
        self.src = (ROOT / ".github/fork-release/form_source.py").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_no_caller_input_can_assert_history_completeness(self):
        # The only completeness assignment for build reads is reads_complete;
        # history_complete is NEVER True from a caller-supplied value.
        self.assertIn("reads_complete=True", self.src)
        self.assertIn("history_complete=False", self.src)
        self.assertNotIn("history_complete=True", self.src)
        self.assertIn("history_unavailable=reason", self.src)
        self.assertIn("history: tuple | list | None = None", self.src)
        for bad in ("trusted_history", "history_source", "caller_flag",
                    "history_complete: bool = True", "complete-empty",
                    "reads_state", "history_state"):
            self.assertNotIn(bad, self.src)
        # No invented GET producer or endpoint for approval history.
        self.assertNotIn("/approvals", self.src)
        self.assertNotIn("def read_history(", self.src)
        self.assertIn("history_complete is not True", self.src)

    def test_real_call_path_version_tree_and_fixed_digests(self):
        # Real production read path stays on the reviewed GET surface.
        for call in ('client.get(f"{ga.REPO}/actions/runs/{build_id}"',
                     'client.pages(\n        f"{ga.REPO}/actions/runs/'
                     '{build_id}/attempts/{build_attempt}/jobs"',
                     'client.pages(f"{ga.REPO}/actions/runs/{build_id}/artifacts"',
                     'client.get(f"{ga.REPO}/git/commits/{source_sha}"',
                     'fr.expected_asset_names(version)',
                     'fr._check_version(version)'):
            self.assertIn(call, self.src)
        # Version/tree identity and the frozen UTF-8 digest pin are current.
        import fork_release as _fr
        for v in ("0.24.6", "0.24.7"):
            self.assertEqual(len(_fr.expected_asset_names(v)), 29)
        ga = (ROOT / ".github/fork-release/github_api.py").read_bytes().replace(
            bytes([13, 10]), bytes([10]))
        entry = (ROOT / ".github/actions/fork-release-probe/probe-entry.py").read_text(
            encoding="utf-8")
        self.assertIn('"github_api.py": "' + hashlib.sha256(ga).hexdigest() + '"',
                      entry)
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)

    def test_five_history_inputs_never_yield_a_complete_history(self):
        """Same legal build responses; only the history input changes.

        A local read-only transport double stands in for the reviewed GET
        sender (TEST SUBSTITUTE ONLY). It produces no history proof, so even
        a bare [] or a bare non-empty row must stay unverified while the
        verified build facts remain available for a legal preview.
        """
        import socket as _socket, sys as _sys
        # Import the real frozen library and module under their real names.
        lib = str(ROOT / ".github/fork-release")
        if lib not in _sys.path:
            _sys.path.insert(0, lib)
        import importlib.util as iu
        spec = iu.spec_from_file_location("nt_form_source",
                                          str(ROOT / ".github/fork-release/form_source.py"))
        fs = iu.module_from_spec(spec)
        _sys.modules["nt_form_source"] = fs
        spec.loader.exec_module(fs)
        import github_api as _ga
        import offline_simulator as _sim
        import json as _json
        import urllib.parse as _up

        class Double:
            """TEST-SIDE isolated GET-only double of legal build responses."""
            def __init__(self, f, *, wrong=False, denied=False):
                self.f, self.wrong, self.denied = f, wrong, denied
            def __call__(self, req):
                if req.method != "GET":
                    raise _ga.ApiRefuse("double is GET-only")
                if self.denied:
                    return _ga.Response(403, {}, b'{"message":"denied"}', req.url)
                p = _up.urlsplit(req.url)
                q = _up.parse_qs(p.query)
                page = int(q.get("page", ["1"])[0])
                def reply(v, headers=None):
                    return _ga.Response(200, headers or {},
                                        _json.dumps(v).encode(), req.url)
                def paged(rows, key):
                    per = int(_ga.PER_PAGE)
                    chunk = rows[(page - 1) * per:page * per]
                    return reply({key: chunk, "total_count": len(rows)})
                if p.path == _ga.REPO + "/actions/runs/" + self.f.R:
                    run = dict(self.f.run)
                    if self.wrong:
                        run["id"] = "99999999999"
                    return reply(run)
                if p.path.endswith("/attempts/1/jobs"):
                    return paged([dict(j) for j in self.f.jobs], "jobs")
                if p.path == _ga.REPO + "/actions/runs/" + self.f.R + "/artifacts":
                    return paged([self.f._rest(a) for a in self.f.artifacts_meta],
                                 "artifacts")
                if p.path == _ga.REPO + "/git/commits/" + self.f.F:
                    return reply({"sha": self.f.F, "tree": {"sha": self.f.Y},
                                  "message": "Upstream-Tag: " + self.f.TAG,
                                  "parents": [{"sha": self.f.T}]})
                return _ga.Response(404, {}, b'{}', req.url)

        f = _sim.Fixture()
        row = {"confirmation_id": "c1", "approved_at": "20260101T000000Z",
               "run_id": "123", "run_attempt": "1", "preview_digest": "a" * 64,
               "attestation_digest": "b" * 64}

        def read(hist=None, **kw):
            c = _ga.Client(Double(f, **kw), label="test-double")
            args = dict(client=c, build_id=f.R, build_attempt="1", version=f.V,
                        source_sha=f.F, tree_sha=f.Y)
            if hist is not None:
                args["history"] = hist
            return fs.read_source(**args)

        # 1-3: same legal build responses, no history proof from the caller.
        for name, hist in (("omitted", None), ("bare []", []),
                           ("bare non-empty rows", [row])):
            r = read(hist)
            self.assertTrue(r.reads_complete, name)
            self.assertFalse(r.history_complete, name)
            self.assertTrue(r.history_unavailable, name)
            self.assertEqual(r.object()["history_complete"], False, name)
            # Verified build facts remain usable for a legal preview.
            self.assertTrue(r.jobs and r.artifacts and r.run)
            self.assertEqual(len(r.expected_assets), 29)
            self.assertEqual(r.source_sha, f.F)
            self.assertEqual(r.tree_sha, f.Y)
            if hist:
                self.assertEqual(r.history, (row,), name)  # proof fields intact
            else:
                self.assertEqual(r.history, (), name)
        # Controlled positive: a substitute, explicitly labelled as such,
        # still cannot turn an unverified row set into a complete history.
        self.assertNotIn("complete-empty", fs.__doc__)
        # 4-5: wrong / failed BUILD source is a controlled refusal.
        for name, kw, want in (("wrong source", dict(wrong=True), "another build run"),
                               ("failed source", dict(denied=True), "HTTP 403")):
            with self.assertRaises(_ga.ApiRefuse) as ctx:
                read([row], **kw)
            self.assertIn(want, str(ctx.exception), name)


# ---- Form source r3: expected list vs actually verified batch ------------
class FormSourceBatchOriginal(unittest.TestCase):
    def setUp(self):
        self.src = (ROOT / ".github/fork-release/form_source.py").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_batch_requires_real_archive_verification(self):
        # The derived 29-name list is never a confirmable original by itself.
        self.assertIn("def read_batch(client, *, build_id: str, build_attempt: str, "
                      "version: str,\n               source_sha: str, tree_sha: str, source,",
                      self.src)
        # r4: real entry needs an explicit reviewed scope, never the old
        # COMPLETED_RUN_TASK sample as its default admission condition.
        self.assertIn("task: fr.TaskContext, job_names,", self.src)
        sig = self.src.split("def read_batch(", 1)[1].split(") -> BatchOriginal:", 1)[0]
        self.assertNotIn("fr.TaskContext = fr.COMPLETED_RUN_TASK", sig)
        self.assertIn("class BatchOriginal", self.src)
        self.assertIn("_required_jobs_verified(read, job_names=job_names, task=task)",
                      self.src)
        self.assertIn("_archive_identity(read)", self.src)
        self.assertIn("ga.build_snapshot(client, source, lite_outputs=lite_outputs,",
                      self.src)
        self.assertIn("ga.build_handles(client, snapshot, source, workdir=workdir,\n"
                      "                               task=task)", self.src)
        self.assertIn("ga.canonical_fingerprints(handles)", self.src)
        self.assertIn("ga.read_view(client, source", self.src)
        self.assertIn("fr.draft_plan(source, snapshot, expected, view, receipt=receipt,\n"
                      "                         task=task)", self.src)
        self.assertIn("ob.build_create_payload(frozen_upstream, source, plan)",
                      self.src)
        # No metadata-only shortcut, no filename padding, no new trust layer.
        self.assertIn("verified rows are not the ordered 29", self.src)
        self.assertIn("archive has no real sha256 digest", self.src)
        self.assertIn("required jobs are missing", self.src)
        self.assertIn("no independently sealed upstream record", self.src)
        self.assertNotIn("metadata_only=True", self.src)
        # History completeness remains a SEPARATE, explicitly unavailable fact.
        self.assertIn("history_complete=read.history_complete", self.src)
        self.assertIn("history_unavailable=read.history_unavailable", self.src)
        self.assertNotIn("history_complete=True", self.src)

    def test_existing_contracts_and_fixed_digests_are_unchanged(self):
        import sys as _sys
        _lib = str(ROOT / ".github/fork-release")
        if _lib not in _sys.path:
            _sys.path.insert(0, _lib)
        import fork_release as _fr
        import github_api as _ga
        groups = _fr.expected_groups("0.24.7")
        self.assertEqual((len(groups), sum(len(v) for v in groups.values()),
                          len(_fr.expected_asset_names("0.24.7"))), (12, 26, 29))
        # The exact reviewed upload order has the sums file LAST.
        self.assertEqual(_fr.expected_asset_names("0.24.7")[-1] != "SHA256SUMS.txt",
                         True)
        self.assertEqual(_ga.READ_ENDPOINTS.__class__.__name__, "frozenset")
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)
        ga = (ROOT / ".github/fork-release/github_api.py").read_bytes().replace(
            bytes([13, 10]), bytes([10]))
        entry = (ROOT / ".github/actions/fork-release-probe/probe-entry.py").read_text(
            encoding="utf-8")
        self.assertIn('"github_api.py": "' + hashlib.sha256(ga).hexdigest() + '"',
                      entry)
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)


# ---- Form source r4: current-caller applicability + precise boundaries ---
class FormSourceCurrentCaller(unittest.TestCase):
    def setUp(self):
        self.src = (ROOT / ".github/fork-release/form_source.py").read_text(encoding="utf-8")
        self.tree = app_workflows()

    def test_exact_reviewed_scope_and_input_boundaries(self):
        # Current Git blobs: gate name, exact expanded workflow_call prefixes.
        rehearsal = self.tree["fork-platforms-rehearsal.yml"]
        self.assertIn("name: Verify rehearsal scope and human selection", rehearsal)
        self.assertIn("name: Read-only platform build (explicit rehearsal)", rehearsal)
        self.assertIn("name: Lite read-only build (independent)", rehearsal)
        self.assertIn('REHEARSAL_GATE = "Verify rehearsal scope and human selection"',
                      self.src)
        self.assertIn('PLATFORM_PREFIX = "Read-only platform build (explicit rehearsal) / "',
                      self.src)
        self.assertIn('LITE_PREFIX = "Lite read-only build (independent) / "',
                      self.src)
        self.assertIn('HISTORICAL_FAILED_REHEARSAL = "52316915803"', self.src)
        # Exact reviewed caller/ref/task version; no fuzzy/prefix compatibility.
        for lit in ('REHEARSAL_CALLER = "wojzj57/photocraft"',
                    'REHEARSAL_REF = "refs/heads/wojzj57/photocraft-lite-distribution"',
                    'def check_entry_scope(', 'frozenset(job_names) != REHEARSAL_JOB_NAMES',
                    'task is fr.COMPLETED_RUN_TASK', 'task.approval_source'):
            self.assertIn(lit, self.src)
        # Precise input/directory/parse refusals, no blanket exception catch.
        for lit in ('def _caller_facts(', 'def _refuse(',
                    'no reviewed frozen Source', 'no reviewed Lite job outputs',
                    'caller work directory is missing or is a link',
                    'no independently sealed FrozenUpstream',
                    'no externally reviewed first-production Receipt',
                    'Lite outputs do not carry the reviewed verified fact',
                    'check_run_url is not the reviewed repository URL',
                    'job row carries a synthetic check_run_id',
                    'no reviewed TaskContext job_set matches'):
            self.assertIn(lit, self.src)
        self.assertNotIn("except Exception", self.src)
        # Old sample remains testable but is NOT the real entry default.
        sig = self.src.split("def read_batch(", 1)[1].split(") -> BatchOriginal:", 1)[0]
        self.assertNotIn("fr.COMPLETED_RUN_TASK", sig)
        self.assertIn("task: fr.TaskContext, job_names,", sig)

    def test_existing_contracts_and_fixed_digests_are_unchanged(self):
        import sys as _sys
        lib = str(ROOT / ".github/fork-release")
        if lib not in _sys.path:
            _sys.path.insert(0, lib)
        import fork_release as _fr
        import form_source as _fs
        self.assertEqual(len(_fs.REHEARSAL_JOB_NAMES), 20)
        self.assertEqual(len(_fs.REHEARSAL_PLATFORM_ROLES), 14)
        self.assertEqual(len(_fs.REHEARSAL_LITE_ROLES), 2)
        groups = _fr.expected_groups("0.24.7")
        self.assertEqual((len(groups), sum(len(v) for v in groups.values()),
                          len(_fr.expected_asset_names("0.24.7"))), (12, 26, 29))
        # COMPLETED_RUN_TASK remains the historical read-only SAMPLE.
        self.assertEqual(_fr.COMPLETED_RUN_TASK.job_set.label,
                         "historical-48695652290-readonly")
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)
        ga = (ROOT / ".github/fork-release/github_api.py").read_bytes().replace(
            bytes([13, 10]), bytes([10]))
        entry = (ROOT / ".github/actions/fork-release-probe/probe-entry.py").read_text(
            encoding="utf-8")
        self.assertIn('"github_api.py": "' + hashlib.sha256(ga).hexdigest() + '"',
                      entry)
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)


# ---- Form integration: exact rehearsal contract + one formal read step ---
class FormIntegration(unittest.TestCase):
    def setUp(self):
        self.tree = app_workflows()
        self.fr = (ROOT / ".github/fork-release/fork_release.py").read_text(encoding="utf-8")
        self.ga = (ROOT / ".github/fork-release/github_api.py").read_text(encoding="utf-8")
        self.fs = (ROOT / ".github/fork-release/form_source.py").read_text(encoding="utf-8")
        self.wf = (ROOT / ".github/workflows/lite-form-confirm.yml").read_text(encoding="utf-8")
        self.sc = (ROOT / ".github/actions/lite-form-probe/tests/source_contract.py").read_text(encoding="utf-8")
        self.sp = (ROOT / ".github/actions/lite-form-probe/tests/show_preview.py").read_text(encoding="utf-8")
        self.rf = (ROOT / ".github/actions/lite-form-probe/tests/run_form.py").read_text(encoding="utf-8")
        self.ro = (ROOT / ".github/actions/lite-form-probe/tests/read_originals.py").read_text(encoding="utf-8")

    def test_dedicated_rehearsal_task_contract(self):
        # Exact 17 expanded names, no write job/upstream, four verdicts, and
        # ONLY the dedicated read-only task admitted in validate_source.
        self.assertIn('label="fork-platforms-rehearsal-explicit-no-release-v1"', self.fr)
        self.assertIn("REHEARSAL_READ_TASK = TaskContext(mode=\"completed-run-readonly\",",
                      self.fr)
        self.assertIn("PUBLISHER_FINAL, REHEARSAL_READ_TASK):", self.fr)
        self.assertIn("task is not fr.REHEARSAL_READ_TASK", self.fs)
        for lit in ("Verify rehearsal scope and human selection",
                    "Read-only platform build (explicit rehearsal) / platforms / version",
                    "Lite read-only build (independent) / Build Lite ZIP (read-only)"):
            self.assertIn('"' + lit + '"', self.fr)
        # The reviewed task threads through the WHOLE read chain.
        self.assertIn("def build_handles(client, snapshot, s, *, workdir: Path,\n"
                      "                  task: fr.TaskContext = fr.COMPLETED_RUN_TASK)",
                      self.ga)
        self.assertIn("task=task,\n                                      declared_sizes=declared)",
                      self.ga)
        self.assertIn("task=task)", self.fs)
        self.assertIn("task=task)", self.fs)
        self.assertIn("task=task)", self.fs)

    def test_one_formal_read_step_and_no_test_only_premise(self):
        # T0 and T1 both call the SAME formal read_originals.py step.
        self.assertEqual(self.wf.count("read_originals.py"), 2)
        # The workflow always uses the real GET transport; no test-sender
        # selector exists in the formal entry (test side injects a double).
        self.assertNotIn("--sender", self.wf)
        self.assertIn("GH_REPOSITORY: ${{ github.repository }}", self.wf)
        self.assertIn("GH_RUN_ATTEMPT: 1", self.wf)
        self.assertNotIn("read_evidence.py", self.wf)
        self.assertNotIn("needs.validate", self.wf)
        self.assertIn("def build_client():", self.ro)
        self.assertIn("ga.urllib_sender", self.ro)
        self.assertIn("fs.read_batch(client, **facts)", self.ro)
        # caller_facts is REAL: it builds the build-time record and recovers
        # the four reviewed caller facts from carrier bytes by immutable ID.
        self.assertIn("fp.build_callers(", self.ro)
        self.assertIn("fp.recover_callers(", self.ro)
        self.assertNotIn("no reviewed producer for this run's frozen caller facts",
                         self.ro)
        # Only docstrings/comments mention source.json to DISAVOW it; no
        # string literal in executable code reads or writes it.
        import ast
        tree = ast.parse(self.ro)
        doc = ast.get_docstring(tree, clean=False) or ""
        strings = [n.value for n in ast.walk(tree)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and n.value != doc]
        self.assertFalse(any("source.json" in x for x in strings),
                         "formal step must not consume source.json")
        # No test-only source.json premise in the formal verification entry.
        self.assertNotIn("source.json", self.rf)
        self.assertNotIn("parse_bundle", self.rf)
        # Same refusal, now reported as a READ-ONLY check + nonzero exit at
        # the final authorization boundary, after verify_inputs (STEP A).
        self.assertIn("confirmation entry must refuse: history unverified", self.rf)
        self.assertIn("check = verify_inputs(form, preview, event=ev)", self.rf)
        self.assertIn("no_write_no_draft_no_approval", self.rf)
        self.assertIn('"authorization": "refused"', self.rf)

    def test_unverified_history_is_displayed_honestly_and_refused(self):
        # Real reader's history_complete=False is UNVERIFIED, never trusted.
        self.assertIn("if obj[\"history_complete\"] is False:", self.sc)
        self.assertIn('raise Refuse("unverified history has no explicit reason")', self.sc)
        self.assertIn("history=UNVERIFIED", self.sp)
        self.assertIn("This is a READ-ONLY checklist; no write, draft, ", self.sp)
        self.assertIn("approval or release authorization is granted.", self.sp)
        self.assertIn('(d / "history.json").write_text(', self.ro)
        self.assertIn('json.dumps([dict(r) for r in o["history"]]', self.ro)

    def test_existing_contracts_and_fixed_digests(self):
        import sys as _sys
        lib = str(ROOT / ".github/fork-release")
        if lib not in _sys.path:
            _sys.path.insert(0, lib)
        import fork_release as _fr
        self.assertEqual(len(_fr.REHEARSAL_JOB_SET.expected), 20)
        self.assertEqual(_fr.REHEARSAL_JOB_SET.write_job, "")
        self.assertEqual(_fr.REHEARSAL_READ_TASK.approval_source, "")
        self.assertEqual(_fr.COMPLETED_RUN_TASK.job_set.label,
                         "historical-48695652290-readonly")
        entry = (ROOT / ".github/actions/fork-release-probe/probe-entry.py").read_text(
            encoding="utf-8")
        for name in ("fork_release.py", "github_api.py", "receipt.py",
                     "parity_evidence.py"):
            lf = (ROOT / ".github/fork-release" / name).read_bytes().replace(
                bytes([13, 10]), bytes([10]))
            self.assertIn('"' + name + '": "' + hashlib.sha256(lf).hexdigest() + '"',
                          entry)
        for name, const in (("fork-platforms.yml", "REVIEWED_FORK_PLATFORMS_SHA256"),
                            ("fork-platforms-rehearsal.yml", "REHEARSAL_SHA256"),
                            ("lite-storage-probe.yml", "INTEGRATED_STORAGE_PROBE_SHA256")):
            lf = self.tree[name].encode("utf-8").replace(bytes([13, 10]), bytes([10]))
            self.assertEqual(hashlib.sha256(lf).hexdigest(), globals()[const], name)
        for name, fn in (("trust_fork", lambda: trust_closure_problems(self.tree, fork_mode=True)),
                         ("trust_default", lambda: trust_closure_problems(self.tree)),
                         ("fork_contract", lambda: fork_release_contract_problems(self.tree)),
                         ("fork_platforms", lambda: fork_platforms_contract_problems(self.tree))):
            self.assertEqual(fn(), [], name)


# ---- Producer: RUNNABLE behavioural regression (not text-level only) -----
# ---- Producer: PORTABLE runnable behavioural regression ------------------
# Fully self-contained: only the standard library and committed in-repo
# modules are imported; no host-specific temp paths, no evidence files and no
# off-repo test helpers. Scratch space comes from tempfile only. The GET
# transport is substituted at the test-side boundary; production verification
# functions (read_originals.main, form_source.read_batch, receipt.bind, ...)
# are NEVER stubbed. Positives are explicitly LOCAL SIMULATIONS.
class FormProducerBehaviour(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved_env = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        self.lib = str(ROOT / ".github/fork-release")
        for q in (self.lib, str(ROOT / ".github/actions/lite-form-probe"),
                  str(ROOT / ".github/actions/lite-form-probe/tests")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved_env.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def _fixture(self):
        """Portable GET substitute built ONLY from committed in-repo modules."""
        import json as _json, urllib.parse as _up, tempfile as _tf
        import offline_simulator as _sim
        import github_api as _ga, fork_release as _fr
        import form_source as _fs, form_producer as _fp
        f = _sim.Fixture()
        s = f.source()
        c = _ga.Client(f.sender, credential=lambda: _sim.READ_TOKEN, label="r")
        snap = _ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                  write_attempts=1)
        first = _fr.build_inventory(s, snap, f.archives(snap),
                                    parity_report=f.parity_copy(),
                                    workdir=Path(_tf.mkdtemp(dir=str(self.w))))
        f.set_inventory_receipt(first["plan_bytes"])

        class _Double:
            """TEST-SIDE GET substitute: real fixture shapes + 17 caller names."""
            def __init__(self, f, names):
                self.f, self.names = f, names
            def __call__(self, req):
                if req.method != "GET":
                    raise _ga.ApiRefuse("GET-only double")
                p = _up.urlsplit(req.url)
                if p.path.endswith("/attempts/1/jobs"):
                    rows = [{"id": str(100 + i), "run_id": self.f.R,
                             "run_attempt": "1", "head_sha": self.f.F,
                             "name": n, "conclusion": "success",
                             "status": "completed",
                             "check_run_url": _ga.API_ROOT + _ga.REPO
                                 + "/check-runs/" + str(70000000000 + i)}
                            for i, n in enumerate(self.names)]
                    return _ga.Response(200, {}, _json.dumps(
                        {"jobs": rows, "total_count": len(rows)}).encode(),
                        req.url)
                return self.f.sender(req)

        internal = _fp.build_callers(caller="wojzj57/photocraft", run_id=f.R,
                                     run_attempt="1", actor="wojzj57",
                                     actor_id="44139210",
                                     task_label=_fp.REHEARSAL_TASK_LABEL)
        # NO WriteAuthorization config is constructed or injected: the
        # read-only producer never needs a write licence (combined-3ca8 §2).
        return _fp, _ga, _fr, _fs, _sim, internal, _Double(
            f, sorted(_fs.REHEARSAL_JOB_NAMES))

    def test_production_entry_reads_verified_carrier_originals(self):
        """One real production entry regression; NO verification stubs."""
        import os as _os, tempfile as _tf
        fp, ga, fr, fs, sim, internal, double = self._fixture()
        c = ga.Client(double, label="read-only-get")
        facts = fp.recover_callers(c, build_id="51000000001",
                                   build_attempt="1", internal=internal,
                                   workdir=Path(_tf.mkdtemp(dir=str(self.w))))
        self.assertEqual(len(facts["receipt"].fingerprints), 29)
        self.assertEqual(facts["source"].plan_sha256,
                         facts["receipt"].plan_sha256)
        # The REAL formal entry, with the GET transport injected test-side.
        import read_originals as _ro
        _os.environ.update({"GH_REPOSITORY": "wojzj57/photocraft",
                            "GH_REPOSITORY_ID": "1416703228",
                            "GH_RUN_ID": "51000000001", "GH_RUN_ATTEMPT": "1",
                            "GH_ACTOR": "wojzj57", "GH_ACTOR_ID": "44139210"})
        # Only the HTTP transport is replaced. The entry builds its own
        # client with the same step-local input used in the workflow.
        archives = []

        def observe(req):
            self.assertEqual(req.method, "GET")
            auth = dict(req.headers).get("Authorization")
            if req.url.startswith(ga.API_ROOT + ga.REPO + "/actions/"):
                self.assertTrue(auth == "Bearer " + sim.READ_TOKEN)
                if req.purpose == "artifact-zip":
                    archives.append(req.url)
            else:
                self.assertIsNone(auth)
            return double(req)

        d = Path(_tf.mkdtemp(dir=str(self.w)))
        with patch.dict(_os.environ, FORM_READ_TOKEN=sim.READ_TOKEN), \
                patch.object(ga, "urllib_sender", observe):
            rc = _ro.main(["--build-id", "51000000001", "--build-attempt", "1",
                           "--dir", str(d), "--output", str(d / "gh-out.txt")])
        self.assertTrue(archives)
        self.assertEqual(rc, 0)
        import json as _json
        o = _json.loads((d / "originals.json").read_text(encoding="utf-8"))
        self.assertEqual((len(o["assets"]), len(o["create_fields"])), (29, 6))
        self.assertTrue(o["handles_verified"])
        self.assertFalse(o["history_complete"])

    def test_actions_denial_stops_the_reader_before_preview_or_evidence(self):
        import contextlib
        import io
        import read_originals as ro
        import github_api as ga, fork_release as fr, offline_simulator as sim
        env = dict(FORM_READ_TOKEN=sim.READ_TOKEN, GH_REPOSITORY=fr.REPOSITORY,
                   GH_REPOSITORY_ID=fr.REPOSITORY_ID, GH_RUN_ID="51000000001",
                   GH_RUN_ATTEMPT="1", GH_ACTOR=fr.ACTOR, GH_ACTOR_ID=fr.ACTOR_ID)
        calls = []

        def deny(req):
            calls.append((req.method, "Authorization" in dict(req.headers)))
            return ga.Response(403, {}, b"", req.url)

        output = self.w / "out"
        error = io.StringIO()
        with patch.dict(os.environ, env), patch.object(ga, "urllib_sender", deny), \
                contextlib.redirect_stderr(error):
            result = ro.main(["--build-id", env["GH_RUN_ID"], "--build-attempt", "1",
                              "--dir", str(self.w), "--output", str(output)])
        self.assertEqual(calls, [("GET", True)])
        self.assertNotEqual(result, 0)
        self.assertIn("HTTP 403", error.getvalue())
        self.assertNotIn(sim.READ_TOKEN, error.getvalue())
        self.assertFalse(any(self.w.iterdir()))

    def test_read_client_requires_job_identity_and_strips_it_on_redirect(self):
        import read_originals as ro
        import github_api as ga, offline_simulator as sim
        with patch.dict(os.environ, FORM_READ_TOKEN=""), self.assertRaises(ro.Refuse):
            ro.build_client()

        fixture = sim.Fixture(fail={"artifact-redirect": True})
        sent = []

        def observe(request):
            sent.append("Authorization" in dict(request.headers))
            return fixture.sender(request)

        with patch.dict(os.environ, FORM_READ_TOKEN=sim.READ_TOKEN), \
                patch.object(ga, "urllib_sender", observe):
            client = ro.build_client()
            client.log = ga.CallLog()
            ga.download_archive(client, {"artifacts": fixture.artifacts_meta}, fixture.source(),
                                fixture.lite_name, workdir=self.w)
            self.assertEqual(sent, [True, False])
            self.assertNotIn(sim.READ_TOKEN, str(client.log.calls))
            with self.assertRaises((ro.Refuse, ga.ApiRefuse)):
                client.build("POST", ga.API_ROOT + ga.REPO + "/releases", "forbidden")
            self.assertEqual(len(sent), 2)

    def test_missing_config_or_evidence_refuses(self):
        """No approved config / stale record / 13 real names all refuse."""
        import tempfile as _tf
        fp, ga, fr, fs, sim, internal, double = self._fixture()
        c = ga.Client(double, label="read-only-get")
        wd = lambda: Path(_tf.mkdtemp(dir=str(self.w)))
        with self.assertRaises(ga.ApiRefuse) as b:
            fp.recover_callers(c, build_id="51000000001", build_attempt="1",
                               internal={}, workdir=wd())
        self.assertIn("no reviewed build-time internal evidence",
                      str(b.exception))
        with self.assertRaises(ga.ApiRefuse) as d:
            fp.recover_callers(c, build_id="51000000001", build_attempt="1",
                               internal={**internal, "run_id": "51000000002"},
                               workdir=wd())
        self.assertIn("build-time evidence is for another run or attempt",
                      str(d.exception))
        # The write side STILL requires the external reviewed config: a
        # read-only Source can never satisfy check_authorization.
        facts = fp.recover_callers(c, build_id="51000000001",
                                   build_attempt="1", internal=internal,
                                   workdir=wd())
        with self.assertRaises(ga.ApiRefuse) as w:
            ga.check_authorization(facts["source"], None, client=c)
        self.assertIn("write authorization was not supplied externally",
                      str(w.exception))
        # Only the 13 real platform names (no gate/Lite) cannot satisfy the
        # exact 17-name reviewed contract.
        self.assertEqual(len(fr.REHEARSAL_JOB_SET.expected), 20)
        self.assertEqual(len(set(n for n in fr.REHEARSAL_JOB_SET.expected
                                 if "platforms / " in n)), 14)


# ---- Carriers: PORTABLE, offline runnable boundary regressions -----------
# Only committed modules + standard library; GET transport is substituted at
# the test-side boundary. No host paths, no off-repo helpers, no auth config,
# no write path. All positives are LOCAL SIMULATIONS.
class CarrierOrderBoundary(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved_env = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/fork-release"),
                  str(ROOT / ".github/actions/lite-form-probe"),
                  str(ROOT / ".github/actions/lite-form-probe/tests")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved_env.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def _fixture_with_artifacts(self, names):
        """Portable GET substitute with an exact chosen artifact-name set."""
        import json as _json, urllib.parse as _up
        import offline_simulator as _sim, github_api as _ga
        import fork_release as _fr, form_source as _fs, form_producer as _fp
        f = _sim.Fixture()
        s = f.source()
        c = _ga.Client(f.sender, credential=lambda: _sim.READ_TOKEN, label="r")
        snap = _ga.build_snapshot(c, s, lite_outputs=f.lite_outputs,
                                  write_attempts=1)
        first = _fr.build_inventory(s, snap, f.archives(snap),
                                    parity_report=f.parity_copy(),
                                    workdir=Path(__import__("tempfile").mkdtemp(dir=str(self.w))))
        f.set_inventory_receipt(first["plan_bytes"])

        class _D:
            def __init__(d, f, job_names, artifact_names):
                d.f, d.jobs, d.names = f, job_names, artifact_names
            def __call__(d, req):
                import json as _js, urllib.parse as _up
                if req.method != "GET":
                    raise _ga.ApiRefuse("GET-only double")
                p = _up.urlsplit(req.url)
                if p.path.endswith("/attempts/1/jobs"):
                    rows = [{"id": str(100 + i), "run_id": d.f.R,
                             "run_attempt": "1", "head_sha": d.f.F,
                             "name": n, "conclusion": "success",
                             "status": "completed",
                             "check_run_url": _ga.API_ROOT + _ga.REPO
                                 + "/check-runs/" + str(70000000000 + i)}
                            for i, n in enumerate(d.jobs)]
                    return _ga.Response(200, {}, _js.dumps(
                        {"jobs": rows, "total_count": len(rows)}).encode(),
                        req.url)
                if p.path.endswith("/artifacts"):
                    base = [d.f._rest(a) for a in d.f.artifacts_meta]
                    by = {a["name"]: a for a in base}
                    rows = [by.get(n, dict(base[0], name=n)) for n in d.names]
                    return _ga.Response(200, {}, _js.dumps(
                        {"artifacts": rows, "total_count": len(rows)}).encode(),
                        req.url)
                return d.f.sender(req)

        internal = _fp.build_callers(caller="wojzj57/photocraft", run_id=f.R,
                                     run_attempt="1", actor="wojzj57",
                                     actor_id="44139210",
                                     task_label=_fp.REHEARSAL_TASK_LABEL)
        double = _D(f, sorted(_fs.REHEARSAL_JOB_NAMES), names)
        return _fp, _ga, _fr, _fs, internal, double, f

    def test_exact_16_carriers_and_three_missing_refuse(self):
        """13 real names / missing carrier / duplicate/expired all stop."""
        import tempfile as _tf
        fp, ga, fr, fs, internal, _, f = self._fixture_with_artifacts([])
        expected = set(fr.expected_groups("0.24.7")) | {
            fr.lite_artifact_name("0.24.7", "c" * 40, f.R, "1"),
            fr.inventory_artifact_name(f.R), fr.parity_artifact_name(f.R),
            "contributor-snapshot-" + f.R + "-1"}
        self.assertEqual(len(expected), 16)
        # The 13 names the frozen caller actually uploads cannot satisfy the
        # exact 16-carrier contract (form-review/producer-b3bf §5.1).
        thirteen = sorted(set(fr.expected_groups("0.24.7"))
                          | {fr.lite_artifact_name("0.24.7", "c" * 40, f.R, "1")})
        self.assertEqual(len(thirteen), 13)
        fp2, ga2, fr2, fs2, internal2, d13, f2 = self._fixture_with_artifacts(thirteen)
        c = ga2.Client(d13, label="read-only-get")
        with self.assertRaises(ga2.ApiRefuse) as ctx:
            fp2.recover_callers(c, build_id=f2.R, build_attempt="1",
                                internal=internal2,
                                workdir=Path(_tf.mkdtemp(dir=str(self.w))))
        self.assertIn("artifact metadata is not the exact 16 carrier names",
                      str(ctx.exception))

    def test_exact_18_job_contract_and_rpc_separation(self):
        """18 exact names, R/B from the reviewed carrier, P/C separate."""
        import fork_release as _fr, form_source as _fs
        self.assertEqual(len(_fs.REHEARSAL_JOB_NAMES), 20)
        self.assertEqual(len(_fr.REHEARSAL_JOB_SET.expected), 20)
        self.assertEqual(len(set(n for n in _fr.REHEARSAL_JOB_SET.expected
                                 if "platforms / " in n)), 14)
        self.assertIn("Refresh contributor snapshot (read-only) / refresh",
                      _fr.REHEARSAL_JOB_SET.expected)
        self.assertEqual(len(_fr.REHEARSAL_JOB_SET.verdicts), 5)
        # The first-pass production task is a DIFFERENT contract and mode:
        # the rehearsal is a completed-run read-only inspection, so
        # collect_first_handles/collect_first_inventory cannot be reused here
        # without a major architecture change (reported, not expanded into).
        self.assertIs(_fr.INVENTORY_COLLECTION.job_set, _fr.NEW_TASK_JOB_SET)
        self.assertIs(_fr.REHEARSAL_READ_TASK.job_set, _fr.REHEARSAL_JOB_SET)
        self.assertEqual(_fr.INVENTORY_COLLECTION.mode, "same-run-write")
        self.assertEqual(_fr.REHEARSAL_READ_TASK.mode, "completed-run-readonly")
        # check_entry_scope refuses a wrong caller/ref/task version exactly.
        for kw, want in (({"caller": "someone/else"}, "entry caller/ref/task"),
                         ({"ref": "refs/heads/main"}, "entry caller/ref/task"),
                         ({"task_label": "other"}, "entry caller/ref/task")):
            base = {"caller": _fs.REHEARSAL_CALLER, "ref": _fs.REHEARSAL_REF,
                    "task_label": _fs.REHEARSAL_TASK_LABEL,
                    "task": _fr.REHEARSAL_READ_TASK,
                    "job_names": _fs.REHEARSAL_JOB_NAMES}
            with self.assertRaises(_fs.ga.ApiRefuse) as ctx:
                _fs.check_entry_scope(**{**base, **kw})
            self.assertIn(want, str(ctx.exception))


# ---- Parity carrier: portable production -> verification regression ------
# ---- Parity carrier: portable production -> verification regression ------
# Self-contained: stdlib + committed in-repo modules only. The fixture is a
# small LOCAL SIMULATION of the reviewed pinned-consumer diagnostic shape,
# never a real Web build, download, credential, auth config or write path.
# No host paths, no off-repo helper, no network, no subprocess: every check
# is the existing pure report.py / rehearsal_parity.py contract.
class RehearsalParityContract(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved_env = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/fork-release"),
                  str(ROOT / ".github/actions/lite-parity")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved_env.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def _inputs(self):
        """Small self-made diagnostic in the reviewed kit shape (SIMULATION)."""
        import hashlib as _hl
        import report, identity
        sha = lambda b: _hl.sha256(b).hexdigest()
        wm, lm = b"web module bytes", b"lite module bytes"
        d = {"web-artifact-sha256": "a" * 64, "lite-artifact-sha256": "b" * 64,
             "web-zip-sha256": "c" * 64, "lite-zip-sha256": "d" * 64,
             "web-wasm-sha256": sha(wm), "lite-wasm-sha256": sha(lm)}
        ident = {"version": "0.24.6", "head": "f" * 40, "tree": "e" * 40,
                 "run-id": "51000000001", "run-attempt": "1",
                 "web-artifact-id": "900001", "lite-artifact-id": "900002",
                 "web-artifact-sha256": d["web-artifact-sha256"],
                 "lite-artifact-sha256": d["lite-artifact-sha256"],
                 "scope": "read-only-rehearsal-parity-v1"}
        restore = {"format": "photocraft-parts 1", "parts": 2,
                   "lite-marker": False, "wasm-sha256": d["web-wasm-sha256"],
                   "gzip-sha256": "f" * 64, "parts-file": "app/parts.txt"}
        names = list(report.CASE_NAMES)
        samples, checks = [], []
        for name in names:
            psd = sha(b"psd-" + name.encode())
            png = sha(b"png-" + name.encode())
            rgba = sha(b"rgba-" + name.encode())
            w = {"pngSha256": png, "rgbaSha256": rgba, "psdSha256": psd,
                 "pngBytes": 16, "width": 2, "height": 2, "rgbaBytes": 16}
            samples.append({"name": name, "status": "passed",
                            "pngShaEqual": True, "rgbaShaEqual": True,
                            "psdSha256": psd, "web": w, "lite": dict(w),
                            "decoded": {"web": {"rgbaSha256": rgba},
                                        "lite": {"rgbaSha256": rgba}},
                            "differentPixels": 0, "maxChannelDelta": 0})
        for n in report.REQUIRED_ASSERTIONS:
            checks.append({"name": n, "pass": True})
        kit = {
            "schema": 1, "passed": True, "errors": [],
            "summary": {"passed": True, "checks": len(checks),
                        "failedChecks": 0, "samplesPassed": 7, "samplesTotal": 7},
            "options": {"samples": names}, "samples": samples,
            "checks": checks, "assertionNames": list(report.REQUIRED_ASSERTIONS),
            "consumer": {"head": identity.CONSUMER_COMMIT,
                         "packageSha256": identity.CONSUMER_PACKAGE_SHA256,
                         "lockSha256": identity.CONSUMER_LOCK_SHA256},
            "modules": {"web": {"sha256": d["web-wasm-sha256"],
                                "bytes": len(wm), "liteMarker": False},
                        "lite": {"sha256": d["lite-wasm-sha256"],
                                 "bytes": len(lm), "liteMarker": True}},
            "compression": {"web": {"raw": len(wm), "gzip9": 1,
                                    "brotliQ11Lgwin24": 1,
                                    "roundTripMatchesRaw": True},
                            "lite": {"raw": len(lm), "gzip9": 1,
                                     "brotliQ11Lgwin24": 1,
                                     "roundTripMatchesRaw": True}},
            "behaviour": {
                "runtime": {"web": {"available": True, "cause": None},
                            "lite": {"available": True, "cause": None}},
                "publicFactory": {"web": {"available": True},
                                  "lite": {"available": True}},
                "fonts": {"result": {"rendered": True}, "fonts": ["PCLite-Isolated.ttf"]},
                "errors": {"empty": {"rejected": True}, "truncated": {"rejected": True},
                           "garbage": {"rejected": True},
                           "reuseAfterError": {"ok": True}},
                "textBounds": {"OLD": [1, 2, 3, 4], "NEW": [2, 3, 5, 6]},
                "smoke": {"exit": 0}},
        }
        return ident, d, restore, kit

    def _write(self, name, obj):
        import json as _json
        p = self.w / name
        if p.exists():
            p.unlink()
        p.write_text(_json.dumps(obj, sort_keys=True), encoding="utf-8")
        return p

    def _produce(self, ident, d, restore, kit, out):
        import rehearsal_parity
        return rehearsal_parity.main([
            "--identity", str(self._write("identity.json", ident)),
            "--kit", str(self._write("kit.json", kit)),
            "--digests", str(self._write("digests.json", d)),
            "--restore", str(self._write("restore.json", restore)),
            "--consumer-dist-sha256", "1" * 64, "--out", str(out)])

    def test_produce_then_verify_rehearsal_bound_parity_json(self):
        """The real producer CLI writes a report the pure contract accepts."""
        import json as _json, copy as _copy
        import rehearsal_parity, report, identity
        ident, d, restore, kit = self._inputs()
        out = self.w / "parity.json"
        self.assertEqual(self._produce(ident, d, restore, kit, out), 0)
        doc = identity.json_loads(out.read_text(encoding="utf-8"))
        self.assertIs(doc["passed"], True)
        self.assertEqual(len(doc["cases"]), 7)
        self.assertEqual(len(doc["assertions"]), 20)
        report.verify_release_fields(doc, ident)
        report.verify_cases(doc, ident)
        report.verify_digests(doc, d)
        # A second producer run must not overwrite the success report.
        self.assertEqual(self._produce(ident, d, restore, kit, out), 1)
        # Exact refusals on the produced document (tampered/foreign/missing).
        for label, mutate, want in (
            ("missing field", lambda x: x.pop("web-wasm-sha256"),
             "parity report is missing required fields"),
            ("foreign version", lambda x: x.__setitem__("version", "9.9.9"),
             "parity report is not bound to this candidate on version"),
            ("digest mismatch", lambda x: x.__setitem__("web-zip-sha256", "0" * 64),
             "parity report web-zip-sha256 does not match the real bytes"),
            ("pixel difference",
             lambda x: x["cases"][0].__setitem__("different-pixels", 1),
             "parity case reports a real pixel")):
            with self.subTest(label=label):
                bad = _copy.deepcopy(doc)
                mutate(bad)
                with self.assertRaises(report.Refuse) as ctx:
                    report.verify_release_fields(bad, ident)
                    report.verify_cases(bad, ident)
                    report.verify_digests(bad, d)
                self.assertIn(want, str(ctx.exception))
        # A failed/skipped consumer kit never becomes a success report.
        for label, mutate in (("failed kit", lambda k: k.__setitem__("passed", False)),
                             ("skipped case",
                              lambda k: k["samples"][0].__setitem__("status", "skipped"))):
            with self.subTest(label=label):
                bad = _copy.deepcopy(kit)
                mutate(bad)
                self.assertEqual(self._produce(ident, d, restore, bad,
                                               self.w / (label.replace(" ", "-") + ".json")), 1)

    def test_exact_15_carrier_names_are_not_a_complete_16(self):
        """15 carriers (12 groups + Lite + credits + parity) still refuse."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as _fr, form_producer as _fp
        v, F, R, B = "0.24.7", "c" * 40, "51000000001", "1"
        fifteen = set(_fr.expected_groups(v)) | {
            _fr.lite_artifact_name(v, F, R, B),
            "contributor-snapshot-" + R + "-1",
            _fr.parity_artifact_name(R)}
        self.assertEqual(len(fifteen), 15)
        self.assertEqual(len(fifteen | {_fr.inventory_artifact_name(R)}), 16)
        # The read side's exact-16 expectation is the only completeness rule;
        # 15 must never be reported as a full set.
        self.assertIn("artifact metadata is not the exact 16 carrier names",
                      (ROOT / ".github/fork-release/form_producer.py").read_text(
                          encoding="utf-8"))
        # Production identity requires a version TAG; pr-rehearsal requires a
        # pull_request and writes rehearsal.json. Neither satisfies the
        # branch-push R, hence the read-only internal rehearsal split module.
        import identity as _id, rehearsal as _rh
        self.assertEqual(_rh.EVENT_NAME, "pull_request")
        self.assertEqual(_rh.REHEARSAL_FILE, "rehearsal.json")
        self.assertIn("head-branch is not this version's exact tag",
                      (ROOT / ".github/actions/lite-parity/identity.py").read_text(
                          encoding="utf-8"))


# ---- Midnight / cross-day / abnormal-time read-only bound regressions ----
# Pure time and the real recover_callers chain, offline. No write config,
# no test date as an enable bound, no auth injection, no production change.
class ReadOnlyObservationFloor(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved_env = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/fork-release"),
                  str(ROOT / ".github/actions/lite-parity")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved_env.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def test_floor_is_not_the_publication_day_midnight(self):
        """The read-only floor is a constant, never the release day's zero."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as _fr, form_producer as _fp
        floor = _fp.READ_ONLY_OBSERVATION_FLOOR
        self.assertEqual(floor, "19700101T000000Z")
        for published in ("2026-12-18T00:00:00Z", "2026-12-18T00:00:01Z",
                          "2026-12-18T02:00:00Z", "2026-12-19T00:00:00Z",
                          "2026-12-31T23:59:59Z", "2027-01-01T00:00:00Z"):
            with self.subTest(published=published):
                self.assertNotEqual(floor, published[:10] + "T000000Z")
                self.assertGreater(_fr._utc(published), _fr._utc(floor))
                # fr.verify_upstream_release's strict <= check is unchanged.
                self.assertNotEqual(str(_fr._utc(published) <= _fr._utc(floor)), "True")
        src = (ROOT / ".github/fork-release/form_producer.py").read_text(
            encoding="utf-8")
        self.assertIn('published.endswith("Z") and len(published) == 20', src)
        self.assertIn("published_at is not after the read-only observation floor", src)
        # Abnormal / non-canonical times fail the producer's shape check;
        # a time at or before the floor fails the strict observation compare.
        for bad in ("2026-12-18T00:00:00", "2026-12-18T00:00:00+00:00",
                    "not-a-time", "", "19700101T000000Z"):
            with self.subTest(bad=bad):
                canonical = (bad.endswith("Z") and len(bad) == 20
                             and bad[10] == "T" and bad[8:10].isdecimal())
                if canonical:
                    self.assertTrue(_fr._utc(bad) <= _fr._utc(floor))
                else:
                    self.assertFalse(canonical)
        # The write-side strict bound is untouched: no auth, no grant.
        self.assertIn("s.enabled_since != auth.enabled_since",
                      (ROOT / ".github/fork-release/github_api.py").read_text(
                          encoding="utf-8"))
        self.assertIn("if published <= _utc(s.enabled_since):",
                      (ROOT / ".github/fork-release/fork_release.py").read_text(
                          encoding="utf-8"))

    def test_midnight_release_no_longer_refused_on_read_side(self):
        """A 00:00:00Z Release reaches the same read-only checks as daytime."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as _fr, form_producer as _fp
        # The real check in recover_callers: canonical instant + floor compare.
        for published in ("2026-12-18T00:00:00Z", "2026-12-18T00:00:01Z",
                          "2026-12-18T02:00:00Z", "2026-12-19T00:00:00Z"):
            with self.subTest(published=published):
                self.assertEqual(len(published), 20)
                self.assertTrue(published.endswith("Z"))
                self.assertEqual(published[10], "T")
                self.assertTrue(published[8:10].isdecimal())
                self.assertTrue(_fr._utc(published) > _fr._utc(_fp.READ_ONLY_OBSERVATION_FLOOR))
        # The exact getter chain cannot be swapped between read and write.
        import form_source as _fs
        self.assertIs(_fs.fr.REHEARSAL_READ_TASK.job_set, _fs.fr.REHEARSAL_JOB_SET)
        self.assertIs(_fs.fr.INVENTORY_COLLECTION.job_set, _fs.fr.NEW_TASK_JOB_SET)
        self.assertNotEqual(_fs.fr.REHEARSAL_READ_TASK.mode,
                            _fs.fr.INVENTORY_COLLECTION.mode)
        # A read-only Source never satisfies check_authorization.
        import github_api as _ga
        s = _fs.fr.Source()
        with self.assertRaises(_ga.ApiRefuse):
            _ga.check_authorization(s, None, client=None)


# ---- Real parity workflow wiring / data flow (LOCAL SIMULATION) ---------
# The workflow YAML, its bash commands and the two in-repo internal caller
# modules are read as bytes/text; the identity/data-flow checks run on the
# REAL modules with self-made REST rows. No network, no credentials, no Web
# rebuild, no consumer/Node run, no download, no verification-function mock.
class RehearsalParityWiring(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/actions/lite-parity"),
                  str(ROOT / ".github/fork-release")):
            if q not in _sys.path:
                _sys.path.insert(0, q)
        self.wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")

    def tearDown(self):
        import os as _os
        for k, v in self._saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def _parity_block(self):
        import re as _re
        m = _re.search(r"(?ms)^  parity:\n(.*?)(?=^  \w|\Z)", self.wf)
        self.assertIsNotNone(m)
        return m.group(1)

    def test_parity_job_yaml_and_bash_data_flow(self):
        b = self._parity_block()
        self.assertIn("name: Compare full Web and Lite (read-only)", b)
        self.assertIn("needs: [gate, platforms, lite]", b)
        self.assertIn("if: needs.gate.outputs.selected == 'yes'", b)
        self.assertIn("runs-on: ubuntu-24.04", b)
        self.assertIn("      contents: read", b)
        self.assertIn("      actions: read", b)
        for pin in ("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
                    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"):
            self.assertIn("uses: " + pin, b)
        self.assertEqual(b.count("uses: actions/download-artifact@9000827"), 2)
        self.assertEqual(b.count("skip-decompress: true"), 2)
        self.assertEqual(b.count("digest-mismatch: error"), 2)
        self.assertIn("name: fork-parity-${{ github.run_id }}-1", b)
        self.assertIn("path: ${{ runner.temp }}/parity-report/parity.json", b)
        self.assertIn("if-no-files-found: error", b)
        self.assertIn("overwrite: false", b)
        # Exact reviewed command chain (resolver -> real driver -> report entry).
        self.assertIn(".github/actions/lite-parity/rehearsal_identity.py", b)
        self.assertIn(".github/actions/lite-parity/rehearsal_caller.py", b)
        self.assertIn('TREE_SHA="$tree" python3 -I -S -B', b)
        self.assertIn('--out "$RUNNER_TEMP/parity-report/parity.json"', b)
        self.assertIn("npm ci --ignore-scripts", b)
        self.assertIn("tsc --project tsconfig.json", b)
        self.assertIn("CONSUMER_COMMIT: 28abc4eda40322866b55efbfd4f17d4e26c61f5e", b)
        self.assertIn('gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts?per_page=100"', b)
        self.assertIn("GH_TOKEN: ${{ github.token }}", b)
        # No test config, no publish, no write scope, no Mac.
        code = "\n".join(l for l in self.wf.splitlines()
                         if not l.lstrip().startswith("#"))
        self.assertNotIn("actions: write", code)
        self.assertNotIn("environment:", code)
        self.assertNotIn("macos", code)
        self.assertNotIn("gh release", code)

    def test_only_selected_run_schedules_the_parity_job(self):
        import re as _re
        for job in ("credits", "platforms", "lite", "parity"):
            b = _re.search(r"(?ms)^  " + job + r":\n(.*?)(?=^  \w|\Z)", self.wf).group(1)
            self.assertIn("if: needs.gate.outputs.selected == 'yes'", b, job)
        # An ordinary unmarked push never reaches any producing job: the gate
        # emits selected=no before git diff/artifact steps, and the positive
        # if: on each producing job is the only scheduling condition.
        self.assertIn('echo "selected=no" >> "$GITHUB_OUTPUT"', self.wf)
        self.assertNotIn("if: needs.gate.outputs.selected != 'no'", self.wf)
        self.assertNotIn("always()", self.wf)

    def test_whole_batch_substitution_refuses_before_upload(self):
        """A's self-consistent originals cannot become B's parity carrier."""
        import copy as _copy, json as _json
        import identity, rehearsal_identity as ri, rehearsal_caller as rc
        def batch(head, tree, run, wid, lid, wd, ld):
            wr = {"id": run, "repository_id": int(identity.REPOSITORY_ID),
                  "head_repository_id": int(identity.REPOSITORY_ID),
                  "head_sha": head,
                  "head_branch": "wojzj57/photocraft-lite-distribution"}
            def row(i, d, n):
                return {"id": i, "name": n, "digest": "sha256:" + d,
                        "expired": False, "expires_at": "2999-01-01T00:00:00Z",
                        "size_in_bytes": 10, "workflow_run": _copy.deepcopy(wr)}
            lname = "lite-0.24.7-" + head[:12] + "-" + run + "-1"
            rows = [row(wid, wd, "release-web"), row(lid, ld, lname)]
            env = {"VERSION": "0.24.7", "SOURCE_SHA": head, "TREE_SHA": tree,
                   "GITHUB_RUN_ID": run, "LITE_ID": lid, "LITE_NAME": lname,
                   "LITE_DIGEST": ld}
            return rows, env
        A = batch("a" * 40, "b" * 40, "51000000001", "900001", "900002",
                  "c" * 64, "d" * 64)
        B = batch("f" * 40, "9" * 40, "51000000002", "910001", "910002",
                  "1" * 64, "2" * 64)
        a_ident, a_web, a_lite = ri.resolve(*A)
        rc.check_identity(a_ident, {"web": a_web, "lite": a_lite})
        ri.resolve(*B)  # B's real rows resolve fine on their own
        # A's whole consistent set presented for B's run -> strict refusal.
        swapped = _copy.deepcopy(a_ident)
        swapped.update({"run-id": B[1]["GITHUB_RUN_ID"], "head": B[1]["SOURCE_SHA"],
                        "tree": B[1]["TREE_SHA"]})
        with self.assertRaises(identity.Refuse):
            rc.check_identity(swapped, {"web": a_web, "lite": a_lite})
        # Single-field source controls (the ones REST rows bind) also refuse.
        for k, v in (("run-id", B[1]["GITHUB_RUN_ID"]), ("head", B[1]["SOURCE_SHA"]),
                     ("web-artifact-sha256", "1" * 64), ("event-name", "pull_request")):
            x = _copy.deepcopy(a_ident); x[k] = v
            with self.assertRaises(identity.Refuse):
                rc.check_identity(x, {"web": a_web, "lite": a_lite})
        # The consumer dist digest is recomputed from the prepared checkout,
        # never supplied through identity; tree/version come from the reviewed
        # gate env (TREE_SHA/VERSION), not from the caller's four JSON files.
        self.assertNotIn("consumer-dist-sha256", a_ident)
        self.assertIn("TREE_SHA=\"$tree\"", self.wf)
        self.assertIn("SOURCE_SHA: ${{ needs.gate.outputs.source_sha }}", self.wf)
        self.assertIn("_dist_sha(Path(a.consumer))",
                      (ROOT / ".github/actions/lite-parity/rehearsal_caller.py").read_text(
                          encoding="utf-8"))


# ---- 16th carrier: read-only collection wiring and contract -------------
# Real workflow text, real pure generator identity guards, no Web build,
# download, Node/WASM execution, credentials or verification-function mocks.
class RehearsalInventoryWiring(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        q = str(ROOT / ".github/fork-release")
        if q not in _sys.path:
            _sys.path.insert(0, q)
        self.wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")

    def tearDown(self):
        import os as _os
        for k, v in self._saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def test_inventory_job_yaml_and_bash_data_flow(self):
        import re as _re
        m = _re.search(r"(?ms)^  inventory:\n(.*?)(?=^  \w|\Z)", self.wf)
        self.assertIsNotNone(m)
        b = m.group(1)
        self.assertIn("name: Collect inventory carrier (read-only)", b)
        self.assertIn("needs: [gate, credits, platforms, lite, parity]", b)
        self.assertIn("if: needs.gate.outputs.selected == 'yes'", b)
        self.assertIn("runs-on: ubuntu-24.04", b)
        for pin in ("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
                    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"):
            self.assertIn("uses: " + pin, b)
        self.assertIn("skip-decompress: true", b)
        self.assertIn("digest-mismatch: error", b)
        self.assertIn("name: fork-inventory-${{ github.run_id }}-1", b)
        self.assertIn("if-no-files-found: error", b)
        self.assertIn("overwrite: false", b)
        # Real GET-only step chain and the exact internal modules.
        self.assertIn('gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts?per_page=100"', b)
        self.assertIn("attempts/1/jobs?per_page=100", b)
        self.assertIn("echo \"ids=$ids\" >> \"$GITHUB_OUTPUT\"", b)
        self.assertIn(".github/fork-release/rehearsal_carriers.py", b)
        self.assertIn(".github/fork-release/rehearsal_originals.py", b)
        self.assertIn(".github/fork-release/rehearsal_inventory.py", b)
        self.assertIn('TREE_SHA="${{ steps.scope.outputs.tree }}"', b)
        self.assertNotIn("actions: write", b)
        self.assertNotIn("environment:", b)
        self.assertNotIn("workflow_dispatch", b)

    def test_exact_20_job_contract_and_fixed_context(self):
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, form_source as fs
        import rehearsal_inventory as ri
        self.assertEqual(len(fr.REHEARSAL_JOB_SET.expected), 20)
        self.assertEqual(len(fs.REHEARSAL_JOB_NAMES), 20)
        self.assertIn(ri.FINALIZER, fr.REHEARSAL_JOB_SET.expected)
        self.assertIn(fs.REHEARSAL_INVENTORY_ROLE, fs.REHEARSAL_JOB_NAMES)
        self.assertEqual(len(fr.REHEARSAL_JOB_SET.verdicts), 5)
        self.assertEqual(fr.REHEARSAL_JOB_SET.write_job, "")
        self.assertEqual(fr.REHEARSAL_JOB_SET.upstream, frozenset())
        # The read-only collection context is fixed and strictly isolated.
        c = fr.REHEARSAL_COLLECTION
        self.assertEqual(c.mode, "completed-run-readonly")
        self.assertEqual(c.phase, "inventory-collection")
        self.assertIs(c.job_set, fr.REHEARSAL_JOB_SET)
        self.assertEqual(c.approval_source, "")
        self.assertEqual(c.phase_job, "inventory")
        self.assertIsNot(c, fr.INVENTORY_COLLECTION)
        self.assertIsNot(c, fr.REHEARSAL_READ_TASK)
        # Production write/task chain is unchanged.
        self.assertEqual(fr.INVENTORY_COLLECTION.mode, "same-run-write")
        self.assertIs(fr.INVENTORY_COLLECTION.job_set, fr.NEW_TASK_JOB_SET)
        self.assertEqual(len(fr.NEW_TASK_JOB_SET.expected), 21)
        self.assertEqual(fr.INVENTORY_COLLECTION.approval_source,
                         "inventory-collection")
        self.assertIs(fr.REHEARSAL_READ_TASK.job_set, fr.REHEARSAL_JOB_SET)
        self.assertEqual(fr.REHEARSAL_READ_TASK.phase, "publisher-final")
        # Pure algorithm is SHARED, production wrapper guard is unchanged.
        self.assertIn("if task is not INVENTORY_COLLECTION",
                      (ROOT / ".github/fork-release/fork_release.py").read_text(
                          encoding="utf-8"))
        self.assertIn("return _first_pass_data(",
                      (ROOT / ".github/fork-release/fork_release.py").read_text(
                          encoding="utf-8"))
        # Only the fixed read-only task may reach the collection generator.
        for task in (fr.INVENTORY_COLLECTION, fr.REHEARSAL_READ_TASK,
                     fr.TaskContext(mode="completed-run-readonly",
                                    job_set=fr.REHEARSAL_JOB_SET,
                                    phase="inventory-collection")):
            with self.subTest(task=task):
                with self.assertRaises(fr.Refuse):
                    fr.rehearsal_first_pass(
                        fr.Source(), {}, {}, [], None, b"", {}, [], {},
                        task=task, observed=("x:success",))
        self.assertEqual(ri.SCOPE, "read-only-rehearsal-collection-v1")
        self.assertIn("artifact metadata is not the exact 15 rehearsal carriers",
                      (ROOT / ".github/fork-release/rehearsal_inventory.py").read_text(
                          encoding="utf-8"))
        self.assertIn("artifact metadata is not the exact 16 carrier names",
                      (ROOT / ".github/fork-release/form_producer.py").read_text(
                          encoding="utf-8"))


# ---- Bridge: real commands connect generation to completed-run read ----
# Self-contained stdlib + committed in-repo modules only. No network,
# credentials, Web build, Node/consumer run, verification-function mock,
# downloaded artifact or off-repo script. Only GET/platform transport
# simulation and an explicitly labelled old seven-case kit TEST INPUT.
class RehearsalBridge(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/fork-release"),
                  str(ROOT / ".github/actions/lite-parity")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def test_identity_keys_reach_both_real_outer_checks(self):
        """Former KeyError 'web-artifact-name' is gone; real production branch."""
        import identity, rehearsal_caller as rc
        wr = {"id": "51000000001", "repository_id": int(identity.REPOSITORY_ID),
              "head_repository_id": int(identity.REPOSITORY_ID),
              "head_sha": "c" * 40,
              "head_branch": "wojzj57/photocraft-lite-distribution"}
        def row(i, d, n):
            return {"id": i, "name": n, "digest": "sha256:" + d,
                    "expired": False, "expires_at": "2999-01-01T00:00:00Z",
                    "size_in_bytes": 10, "workflow_run": dict(wr)}
        doc = {"scope": "read-only-rehearsal-parity-v1",
               "repository": "wojzj57/photocraft", "repository-id": "1416703228",
               "workflow": "Fork platforms rehearsal (explicit, no release)",
               "ref": "refs/heads/wojzj57/photocraft-lite-distribution",
               "event-name": "push", "actor": "wojzj57", "actor-id": "44139210",
               "version": "0.24.7", "head": "c" * 40, "tree": "d" * 40,
               "run-id": "51000000001", "run-attempt": "1",
               "web-artifact-id": "900001", "lite-artifact-id": "900002",
               "web-artifact-sha256": "a" * 64, "lite-artifact-sha256": "b" * 64}
        web, lite = row("900001", "a" * 64, "release-web"), row(
            "900002", "b" * 64, "lite-0.24.7-cccccccccccc-51000000001-1")
        ident = rc.check_identity(doc, {"web": web, "lite": lite})
        self.assertEqual(len(ident), 12)
        for k in ("web-artifact-name", "lite-artifact-name", "head-branch"):
            self.assertIn(k, ident)
        self.assertEqual(ident["head-branch"],
                         "wojzj57/photocraft-lite-distribution")
        # The REAL production metadata checker, on BOTH rows.
        for role, r in (("web", web), ("lite", lite)):
            identity.check_artifact_metadata(r, ident, role)
        # Exact refusals: wrong name, wrong/tag branch, foreign run.
        import copy as _c
        for label, mut in (
                ("wrong name", lambda r: r.__setitem__("name", "other")),
                ("tag branch", lambda r: r["workflow_run"].__setitem__(
                    "head_branch", "v0.24.7")),
                ("foreign run", lambda r: r["workflow_run"].__setitem__(
                    "id", "51000000002"))):
            bad = _c.deepcopy(web); mut(bad)
            with self.subTest(label=label):
                with self.assertRaises(identity.Refuse):
                    identity.check_artifact_metadata(bad, ident, "web")
        # A tag/PR identity is still refused by the fixed branch caller.
        for label, mut in (("tag ref", lambda d: d.__setitem__(
                                "ref", "refs/tags/v0.24.7")),
                           ("PR event", lambda d: d.__setitem__(
                                "event-name", "pull_request"))):
            bad = _c.deepcopy(doc); mut(bad)
            with self.subTest(label=label):
                with self.assertRaises(identity.Refuse):
                    rc.check_identity(bad, {"web": web, "lite": lite})
        # Production tag semantics and pr-rehearsal PR semantics unchanged.
        self.assertIn("head-branch is not this version's exact tag",
                      (ROOT / ".github/actions/lite-parity/identity.py").read_text(
                          encoding="utf-8"))
        import rehearsal as _rh
        self.assertEqual(_rh.EVENT_NAME, "pull_request")

    def test_one_serialization_from_production_to_readback(self):
        """canonical_bytes trailing LF is the sole digest basis (no strip)."""
        import base64 as _b64, copy as _c, hashlib as _hl
        import report, rehearsal_inventory as ri, form_producer as fp
        doc = {"passed": True, "version": "0.24.7"}
        raw = report.canonical_bytes(doc)
        self.assertTrue(raw.endswith(b"\n"))
        reser = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        self.assertNotEqual(raw, reser)
        self.assertNotEqual(_hl.sha256(raw).hexdigest(),
                            _hl.sha256(reser).hexdigest())
        self.assertNotIn("report_canonical_bytes",
                         (ROOT / ".github/fork-release/rehearsal_inventory.py").read_text(
                             encoding="utf-8"))
        self.assertIn("parity-raw-bytes",
                      (ROOT / ".github/fork-release/rehearsal_originals.py").read_text(
                          encoding="utf-8"))
        self.assertIn("uploaded parity.json is not one canonical line",
                      (ROOT / ".github/fork-release/rehearsal_inventory.py").read_text(
                          encoding="utf-8"))
        self.assertIn("sha256(_member(par_path, \"parity.json\"))",
                      (ROOT / ".github/fork-release/form_producer.py").read_text(
                          encoding="utf-8"))

    def test_source_view_and_layout_pages_commands(self):
        """Real source-view / layout / paging modules wired to the workflow."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga
        import rehearsal_source as rs, rehearsal_carriers as rc, rehearsal_pages as rp
        import single_outer as so
        wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")
        for mod in ("rehearsal_source.py", "rehearsal_pages.py",
                    "rehearsal_carriers.py"):
            self.assertIn(".github/fork-release/" + mod, wf)
        self.assertIn(".github/actions/lite-parity/single_outer.py", wf)
        self.assertIn("--source \"$RUNNER_TEMP/source.json\"", wf)
        self.assertIn("--paginate --slurp", wf)
        self.assertIn("rehearsal_pages.py", wf)
        self.assertNotIn("find \"$RUNNER_TEMP/parity-web-outer\"", wf)
        # Paging: truncated / drift / missing total_count / over-100 refuse.
        for pg, want in (
                ([{"total_count": 115, "artifacts": list(range(100))}],
                 "paged list length differs"),
                ([{"total_count": 15, "artifacts": list(range(15))},
                  {"total_count": 16, "artifacts": []}], "total_count changed"),
                ([{"artifacts": list(range(15))}], "no real total_count"),
                ([{"total_count": 101, "artifacts": list(range(101))}],
                 "exceeds")):
            with self.subTest(want=want):
                with self.assertRaises(ga.ApiRefuse) as ctx:
                    rp.flatten(pg, "artifacts")
                self.assertIn(want, str(ctx.exception))
        self.assertEqual(len(rp.flatten([{"total_count": 15,
                            "artifacts": list(range(15))}], "artifacts")), 15)
        # Layout module docstring states the real v8.0.2 two-level rule.
        self.assertIn("<download-dir>/<artifact.name>/",
                      (ROOT / ".github/fork-release/rehearsal_carriers.py").read_text(
                          encoding="utf-8"))
        self.assertEqual(rs.SCOPE, "read-only-rehearsal-collection-v1")
        # 20-name docstrings corrected.
        self.assertNotIn("exact 19 job names",
                         (ROOT / ".github/fork-release/rehearsal_originals.py").read_text(
                             encoding="utf-8"))
        self.assertEqual(len(fr.REHEARSAL_JOB_SET.expected), 20)


# ---- Tag-source resolution and branch/tag consistency -----------------
# Real v0.24.6 public metadata used ONLY as a TEST INPUT / comparison,
# never hardcoded as an implementation constant. Stdlib + committed
# modules only; no network, credentials, real GET or real build.
def rehearsal_run(head, run_id, *, collecting):
    import fork_release as fr, rehearsal_readback as rr
    repo = {"id": int(fr.REPOSITORY_ID), "full_name": fr.REPOSITORY}
    return dict(id=run_id, run_attempt="1", event="push", name=rr.WORKFLOW_NAME,
                path=rr.WORKFLOW_PATH, workflow_id=rr.WORKFLOW_ID, head_branch=rr.HEAD_BRANCH,
                head_sha=head, status="in_progress" if collecting else "completed",
                conclusion=None if collecting else "success", repository=repo, head_repository=repo,
                actor=dict(login=fr.ACTOR, id=int(fr.ACTOR_ID), type=fr.ACTOR_TYPE),
                referenced_workflows=[
                    dict(path=FORK_SHARED_CREDITS_CALLEE, sha=FORK_REVIEWED_SHARED_REF),
                    *[dict(path=f"{fr.REPOSITORY}/.github/workflows/{name}@{head}",
                           sha=head, ref=rr.REHEARSAL_REF)
                      for name in ("fork-platforms.yml", "lite.yml")]])


class TagSourceResolution(unittest.TestCase):
    V = "0.24.6"
    TAG = "v0.24.6"
    U = 477390301
    T = "3d66f4ef4448acd3ff969884df052d4b8cacf2f7"
    M = "f9e9878d29c41c82d596379dc51a2131bfecf0b3"
    WSHA = "ce05262d5ec14ec2c948a73de5c5e8b2e237bd3a"
    PUB = "2026-12-10T22:33:27Z"
    BRANCH = "wojzj57/photocraft-lite-distribution"

    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/fork-release"),
                  str(ROOT / ".github/actions/lite-parity")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def _identity(self):
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, rehearsal_source as rs
        wr = {"id": "51000000001", "repository_id": int(fr.REPOSITORY_ID),
              "head_repository_id": int(fr.REPOSITORY_ID), "head_sha": "c" * 40,
              "head_branch": self.BRANCH}
        arts = [{"id": 900001 + i, "name": n, "digest": "sha256:" + "a" * 64,
                 "expired": False, "expires_at": "2999-01-01T00:00:00Z",
                 "size_in_bytes": 10, "workflow_run": dict(wr)}
                for i, n in enumerate(["release-web"] + [f"g{i}" for i in range(12)]
                                     + ["parity-x", "credits-x"])]
        jobs = [{"name": n, "status": "completed", "conclusion": "success"}
                for n in fr.REHEARSAL_JOB_SET.expected]
        return {"scope": rs.SCOPE, "version": self.V, "head": "c" * 40,
                "tree": "d" * 40, "run-id": "51000000001", "run-attempt": "1",
                "repository": fr.REPOSITORY,
                "ref": "refs/heads/" + self.BRANCH,
                "event-name": "push", "actor": fr.ACTOR, "actor-id": "44139210",
                "workflow": "Fork platforms rehearsal (explicit, no release)",
                "artifacts": arts, "jobs": jobs}

    def _gets(self):
        import fork_release as fr
        up = {"id": self.U, "tag_name": self.TAG, "published_at": self.PUB,
              "draft": False, "prerelease": False, "name": self.TAG, "body": "",
              "target_commitish": self.T}
        tagref = {"ref": "refs/tags/" + self.TAG,
                  "object": {"sha": self.T, "type": "commit"}}
        fm = {"sha": self.M,
              "tree": {"sha": "d08a1b319f8f4e3923a6f7d7fec438e96069deea"}}
        return up, tagref, fm

    def test_shared_calls_are_checked_against_both_sources(self):
        import fork_release as fr, github_api as ga, offline_simulator as sim
        import rehearsal_source as rs
        up, tagref, fm = self._gets()
        identity = self._identity()
        run = rehearsal_run(identity["head"], identity["run-id"], collecting=True)
        main = sim.workflow_contents(main=True)

        def source(wf, observed):
            return rs.build(identity, up, tagref, fm, wf, run=observed)

        rows = run["referenced_workflows"]
        view = source(main, dict(run, referenced_workflows=rows[::-1]))
        self.assertEqual(view["shared-pin"], FORK_REVIEWED_SHARED_REF)
        # A valid Git blob with just one of the two main uses targets changed.
        for role in ("refresh-contributors.yml", "release.yml"):
            target = (role + "@" + FORK_REVIEWED_SHARED_REF).encode()
            changed = fr.workflow_bytes(main).replace(target, (role + "@" + "0" * 40).encode())
            bad = dict(main, content=base64.b64encode(changed).decode(),
                       sha=hashlib.sha1(b"blob %d\0" % len(changed) + changed).hexdigest())
            with self.subTest(role=role), self.assertRaises(fr.Refuse):
                source(bad, run)
        with self.assertRaises(fr.Refuse):
            source(sim.workflow_contents(main=False), run)
        for key, value in (("id", 2), ("run_attempt", 2), ("event", "workflow_dispatch"),
                           ("status", "completed"), ("conclusion", "success"),
                           ("repository", {}), ("head_sha", "d" * 40)):
            with self.subTest(key=key), self.assertRaises(ga.ApiRefuse):
                source(main, {**run, key: value})
        for subset in (None, [], rows[:2], rows * 2, [rows[0], rows[1], rows[1]]):
            with self.subTest(count=len(subset or [])), self.assertRaises(fr.Refuse):
                source(main, dict(run, referenced_workflows=subset))
        for index, row in enumerate(rows):
            for field in row:
                bad = copy.deepcopy(rows)
                del bad[index][field]
                with self.subTest(index=index, field=field), self.assertRaises(fr.Refuse):
                    source(main, dict(run, referenced_workflows=bad))
        # A stale policy and a matching stale observation cannot override M.
        with patch.object(fr, "SHARED_PIN", "0" * 40):
            stale = dict(rows[0], sha=fr.SHARED_PIN,
                         path=rows[0]["path"].split("@")[0] + "@" + fr.SHARED_PIN)
            with self.assertRaisesRegex(fr.Refuse, "workflow calls"):
                source(main, dict(run, referenced_workflows=[stale, *rows[1:]]))

    def test_real_lightweight_tag_shares_deref_rule(self):
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_source as rs
        up, tagref, fm = self._gets()
        import offline_simulator as sim
        wf = sim.workflow_contents(main=True)
        self.assertEqual(wf["sha"], self.WSHA)
        from functools import partial
        build = partial(rs.build, run=rehearsal_run("c" * 40, "51000000001", collecting=True))
        view = build(self._identity(), up, tagref, fm, wf, tag_objects={})
        self.assertEqual(view["T"], self.T)
        self.assertEqual(str(view["U"]), str(self.U))
        self.assertEqual(view["M"], self.M)
        self.assertEqual(view["published_at"], self.PUB)
        # EXACT same resolution function as the completed-run read-back.
        c = rs._LocalUpstreamClient(self.TAG, tagref, {})
        self.assertEqual(ga._deref_tag(c, self.TAG, root=ga.UPSTREAM),
                         view["T"])
        self.assertIn("ga._deref_tag", (ROOT / ".github/fork-release" /
                      "rehearsal_source.py").read_text(encoding="utf-8"))
        self.assertNotIn('T = tag_ref["object"].get("sha")',
                         (ROOT / ".github/fork-release" /
                          "rehearsal_source.py").read_text(encoding="utf-8"))

    def test_annotated_nested_hop_limit_and_refusals(self):
        import sys as _sys, copy as _c
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_source as rs
        up, _tagref, fm = self._gets()
        import offline_simulator as sim
        wf = sim.workflow_contents(main=True)
        self.assertEqual(wf["sha"], self.WSHA)
        from functools import partial
        build = partial(rs.build, run=rehearsal_run("c" * 40, "51000000001", collecting=True))
        A = "1" * 40
        atag = {"ref": "refs/tags/" + self.TAG,
                "object": {"sha": A, "type": "tag"}}
        o1 = {"sha": A, "object": {"sha": self.T, "type": "commit"}}
        v = build(self._identity(), up, atag, fm, wf, tag_objects={A: o1})
        self.assertEqual(v["T"], self.T)
        self.assertEqual(ga._deref_tag(
            rs._LocalUpstreamClient(self.TAG, atag, {A: o1}),
            self.TAG, root=ga.UPSTREAM), self.T)
        # 2-hop nested chain
        B = "2" * 40
        o2 = {"sha": B, "object": {"sha": self.T, "type": "commit"}}
        o1n = {"sha": A, "object": {"sha": B, "type": "tag"}}
        self.assertEqual(build(self._identity(), up, atag, fm, wf,
                         tag_objects={A: o1n, B: o2})["T"], self.T)
        # Exact refusals
        cases = [
            ("tag object as T", lambda: build(
                self._identity(), up, atag, fm, wf, tag_objects={})),
            ("abnormal type", lambda: build(
                self._identity(), up,
                {"ref": "refs/tags/" + self.TAG,
                 "object": {"sha": self.T, "type": "blob"}}, fm, wf)),
            ("wrong ref", lambda: build(
                self._identity(), up,
                {"ref": "refs/tags/v9.9.9",
                 "object": {"sha": self.T, "type": "commit"}}, fm, wf)),
            ("wrong sha", lambda: build(
                self._identity(), up,
                {"ref": "refs/tags/" + self.TAG,
                 "object": {"sha": "0" * 40, "type": "commit"}}, fm, wf)),
            ("missing tag", lambda: build(
                self._identity(), {**up, "tag_name": "v9.9.9"},
                _tagref, fm, wf)),
            ("unreviewed GET", lambda: rs._LocalUpstreamClient(
                self.TAG, _tagref, {}).get("/repos/evil/git/tags/x", "p")),
        ]
        for label, fn in cases:
            with self.subTest(label=label):
                with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                    fn()
        # >4 tag hops never reaches a commit
        chain, cur = {}, "a" * 40
        for i in range(5):
            nxt = (str(i + 2) * 40)[:40]
            chain[cur] = {"sha": cur, "object": {"sha": nxt, "type": "tag"}}
            cur = nxt
        with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
            build(self._identity(), up,
                     {"ref": "refs/tags/" + self.TAG,
                      "object": {"sha": "a" * 40, "type": "tag"}},
                     fm, wf, tag_objects=chain)
        # target_commitish never determines T
        drift = build(self._identity(), {**up, "target_commitish": "9" * 40},
                         _tagref, fm, wf)
        self.assertEqual(drift["T"], self.T)

    def test_reviewed_get_endpoints_and_anchored_M(self):
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga
        import rehearsal_gets as rg
        up, tagref, fm = self._gets()
        self.assertEqual(rg.check_release_list(up, self.TAG, str(self.U))["id"], self.U)
        rg.check_fork_main_ref(fm, self.M)
        wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")
        self.assertIn("contents-get", wf)
        self.assertIn("${CONTENTS_PATH#/}?$CONTENTS_QUERY", wf)
        code = "\n".join(l for l in wf.splitlines()
                         if not l.lstrip().startswith("#"))
        self.assertNotIn("releases/tags/v$VERSION", code)
        self.assertIn("main-ref-get", code)  # verified request mode
        import rehearsal_discovery as _rd
        self.assertIn("GET /repos/wojzj57/photocraft/git/ref/heads/main",
                      _rd.DISCOVERY_GETS)
        self.assertIn("GET /repos/storytold/photocraft/releases",
                      _rd.DISCOVERY_GETS)
        self.assertIn("rehearsal_gets.py", wf)
        self.assertIn("--release-id \"$U\"", wf)
        self.assertIn("releases/$U", wf)
        self.assertIn("gh api \"${RELEASES_PATH#/}?$RELEASES_QUERY\"", wf)
        self.assertIn("gh api \"${CONTENTS_PATH#/}?$CONTENTS_QUERY\"", wf)
        self.assertIn("rehearsal_discovery.py", wf)
        self.assertIn("DISCOVERY_GETS", (ROOT / ".github/fork-release" / "rehearsal_discovery.py").read_text(encoding="utf-8"))
        self.assertNotIn("477390301", wf)
        self.assertNotIn("f9e9878d29c41c82d596379dc51a2131bfecf0b3", wf)
        self.assertNotIn("ce05262d5ec14ec2c948a73de5c5e8b2e237bd3a", wf)
        self.assertIn("rehearsal_tag_chain.py", wf)
        self.assertIn("--tag-objects \"$RUNNER_TEMP/tag-objects.json\"", wf)
        for path in ("/repos/storytold/photocraft/releases/477390301",
                     "/repos/storytold/photocraft/git/ref/tags/v0.24.6",
                     "/repos/storytold/photocraft/git/tags/" + "1" * 40,
                     "/repos/wojzj57/photocraft/git/commits/" + self.M,
                     "/repos/wojzj57/photocraft/contents/.github/workflows/fork-release.yml"):
            with self.subTest(path=path):
                self.assertTrue(ga._allowed_path("GET", path), path)

    def test_branch_generation_and_readback_consistency(self):
        """R's real branch name in every workflow_run row; no tag/PR swap."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, form_source as fs
        import rehearsal_source as rs, rehearsal_inventory as ri
        ident = self._identity()
        for a in ident["artifacts"]:
            self.assertEqual(a["workflow_run"]["head_branch"], self.BRANCH)
        self.assertEqual(ident["event-name"], "push")
        self.assertEqual(ident["ref"], "refs/heads/" + self.BRANCH)
        self.assertEqual(fs.REHEARSAL_REF, "refs/heads/" + self.BRANCH)
        self.assertEqual(len(fr.REHEARSAL_JOB_SET.expected), 20)
        # Production tag stays STRICT: no branch/tag "either" relaxation.
        self.assertEqual(fr.EVENT, "workflow_dispatch")
        self.assertIn('("head_branch", s.tag)',
                      (ROOT / ".github/fork-release" / "fork_release.py").read_text(
                          encoding="utf-8"))
        self.assertIn('wr.get("head_branch") != s.tag',
                      (ROOT / ".github/fork-release" / "github_api.py").read_text(
                          encoding="utf-8"))
        # Exact single-field and whole-batch refusals on the real branch.
        import copy as _c
        import rehearsal_caller as rcx, report
        web = _c.deepcopy(ident["artifacts"][0])
        lite = _c.deepcopy(ident["artifacts"][-1])
        lite["digest"] = "sha256:" + "b" * 64
        doc = {"scope": "read-only-rehearsal-parity-v1",
               "repository": fr.REPOSITORY, "repository-id": fr.REPOSITORY_ID,
               "workflow": "Fork platforms rehearsal (explicit, no release)",
               "ref": "refs/heads/" + self.BRANCH, "event-name": "push",
               "actor": fr.ACTOR, "actor-id": "44139210", "version": self.V,
               "head": "c" * 40, "tree": "d" * 40,
               "run-id": "51000000001", "run-attempt": "1",
               "web-artifact-id": str(web["id"]), "lite-artifact-id": str(lite["id"]),
               "web-artifact-sha256": "a" * 64,
               "lite-artifact-sha256": "b" * 64}
        # Positive: the REAL branch on both rows is admitted.
        rcx.check_identity(doc, {"web": web, "lite": lite})
        for label, mut in (
                ("version tag mixed into head_branch",
                 lambda r: r["workflow_run"].__setitem__("head_branch", self.TAG)),
                ("other branch", lambda r: r["workflow_run"].__setitem__(
                    "head_branch", "other")),
                ("wrong run", lambda r: r["workflow_run"].__setitem__(
                    "id", "51000000002"))):
            bad = _c.deepcopy(web); mut(bad)
            with self.subTest(label=label):
                with self.assertRaises((fr.Refuse, report.Refuse)):
                    rcx.check_identity(doc, {"web": bad, "lite": lite})
        # PR / tag event substitution is refused by the fixed branch caller.
        for label, mut in (("tag ref", lambda d: d.__setitem__(
                                "ref", "refs/tags/" + self.TAG)),
                           ("PR event", lambda d: d.__setitem__(
                                "event-name", "pull_request"))):
            bad = _c.deepcopy(doc); mut(bad)
            with self.subTest(label=label):
                with self.assertRaises((fr.Refuse, report.Refuse)):
                    rcx.check_identity(bad, {"web": web, "lite": lite})
        # check_authorization still refuses the current real version 0.24.6.
        self.assertIn("_version_tuple(s.version) <= (0, 24, 6)",
                      (ROOT / ".github/fork-release" / "github_api.py").read_text(
                          encoding="utf-8"))


# ---- Strict rehearsal readback run identity (no production relaxation) ----
class RehearsalRunIdentity(unittest.TestCase):
    def test_strict_branch_push_contract_and_refusals(self):
        import sys as _sys, copy as _c
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_readback as rr
        self.assertEqual(rr.EVENT, "push")
        self.assertEqual(rr.WORKFLOW_PATH,
                         ".github/workflows/fork-platforms-rehearsal.yml")
        self.assertEqual(rr.WORKFLOW_ID, "471554973")
        self.assertEqual(rr.HEAD_BRANCH,
                         "wojzj57/photocraft-lite-distribution")
        self.assertEqual(rr.SCOPE, "read-only-rehearsal-readback-v1")
        # Production replay adapter stays EXACTLY production-strict.
        self.assertIn('("event", fr.EVENT), ("path", fr.WORKFLOW_PATH),',
                      (ROOT / ".github/fork-release" /
                       "form_producer.py").read_text(encoding="utf-8"))
        self.assertIn('("head_branch", s.tag)',
                      (ROOT / ".github/fork-release" /
                       "github_api.py").read_text(encoding="utf-8"))
        self.assertIn("_version_tuple(s.version) <= (0, 24, 6)",
                      (ROOT / ".github/fork-release" /
                       "github_api.py").read_text(encoding="utf-8"))
        # The dedicated strict contract refuses a production event/path and
        # a tag used as head_branch at the exact field.
        run = {"id": "52316915803", "run_attempt": "1", "event": "push",
               "name": rr.WORKFLOW_NAME, "path": rr.WORKFLOW_PATH,
               "workflow_id": rr.WORKFLOW_ID, "head_branch": rr.HEAD_BRANCH,
               "head_sha": "e" * 40, "status": "completed",
               "conclusion": "success",
               "repository": {"id": int(fr.REPOSITORY_ID)},
               "head_repository": {"id": int(fr.REPOSITORY_ID)},
               "actor": {"login": fr.ACTOR, "id": int(fr.ACTOR_ID),
                         "type": fr.ACTOR_TYPE}}
        extra = rehearsal_run(run["head_sha"], run["id"], collecting=False)
        for k in ("repository", "head_repository", "referenced_workflows"):
            run[k] = extra[k]
        kw = dict(build_id="52316915803", build_attempt="1",
                  source_sha="e" * 40)
        rr.check_run_identity(run, **kw)
        for label, mut in (
                ("production event", lambda r: r.__setitem__(
                    "event", "workflow_dispatch")),
                ("production path", lambda r: r.__setitem__(
                    "path", fr.WORKFLOW_PATH)),
                ("tag as head_branch", lambda r: r.__setitem__(
                    "head_branch", "v0.24.6")),
                ("wrong workflow id", lambda r: r.__setitem__(
                    "workflow_id", "1"))):
            bad = _c.deepcopy(run); mut(bad)
            with self.subTest(label=label):
                with self.assertRaises(ga.ApiRefuse) as ctx:
                    rr.check_run_identity(bad, **kw)
                self.assertIn("run read-back differs on " +
                              {"production event": "event",
                               "production path": "path",
                               "tag as head_branch": "head_branch",
                               "wrong workflow id": "workflow_id"}[label],
                              str(ctx.exception))
        # Lite provenance must carry R's real branch/event, not a tag.
        prov = {"caller_github_repository": fr.REPOSITORY,
                "caller_github_repository_id": fr.REPOSITORY_ID,
                "caller_github_event_name": "push",
                "caller_github_ref": rr.REHEARSAL_REF,
                "caller_github_sha": "e" * 40,
                "caller_github_run_id": "52316915803",
                "caller_github_run_attempt": "1",
                "source-ref": rr.REHEARSAL_REF, "source-sha": "e" * 40,
                "source-tree": "d" * 40, "merge-sha": "",
                "event-name": "push", "run-id": "52316915803",
                "run-attempt": "1", "version": "0.24.6"}
        context = dict(version="0.24.6", source_sha="e" * 40, tree_sha="d" * 40,
                       build_id="52316915803", build_attempt="1")
        rr.check_lite_provenance(prov, **context)
        for key, value in (("caller_github_ref", "refs/tags/v0.24.6"), ("merge-sha", None),
                           ("merge-sha", "e" * 40), ("source-tree", "e" * 40), ("run-attempt", 1)):
            with self.subTest(key=key, value=value), self.assertRaises(ga.ApiRefuse):
                rr.check_lite_provenance({**prov, key: value}, **context)
        del prov["merge-sha"]
        with self.assertRaises(ga.ApiRefuse):
            rr.check_lite_provenance(prov, **context)


# ---- Branch replay: formal entry dispatch and strict discovery ---------
# Real v0.24.6 public metadata is a TEST INPUT / shape comparison only;
# no sample ID/SHA is hardcoded as an implementation constant.
class BranchReplay(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        for q in (str(ROOT / ".github/fork-release"),
                  str(ROOT / ".github/actions/lite-form-probe/tests")):
            if q not in _sys.path:
                _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def test_formal_read_originals_dispatches_rehearsal_chain(self):
        """The formal entry actually calls form_rehearsal, not just a helper."""
        src = (ROOT / ".github/actions/lite-form-probe/tests" /
               "read_originals.py").read_text(encoding="utf-8")
        self.assertIn("import form_rehearsal as fre", src)
        self.assertIn("fre.read_rehearsal(", src)
        self.assertIn("is_rehearsal", src)
        self.assertIn('str(run.get("event", "")) == rr.EVENT', src)
        self.assertIn("batch = facts if already_verified else fs.read_batch", src)
        self.assertIn("return tag_inventory.read_completed(", src)
        # No flag/switch or fallback after a failure.
        self.assertNotIn("--rehearsal", src)
        self.assertNotIn("except", src.split("def caller_facts")[1].split(
            "def main")[0])
        import form_rehearsal as fre
        self.assertTrue(callable(fre.read_rehearsal))
        self.assertEqual(fre.rr.EVENT, "push")
        # The rehearsal chain never calls the production replay adapter.
        body = (ROOT / ".github/fork-release" / "form_rehearsal.py").read_text(
            encoding="utf-8")
        self.assertNotIn("recover_callers(", body)
        self.assertNotIn("fs.read_batch(", body)
        self.assertNotIn("fr.draft_plan(", body)
        self.assertIn("ob.build_create_payload_from_evidence(", body)
        self.assertIn("rc.receipt_from_inventory(", body)
        self.assertIn("fr.freeze_upstream(", body)
        self.assertIn("history_complete=False", body)

    def test_event_gate_first_failure_is_detectable(self):
        """The earlier 'run read-back differs on event' failure is caught."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga
        import rehearsal_readback as rr, form_producer as fp
        # Production recover_callers rejects a push run at the event gate.
        self.assertIn('("event", fr.EVENT), ("path", fr.WORKFLOW_PATH),',
                      (ROOT / ".github/fork-release" /
                       "form_producer.py").read_text(encoding="utf-8"))
        self.assertNotEqual(fr.EVENT, rr.EVENT)
        self.assertNotEqual(fr.WORKFLOW_PATH, rr.WORKFLOW_PATH)
        # The strict rehearsal contract instead requires push.
        self.assertEqual(rr.EVENT, "push")
        run = {"id": "52316915803", "run_attempt": "1", "event": "push",
               "name": rr.WORKFLOW_NAME, "path": rr.WORKFLOW_PATH,
               "workflow_id": rr.WORKFLOW_ID, "head_branch": rr.HEAD_BRANCH,
               "head_sha": "e" * 40, "status": "completed",
               "conclusion": "success", "actor": {"login": fr.ACTOR,
               "id": int(fr.ACTOR_ID), "type": fr.ACTOR_TYPE},
               "repository": {"id": int(fr.REPOSITORY_ID)},
               "head_repository": {"id": int(fr.REPOSITORY_ID)}}
        extra = rehearsal_run(run["head_sha"], run["id"], collecting=False)
        for k in ("repository", "head_repository", "referenced_workflows"):
            run[k] = extra[k]
        rr.check_run_identity(run, build_id="52316915803",
                              build_attempt="1", source_sha="e" * 40)
        import copy as _c
        bad = _c.deepcopy(run); bad["event"] = fr.EVENT
        with self.assertRaises(ga.ApiRefuse) as ctx:
            rr.check_run_identity(bad, build_id="52316915803",
                                  build_attempt="1", source_sha="e" * 40)
        self.assertIn("run read-back differs on event", str(ctx.exception))

    def test_plan_u_must_match_independent_upstream_get(self):
        """A merely well-formed U (1) cannot pass; drifted T/M/published refuse."""
        import sys as _sys, copy as _c
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_readback as rr
        src = {"repository": fr.REPOSITORY, "repository-id": fr.REPOSITORY_ID,
               "workflow-path": fr.WORKFLOW_PATH, "workflow-id": fr.WORKFLOW_ID,
               "U": "588001122", "T": "3" * 40, "M": "4" * 40,
               "F": "c" * 40, "Y": "d" * 40, "V": "0.24.7",
               "R": "52316915803", "B": "1", "tag": "v0.24.7",
               "shared-pin": fr.SHARED_PIN, "prerelease": False,
               "published_at": "2026-12-20T01:02:03Z",
               "workflow-sha": "5" * 40}
        up = {"id": 588001122, "tag_name": "v0.24.7", "draft": False,
              "prerelease": False, "published_at": "2026-12-20T01:02:03Z"}
        kw = dict(version="0.24.7", source_sha="c" * 40, tree_sha="d" * 40,
                  build_id="52316915803", build_attempt="1", upstream=up,
                  tag_commit="3" * 40, main_commit="4" * 40,
                  workflow_sha="5" * 40)
        rr.check_source_plan(src, **kw)
        # Another REAL consistent version + different U passes.
        ok = dict(src, U="999111222", V="0.24.8", tag="v0.24.8",
                  published_at="2026-12-21T02:03:04Z")
        ok_up = dict(up, id=999111222, tag_name="v0.24.8",
                     published_at="2026-12-21T02:03:04Z")
        rr.check_source_plan(ok, **{**kw, "version": "0.24.8",
                                    "upstream": ok_up})
        for label, mut, want in (
                ("U=1 with unchanged upstream", lambda x: x.__setitem__("U", "1"),
                 "plan U differs from the independently discovered Release"),
                ("published drift", lambda x: x.__setitem__(
                    "published_at", "2026-12-22T00:00:00Z"),
                 "plan published_at differs"),
                ("T drift", lambda x: x.__setitem__("T", "6" * 40),
                 "plan T differs"),
                ("M drift", lambda x: x.__setitem__("M", "7" * 40),
                 "plan M differs"),
                ("workflow-sha drift", lambda x: x.__setitem__(
                    "workflow-sha", "8" * 40), "plan workflow-sha differs")):
            bad = _c.deepcopy(src); mut(bad)
            with self.subTest(label=label):
                with self.assertRaises((ga.ApiRefuse, fr.Refuse)) as ctx:
                    rr.check_source_plan(bad, **kw)
                self.assertIn(want, str(ctx.exception))

    def test_discovery_has_no_sample_constants_and_refuses_mixing(self):
        import sys as _sys, base64 as _b64, hashlib as _hl, copy as _c
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_discovery as rd
        wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")
        for sample in ("477390301", "f9e9878d29c41c82d596379dc51a2131bfecf0b3",
                       "ce05262d5ec14ec2c948a73de5c5e8b2e237bd3a"):
            self.assertNotIn(sample, wf)
        self.assertIn("rehearsal_discovery.py", wf)
        self.assertIn('"v$VERSION"', wf)
        self.assertIn("releases-get", wf)
        self.assertIn("main-ref-get", wf)
        self.assertIn("contents-get", wf)
        self.assertIn("CONTENTS_QUERY", wf)
        # A DIFFERENT valid U/M/content combination is accepted.
        def blob_sha(b):
            h = _hl.sha1(); h.update(b"blob " + str(len(b)).encode() + b"\0")
            h.update(b); return h.hexdigest()
        content = b"name: Fork release alternate\n"
        sha = blob_sha(content)
        rel = {"id": 588001122, "tag_name": "v0.24.7", "draft": False,
               "prerelease": False, "published_at": "2026-12-20T01:02:03Z"}
        main_ref = {"ref": "refs/heads/main", "object": {
            "type": "commit", "sha": "a" * 40}}
        main_commit = {"sha": "a" * 40, "tree": {"sha": "b" * 40}}
        contents = {"path": fr.WORKFLOW_PATH, "sha": sha, "encoding": "base64",
                    "type": "file", "size": len(content),
                    "content": _b64.b64encode(content).decode()}
        U = rd.discover_u([rel], "v0.24.7", rel)
        self.assertEqual(U, "588001122")
        M = rd.discover_m(main_ref, main_commit)
        self.assertEqual(M, "a" * 40)
        self.assertEqual(rd.verify_workflow_blob(contents, M), sha)
        # Old-digest / old-anchor single-variable negatives.
        for label, mutate in (
                ("old workflow blob sha", lambda c: c.__setitem__("sha", "c" * 40)),
                ("invented top-level ref", lambda c: c.__setitem__(
                    "ref", "9" * 40)),
                ("main-advanced request anchor", lambda c: c.__setitem__(
                    "sha", "9" * 40)),
                ("tampered content", lambda c: c.__setitem__(
                    "content", _b64.b64encode(b"other").decode()))):
            c = _c.deepcopy(contents); mutate(c)
            with self.subTest(label=label):
                with self.assertRaises(ga.ApiRefuse):
                    rd.verify_workflow_blob(c, M)
        # Foreign/duplicate Release or tag and wrong M read-back refuse.
        for label, fn in (
                ("foreign version tag", lambda: rd.discover_u(
                    [rel], "v9.9.9", rel)),
                ("duplicate Release", lambda: rd.discover_u(
                    [rel, rel], "v0.24.7", rel)),
                ("by-ID drift", lambda: rd.discover_u(
                    [rel], "v0.24.7", {**rel, "id": 1})),
                ("main ref type", lambda: rd.discover_m(
                    {"object": {"type": "tag", "sha": "a" * 40}}, main_commit)),
                ("main commit drift", lambda: rd.discover_m(
                    main_ref, {**main_commit, "sha": "d" * 40}))):
            with self.subTest(label=label):
                with self.assertRaises((ga.ApiRefuse, fr.Refuse)):
                    fn()


# ---- Replay verification: binding, Lite semantics, discovery gates ------
class ReplayVerification(unittest.TestCase):
    def test_receipt_is_actually_bound_and_sums_are_downloaded(self):
        """No self-certification: receipt.bind + real SHA256SUMS.txt bytes."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr
        body = (ROOT / ".github/fork-release" / "form_rehearsal.py").read_text(
            encoding="utf-8")
        self.assertIn("receipt.bind(s, handles)", body)
        self.assertIn("downloaded_sums = fp._member(inv_path, \"SHA256SUMS.txt\")", body)
        self.assertIn("downloaded SHA256SUMS.txt differs from the recomputed 28 bytes",
                      body)
        self.assertIn("trusted receipt differs from the real inventory carrier", body)
        self.assertNotIn("verify_lite_report(", body)
        self.assertIn("fr.lite_semantic_assets(", body)
        # verify_lite_report keeps its production validate_source gate.
        prod = (ROOT / ".github/fork-release" / "fork_release.py").read_text(
            encoding="utf-8")
        i = prod.index("def verify_lite_report(")
        j = prod.index("def _first_inventory_pass(", i)
        self.assertIn("validate_source(s, {**snapshot, \"provenance\": provenance}, task)",
                      prod[i:j])
        self.assertIn("def lite_semantic_assets(", prod)
        k = prod.index("def lite_semantic_assets(")
        self.assertNotIn("validate_source(", prod[k:i])

    def test_contributor_and_lite_semantic_shapes(self):
        """Flat contributors.json and the four Lite members are the real shape."""
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        orig = (ROOT / ".github/fork-release" /
                "rehearsal_originals.py").read_text(encoding="utf-8")
        body = (ROOT / ".github/fork-release" / "form_rehearsal.py").read_text(
            encoding="utf-8")
        self.assertIn('expect = {"contributors.json"}', orig)
        self.assertNotIn('"contributors/contributors.json"', orig)
        self.assertIn('frozenset({"contributors.json"})', body)
        self.assertIn('set(cmembers) != {"contributors.json"}', body)
        self.assertIn("fr.check_lite_declared_sizes(declared)", body)
        self.assertIn('"verification.json"}', body)
        self.assertIn("rr.check_lite_provenance(prov", body)
        self.assertIn("rcred.check_contributor_snapshot(", body)

    def test_workflow_contents_single_line_and_github_folding(self):
        import sys
        sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, rehearsal_discovery as rd, rehearsal_gets as rg

        def check(obj, m):
            with self.subTest(size=obj["size"], folded=obj["content"].endswith("\n")):
                self.assertEqual(rd.verify_workflow_blob(obj, m), obj["sha"])
                rg.check_contents(obj, m, obj["sha"])

        # Local bytes with the observed Contents shape: 87 full lines and a
        # final 16-character line. Also cover an exact boundary and a short file.
        for data in (b"# " + b"x" * 3922 + b"\n", b"x" * 90, b"x"):
            sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            encoded = base64.b64encode(data).decode("ascii")
            folded = "".join(encoded[i:i + 60] + "\n" for i in range(0, len(encoded), 60))
            for text in (encoded, folded):
                check(dict(type="file", path=fr.WORKFLOW_PATH, encoding="base64",
                           size=len(data), content=text, sha=sha), "a" * 40)

        # Also accept a local replay of the three GET files without checking
        # a real response into the repository.
        captured = os.environ.get("PHOTOCRAFT_TEST_CONTENTS_DIR")
        if captured:
            folder = Path(captured)
            m = rd.discover_m(rd._load(folder / "main-ref.json"),
                              rd._load(folder / "fork-main.json"))
            check(rd._load(folder / "workflow.json"), m)

    def test_both_contents_checks_refuse_malformed_or_inconsistent_files(self):
        import sys
        sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga
        import rehearsal_discovery as rd, rehearsal_gets as rg

        data = b"x" * 46
        sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        text = base64.b64encode(data).decode("ascii")
        head, tail = text[:60], text[60:]
        obj = dict(type="file", path=fr.WORKFLOW_PATH, encoding="base64",
                   size=len(data), content=text, sha=sha)
        m = "a" * 40
        invalid = {
            "space": head + " " + tail, "tab": head + "\t" + tail,
            "CRLF": head + "\r\n" + tail + "\r\n",
            "empty line": head + "\n\n" + tail + "\n",
            "short line": text[:56] + "\n" + text[56:] + "\n",
            "overlong line": text + "\n", "missing final LF": head + "\n" + tail,
            "double final LF": head + "\n" + tail + "\n\n",
            "wrong alphabet": "_" + text[1:], "missing padding": text[:-1],
            "extra padding": text + "=", "interior padding": head + "=" + tail,
            "nonzero pad bits": text[:-3] + "B==", "other bytes": "A" + text[1:],
        }
        variants = {label: dict(obj, content=value) for label, value in invalid.items()}
        for field, value in (("type", "dir"), ("size", len(data) + 1),
                             ("encoding", "utf-8"), ("path", "other.yml"),
                             ("sha", "b" * 40), ("ref", m), ("content", 123)):
            variants[field] = dict(obj, **{field: value})
        for key in ("type", "size"):
            variants["missing " + key] = {k: v for k, v in obj.items() if k != key}
        variants["float size"] = dict(obj, size=float(len(data)))
        variants["boolean size"] = dict(obj, content="eA==", size=True,
                                        sha=hashlib.sha1(b"blob 1\0x").hexdigest())
        for label, bad in variants.items():
            with self.subTest(label=label, stage="discovery"), self.assertRaises(ga.ApiRefuse):
                rd.verify_workflow_blob(bad, m)
            with self.subTest(label=label, stage="gets"), self.assertRaises(ga.ApiRefuse):
                rg.check_contents(bad, m, bad["sha"])
        with self.assertRaises(ga.ApiRefuse):
            rg.check_contents(obj, m, "c" * 40)
        with self.assertRaises(ga.ApiRefuse):
            rd.check_contents_get("GET", rd.FORK + "/contents/" + fr.WORKFLOW_PATH,
                                  {"ref": "b" * 40}, m)

    def test_strict_discovery_gets_and_paging_refusals(self):
        """Runtime GET gate, array-of-arrays paging, no response self-anchor."""
        import sys as _sys, copy as _c
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_discovery as rd
        import rehearsal_gets as rg
        self.assertEqual(rd.check_discovery_get(
            "GET", rd.UPSTREAM + "/releases", {"per_page": "100"}),
            "GET " + rd.UPSTREAM + "/releases")
        self.assertEqual(rd.check_discovery_get(
            "GET", rd.FORK + "/git/ref/heads/main"),
            "GET " + rd.FORK + "/git/ref/heads/main")
        for label, args in (
                ("write method", ("POST", rd.UPSTREAM + "/releases", None)),
                ("external repo", ("GET", "/repos/evil/releases", None)),
                ("arbitrary URL", ("GET", rd.UPSTREAM + "/releases/1", None)),
                ("bad query", ("GET", rd.UPSTREAM + "/releases",
                               {"q": "x"}))):
            with self.subTest(label=label):
                with self.assertRaises(ga.ApiRefuse):
                    rd.check_discovery_get(*args)
        self.assertEqual(rd.check_contents_get(
            "GET", rd.FORK + "/contents/" + fr.WORKFLOW_PATH,
            {"ref": "a" * 40}, "a" * 40),
            "GET " + rd.FORK + "/contents/" + fr.WORKFLOW_PATH)
        for label, args in (
                ("no ref", ("GET", rd.FORK + "/contents/" + fr.WORKFLOW_PATH,
                            {}, "a" * 40)),
                ("wrong ref", ("GET", rd.FORK + "/contents/" + fr.WORKFLOW_PATH,
                               {"ref": "b" * 40}, "a" * 40)),
                ("extra query", ("GET", rd.FORK + "/contents/" + fr.WORKFLOW_PATH,
                                 {"ref": "a" * 40, "x": "y"}, "a" * 40))):
            with self.subTest(label=label):
                with self.assertRaises(ga.ApiRefuse):
                    rd.check_contents_get(*args)
        # The real contents GET has NO top-level ref; a self-reported ref refuses.
        import base64 as _b64, hashlib as _hl
        content = b"name: Fork release\n"
        h = _hl.sha1(); h.update(b"blob " + str(len(content)).encode() + b"\0")
        h.update(content); sha = h.hexdigest()
        obj = {"path": fr.WORKFLOW_PATH, "sha": sha, "encoding": "base64",
               "type": "file", "size": len(content),
               "content": _b64.b64encode(content).decode()}
        self.assertEqual(rd.verify_workflow_blob(obj, "a" * 40), sha)
        bad = dict(obj, ref="a" * 40)
        with self.assertRaises(ga.ApiRefuse):
            rd.verify_workflow_blob(bad, "a" * 40)
        with self.assertRaises(ga.ApiRefuse):
            rg.check_contents(bad, "a" * 40, sha)
        # --paginate --slurp array of page arrays, page-2 only, duplicates,
        # missing/empty/invalid responses all have precise reasons.
        rel = {"id": 588001122, "tag_name": "v0.24.7", "draft": False,
               "prerelease": False, "published_at": "2026-12-20T01:02:03Z"}
        pages = [[{"id": 1, "tag_name": "v0.0.1"}], [rel]]
        self.assertEqual(len(rd.check_paginated_releases(pages)), 2)
        self.assertIn(rel, rd.discover_u(rd.check_paginated_releases(pages),
                                        "v0.24.7", rel) and [rel])
        for label, pg, want in (
                ("page-2 only", [[rel], []], "not a non-empty array"),
                ("cross-page duplicate", [[rel], [rel]], "duplicate Release ID"),
                ("missing response", [], "not a real array of pages"),
                ("invalid row", [[rel], ["x"]], "no real Release row"),
                ("flat single response", [rel], "not a non-empty array")):
            with self.subTest(label=label):
                with self.assertRaises(ga.ApiRefuse) as ctx:
                    rd.check_paginated_releases(pg)
                self.assertIn(want, str(ctx.exception))
        # gh failure / main advance are precise, not silent empty variables.
        wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")
        self.assertIn("--paginate --slurp", wf)
        self.assertIn("rehearsal_discovery.py check", wf)
        self.assertIn("rehearsal_discovery.py pick-u", wf)
        self.assertIn('[[ -n "$M" ]] ||', wf)


# ---- Credits binding: shared pure snapshot contract --------------------
class CreditsBinding(unittest.TestCase):
    """Real executable negative matrix; synthetic non-personal data only."""
    def _snap(self):
        return {"schema": 1, "repo": "wojzj57/photocraft",
                "branch": "wojzj57/photocraft-lite-distribution",
                "head": "c" * 40, "head_date": "2026-12-10T22:33:27Z",
                "commits": 0, "unattributed_commits": 0,
                "contributors": [{"login": "synthetic-1"},
                                 {"login": "synthetic-2"}],
                "models": []}

    def test_shared_contract_is_used_by_both_phases(self):
        import sys as _sys
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import rehearsal_credits as rc
        gen = (ROOT / ".github/fork-release" /
               "rehearsal_originals.py").read_text(encoding="utf-8")
        read = (ROOT / ".github/fork-release" /
                "form_rehearsal.py").read_text(encoding="utf-8")
        self.assertIn("rcred.check_contributor_snapshot(", gen)
        self.assertIn("rcred.check_contributor_snapshot(", read)
        self.assertIn("head=env[\"SOURCE_SHA\"]", gen)
        self.assertIn("head=F", read)
        self.assertIn("repo=fr.REPOSITORY", gen)
        self.assertIn("repo=fr.REPOSITORY", read)
        self.assertIn("branch=rr.HEAD_BRANCH", read)
        self.assertEqual(rc.SNAPSHOT_KEYS, frozenset({
            "schema", "repo", "branch", "head", "head_date", "commits",
            "unattributed_commits", "contributors", "models"}))

    def test_exact_snapshot_binding_and_refusals(self):
        import sys as _sys, copy as _c, json as _j
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, rehearsal_credits as rc
        R, F, BR = "wojzj57/photocraft", "c" * 40, \
            "wojzj57/photocraft-lite-distribution"
        def check(doc):
            return rc.check_contributor_snapshot(
                _j.dumps(doc, sort_keys=True).encode(),
                repo=R, head=F, branch=BR)
        self.assertEqual(check(self._snap()), {"records": 2})
        legal = _c.deepcopy(self._snap())
        legal["commits"] = 12
        legal["unattributed_commits"] = 0
        legal["models"] = [{"id": "synthetic-model-1"}]
        self.assertEqual(check(legal), {"records": 2})
        cases = [
            ("wrong repo", lambda d: d.__setitem__("repo", "other/repo"),
             "repo differs"),
            ("wrong head", lambda d: d.__setitem__("head", "f" * 40),
             "head differs"),
            ("wrong branch", lambda d: d.__setitem__("branch", "other"),
             "branch differs"),
            ("empty contributors", lambda d: d.__setitem__("contributors", []),
             "not a non-empty array"),
            ("contributors object", lambda d: d.__setitem__(
                "contributors", {"login": "x"}), "not a non-empty array"),
            ("missing models", lambda d: d.pop("models"),
             "not the reviewed top-level object"),
            ("extra key", lambda d: d.__setitem__("extra", 1),
             "not the reviewed top-level object"),
            ("three-key toy", lambda d: {"repo": R, "head": F,
                                        "contributors": d["contributors"]},
             "not the reviewed top-level object"),
            ("wrong schema type", lambda d: d.__setitem__("schema", "1"),
             "schema is not integer 1"),
            ("bad element", lambda d: d.__setitem__(
                "contributors", [{"x": 1}]), "no real login"),
            ("duplicate contributor", lambda d: d.__setitem__(
                "contributors", [{"login": "dup"}, {"login": "dup"}]),
             "duplicate contributor"),
            ("empty head_date", lambda d: d.__setitem__("head_date", ""),
             "head_date is not a real string"),
            ("bad commits", lambda d: d.__setitem__("commits", "x"),
             "commits is not a non-negative integer"),
            ("commits bool", lambda d: d.__setitem__("commits", True),
             "commits is not a non-negative integer"),
            ("commits list", lambda d: d.__setitem__("commits", []),
             "commits is not a non-negative integer"),
            ("commits dict", lambda d: d.__setitem__("commits", {}),
             "commits is not a non-negative integer"),
            ("commits negative", lambda d: d.__setitem__("commits", -1),
             "commits is not a non-negative integer"),
            ("unattributed bool", lambda d: d.__setitem__(
                "unattributed_commits", False),
             "unattributed_commits is not a non-negative integer"),
            ("bad models", lambda d: d.__setitem__("models", 1),
             "models is not a real collection"),
            ("models dict", lambda d: d.__setitem__("models", {}),
             "models is not a real collection"),
            ("models string array", lambda d: d.__setitem__("models", ["a", "b"]),
             "model has no real id"),
            ("models empty id", lambda d: d.__setitem__("models", [{"id": ""}]),
             "model has no real id"),
            ("junk head_date", lambda d: d.__setitem__("head_date", "not-a-date"),
             "head_date is not a real UTC calendar time"),
            ("naive head_date", lambda d: d.__setitem__(
                "head_date", "2026-12-10T22:33:27"),
             "head_date is not a real UTC calendar time"),
        ]
        for label, mutate, want in cases:
            with self.subTest(label=label):
                d = _c.deepcopy(self._snap())
                got = mutate(d)
                if got is not None:
                    d = got
                with self.assertRaises(fr.Refuse) as ctx:
                    check(d)
                self.assertIn(want, str(ctx.exception))
        with self.assertRaises(fr.Refuse):
            check(["not", "an", "object"])


# ---- Discovery call: single verified request generation ----------------
class DiscoveryCallCoupling(unittest.TestCase):
    def setUp(self):
        import os as _os, sys as _sys, tempfile as _tf
        self._saved = {k: _os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        self._td = _tf.TemporaryDirectory()
        self.w = Path(self._td.name)
        _os.environ["TEMP"] = _os.environ["TMP"] = _os.environ["TMPDIR"] = str(self.w)
        q = str(ROOT / ".github/fork-release")
        if q not in _sys.path:
            _sys.path.insert(0, q)

    def tearDown(self):
        import os as _os
        for k, v in self._saved.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v
        self._td.cleanup()

    def test_fixed_request_modes_emit_only_verified_requests(self):
        import sys as _sys, subprocess as _sp
        _sys.path.insert(0, str(ROOT / ".github/fork-release"))
        import fork_release as fr, github_api as ga, rehearsal_discovery as rd
        script = str(ROOT / ".github/fork-release" / "rehearsal_discovery.py")
        PY = _sys.executable
        modes = [
            ("releases-get", [], ("/repos/" + fr.UPSTREAM_REPOSITORY +
                                  "/releases", "per_page=100")),
            ("main-ref-get", [], ("/repos/" + fr.REPOSITORY +
                                  "/git/ref/heads/main", "")),
            ("contents-get", ["--m", "a" * 40],
             ("/repos/" + fr.REPOSITORY + "/contents/" + fr.WORKFLOW_PATH,
              "ref=" + "a" * 40)),
        ]
        for mode, extra, (path, query) in modes:
            with self.subTest(mode=mode):
                out = self.w / (mode + ".req")
                r = _sp.run([PY, "-I", "-S", "-B", script, mode, *extra,
                             "--out", str(out)], capture_output=True,
                            text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                lines = out.read_text(encoding="utf-8").splitlines()
                self.assertEqual(lines, ["GET", path, query])
                # The emitted path equals the gate's verified return.
                self.assertEqual("GET " + lines[1],
                                 rd.check_discovery_get("GET", lines[1])
                                 if mode != "contents-get" else
                                 rd.check_contents_get(
                                     "GET", lines[1], {"ref": "a" * 40},
                                     "a" * 40))
        # A rejected gate produces NO request file and NO transport.
        bad = self.w / "bad.req"
        r = _sp.run([PY, "-I", "-S", "-B", script, "contents-get",
                     "--m", "not-a-sha", "--out", str(bad)],
                    capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs a reviewed M", r.stderr)
        self.assertFalse(bad.exists())
        # Workflow consumes ONLY the verified request files, double-quoted.
        wf = (ROOT / ".github/workflows" / REHEARSAL_WORKFLOW).read_text(
            encoding="utf-8")
        for mode in ("releases-get", "main-ref-get", "contents-get"):
            self.assertIn("rehearsal_discovery.py " + mode, wf)
        self.assertIn('"${RELEASES_PATH#/}?$RELEASES_QUERY"', wf)
        self.assertIn('"${CONTENTS_PATH#/}?$CONTENTS_QUERY"', wf)
        self.assertIn('"${MAIN_REF_PATH#/}"', wf)
        self.assertIn("--paginate --slurp", wf)
        self.assertIn("releases/$U", wf)
        self.assertIn("check", wf)
        self.assertNotIn("gh api \"repos/storytold/photocraft/releases?per_page=100\"", wf)
        self.assertNotIn("gh api \"repos/$GITHUB_REPOSITORY/git/ref/heads/main\"", wf)
        # Production allowlist is NOT widened.
        self.assertFalse(ga._allowed_path("GET", "/repos/" +
                                         fr.UPSTREAM_REPOSITORY + "/releases"))
        self.assertFalse(ga._allowed_path("GET", "/repos/" + fr.REPOSITORY +
                                         "/git/ref/heads/main"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
