"""Offline control logic: candidate identity, strict JSON, REST metadata.

Synthetic data only. No network, no GitHub token, no real artifact.
"""

import unittest

from helpers import canonical_report, report_bytes, sha256

import identity

BASE = {
    "version": "0.24.6",
    "head": "f" * 40,
    "tree": "e" * 40,
    "run-id": "48695652290",
    "run-attempt": "1",
    "head-branch": "v0.24.6",
    "web-artifact-id": "900001",
    "lite-artifact-id": "900002",
    "web-artifact-sha256": "a" * 64,
    "lite-artifact-sha256": "b" * 64,
}


def values(**overrides):
    d = dict(BASE)
    d.update(overrides)
    return d


def meta(role, **overrides):
    a = {
        "id": "900001" if role == "web" else "900002",
        "name": "release-web" if role == "web" else "lite-0.24.6-ffffffffffff-48695652290-1",
        "expired": False,
        "size_in_bytes": 12345,
        "digest": "sha256:" + ("a" * 64 if role == "web" else "b" * 64),
        "expires_at": "2026-12-25T00:00:00Z",
        "workflow_run": {"id": "48695652290", "head_sha": "f" * 40,
                         "head_branch": "v0.24.6", "repository_id": "1416703228",
                         "head_repository_id": "1416703228"},
    }
    a.update(overrides)
    return a


class TestIdentity(unittest.TestCase):
    def test_parses_and_derives_exact_artifact_and_zip_names(self):
        got = identity.parse_identity(values())
        self.assertEqual(got["web-zip-name"], "photocraft-web-0.24.6.zip")
        self.assertEqual(got["lite-zip-name"], "photocraft-lite-0.24.6.zip")
        self.assertEqual(got["lite-artifact-name"],
                         "lite-0.24.6-ffffffffffff-48695652290-1")
        self.assertEqual(got["web-artifact-name"], "release-web")

    def test_rejects_missing_or_badly_typed_identity(self):
        for bad in ({k: v for k, v in values().items() if k != "head"},
                    values(**{"head": "F" * 40}), values(**{"tree": "x"}),
                    values(**{"run-id": "01"}), values(**{"run-attempt": "0"}),
                    values(**{"version": "0.24.6; rm -rf /"}),
                    values(**{"web-artifact-id": "latest"}),
                    values(**{"lite-artifact-sha256": "sha256:" + "a" * 64}),
                    values(**{"head-branch": "v0.24.6\n"})):
            with self.subTest(bad=bad), self.assertRaises(identity.Refuse):
                identity.parse_identity(bad)

    def test_explicit_artifact_names_must_equal_derived_ones(self):
        with self.assertRaises(identity.Refuse):
            identity.parse_identity(values(**{"lite-artifact-name": "lite-other"}))
        with self.assertRaises(identity.Refuse):
            identity.parse_identity(values(**{"web-artifact-name": "release-windows-x64"}))
        got = identity.parse_identity(values(**{
            "web-artifact-name": "release-web",
            "lite-artifact-name": "lite-0.24.6-ffffffffffff-48695652290-1",
            "web-zip-name": "photocraft-web-0.24.6.zip",
            "lite-zip-name": "photocraft-lite-0.24.6.zip"}))
        self.assertEqual(got["web-artifact-name"], "release-web")

    def test_distinct_web_and_lite_ids_and_digests(self):
        with self.assertRaises(identity.Refuse):
            identity.parse_identity(values(**{"lite-artifact-id": "900001"}))
        with self.assertRaises(identity.Refuse):
            identity.parse_identity(values(**{"lite-artifact-sha256": "a" * 64}))


class TestStrictJson(unittest.TestCase):
    def test_accepts_canonical_json(self):
        doc = identity.json_loads(report_bytes(canonical_report()).decode())
        self.assertIs(doc["passed"], True)

    def test_rejects_duplicate_keys(self):
        raw = '{"passed":true,"passed":false}'
        with self.assertRaises(identity.Refuse):
            identity.json_loads(raw)

    def test_rejects_non_object_top_level_and_trailing_content(self):
        for raw in ("[]", "null", '{"a":1}{"b":2}', '"text"'):
            with self.subTest(raw=raw), self.assertRaises(identity.Refuse):
                identity.json_loads(raw)


class TestArtifactMetadata(unittest.TestCase):
    def test_accepts_matching_web_and_lite_metadata(self):
        ident = identity.parse_identity(values())
        identity.check_artifact_metadata(meta("web"), ident, "web")
        identity.check_artifact_metadata(meta("lite"), ident, "lite")

    def test_rejects_cross_run_commit_repo_or_expired_artifact(self):
        ident = identity.parse_identity(values())
        wrong = [
            meta("web", id="900003"),
            meta("web", name="web-site-unoptimized"),
            meta("web", expired=True),
            meta("web", size_in_bytes=0),
            meta("web", digest="sha256:" + "c" * 64),
            meta("web", expires_at=None),
            meta("web", workflow_run={**meta("web")["workflow_run"], "id": "1"}),
            meta("web", workflow_run={**meta("web")["workflow_run"], "head_sha": "a" * 40}),
            meta("web", workflow_run={**meta("web")["workflow_run"], "head_branch": "main"}),
            meta("web", workflow_run={**meta("web")["workflow_run"], "repository_id": "1"}),
        ]
        for m in wrong:
            with self.subTest(m=m), self.assertRaises(identity.Refuse):
                identity.check_artifact_metadata(m, ident, "web")

    def test_lite_metadata_cannot_use_web_identity(self):
        ident = identity.parse_identity(values())
        with self.assertRaises(identity.Refuse):
            identity.check_artifact_metadata(meta("web"), ident, "lite")

    def test_bare_digest_and_sha_helper(self):
        self.assertEqual(identity.bare_digest("sha256:" + "a" * 64), "a" * 64)
        with self.assertRaises(identity.Refuse):
            identity.bare_digest("sha256:xyz")
        self.assertEqual(sha256(b"abc"),
                         "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")


if __name__ == "__main__":
    unittest.main()
