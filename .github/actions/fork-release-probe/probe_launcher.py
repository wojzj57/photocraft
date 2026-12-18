"""Reviewed fixed launcher for the no-publish read-only GET probe.

Scheme A: this file is committed at the reviewed fixed path in the same-tree
event merge P. Its byte digest is checked by the composite before the probe
entry loads it by absolute path with `-I -S -B`. It never constructs a client,
write transport, second HTTP implementation or socket of its own: it returns
the audited `ga.urllib_sender`, wrapped by a thin *pre-send* assertion.

The wrapper refuses non-GET requests, bodies, paths outside this run's literal
GET shapes, every POST endpoint, signed URLs reached outside
`download_archive`, and cross-host requests carrying Authorization. The frozen
adapter still governs its own allowlist, redirect budget and redacted CallLog;
this is an independent stop before its underlying opener is called.
"""
from __future__ import annotations

import os
import urllib.parse


def launch(ga, artifact_ids=()):
    """Supply only the audited real sender, with a pre-send GET gate.

    `artifact_ids` is an in-process set of IDs the entry has already verified
    from this run's paged REST artifact rows. No file or directory input can
    widen it; the entry writes a diagnostic ID file only after that check.
    """
    real = ga.urllib_sender
    repo, run_id = ga.REPO, os.environ["RUN_ID"]
    attempt = os.environ["RUN_ATTEMPT"]
    ids = tuple(str(aid) for aid in artifact_ids)
    allowed = frozenset((
        repo + "/actions/runs/" + run_id,
        repo + "/actions/runs/" + run_id + "/attempts/" + attempt + "/jobs",
        repo + "/actions/runs/" + run_id + "/artifacts",
        *(repo + "/actions/artifacts/" + aid for aid in ids),
        *(repo + "/actions/artifacts/" + aid + "/zip" for aid in ids),
    ))

    def assert_read_request(req):
        """Hard GET boundary at the last point before the real opener."""
        p = urllib.parse.urlsplit(req.url)
        host = p.hostname
        if req.method != "GET" or req.body is not None:
            raise ga.ApiRefuse("launcher refuses a non-GET or body-bearing request")
        if p.scheme != "https" or p.port or p.username or p.password or p.fragment \
                or "//" in p.path or any(c.isspace() for c in p.path):
            raise ga.ApiRefuse("launcher refuses an unsafe request URL")
        headers = dict(req.headers)
        signed = host in ga.SIGNED_HOSTS or bool(
            host is not None and ga.BLOB_HOST_RE.fullmatch(host))
        if signed:
            # Only the adapter's own signed artifact-download redirect may
            # reach a storage host; it is never authenticated.
            if not req.purpose.startswith("artifact-zip") or "Authorization" in headers:
                raise ga.ApiRefuse("launcher refuses an unapproved signed request")
        elif host not in ga.API_HOSTS:
            raise ga.ApiRefuse("launcher refuses an unapproved API host")
        elif not ga._allowed_path("GET", p.path) or p.path not in allowed:
            raise ga.ApiRefuse("launcher refuses a path outside this run's GET shapes")
        if p.query and not signed:
            q = urllib.parse.parse_qs(p.query)
            if set(q) - {"per_page", "page"} or q.get("per_page") != [ga.PER_PAGE]:
                raise ga.ApiRefuse("launcher refuses an unapproved API query")
        if headers.get("Authorization") and (
                signed or host not in ga.API_HOSTS or
                str(req.purpose).endswith("-redirect")):
            raise ga.ApiRefuse("launcher refuses a cross-host credential")

    def guarded(request):
        assert_read_request(request)
        return real(request)

    return guarded
