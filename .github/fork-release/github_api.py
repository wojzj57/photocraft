#!/usr/bin/env python3
"""Strictly limited GitHub REST adapter for the Fork's future release jobs.

Fork integration-side CI tooling, not a packaging tool and not a general
GitHub client. It constructs ONLY the literal calls in READ_ENDPOINTS /
WRITE_ENDPOINTS, maps real REST shapes into the snapshot / ReadView consumed
by the same frozen `fork_release.py` logic, and never executes candidate,
artifact, report or fixture code.

Read path: injected `sender` callable, `api.github.com` GETs, bounded Link
pagination, bounded HTTPS redirects with credentials stripped on a host
change, chunked artifact downloads to temporary files, and explicit read
errors (never treated as "not found"). `urllib_sender` is the real sender the
FUTURE trusted job may inject; no CLI or test in this directory constructs it.

Write path: DEFAULT OFF. `WriteTransport` exists only with an externally
reviewed `WriteAuthorization` AND a separate write-scoped credential/sender.
No test switch bypasses it, and the offline rehearsal never calls
`urllib_sender`. Only two modifying endpoints: POST /releases (draft only)
and POST /releases/{id}/assets (missing assets only). No publish, patch,
delete, tag, dispatch, merge, clobber, upload of an inventory/parity carrier
or any other modifying request exists here. The original publisher stays
the sole publisher.
"""

from __future__ import annotations

import hashlib
import json
import re as _re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from importlib.machinery import SourceFileLoader
from pathlib import Path

if "fork_release" in sys.modules:
    fr = sys.modules["fork_release"]
else:
    fr = SourceFileLoader("fork_release", str(Path(__file__).with_name("fork_release.py"))).load_module()
    sys.modules["fork_release"] = fr
if "receipt" in sys.modules:
    rc = sys.modules["receipt"]
else:
    rc = SourceFileLoader("receipt", str(Path(__file__).with_name("receipt.py"))).load_module()
    sys.modules["receipt"] = rc

API_ROOT = "https://api.github.com"
UPLOAD_ROOT = "https://uploads.github.com"
API_HOSTS = frozenset({"api.github.com", "uploads.github.com"})
SIGNED_HOSTS = frozenset({"objects.githubusercontent.com"})
BLOB_HOST_RE = _re.compile(r"^productionresultssa[0-9]+\.blob\.core\.windows\.net$")
REDIRECT_HOSTS = API_HOSTS | SIGNED_HOSTS
API_VERSION = "2022-11-28"
USER_AGENT = "photocraft-fork-release-adapter/1"
PER_PAGE = "100"
MAX_REDIRECTS = 3
MAX_PAGES = 100
DOWNLOAD_CHUNK = 1024 * 1024
# A single upload may read at most one bounded asset from disk. No production
# path aggregates all 29 assets into memory (~4 GB in the real corpus).
MAX_UPLOAD_READ = 512 * 1024 * 1024
REPO = "/repos/" + fr.REPOSITORY
UPSTREAM = "/repos/" + fr.UPSTREAM_REPOSITORY

# An independent, literal specification of the only calls this adapter may
# construct. The rehearsal and adapter tests assert against this table, not
# against the offline simulator's own state.
READ_ENDPOINTS = frozenset({
    ("GET", "/repos/{repo}"),
    ("GET", "/repos/{repo}/actions/runs/{run}"),
    ("GET", "/repos/{repo}/actions/workflows/{workflow}/runs"),
    ("GET", "/repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs"),
    ("GET", "/repos/{repo}/actions/runs/{run}/artifacts"),
    ("GET", "/repos/{repo}/actions/artifacts/{artifact}"),
    ("GET", "/repos/{repo}/actions/artifacts/{artifact}/zip"),
    ("GET", "/repos/{repo}/git/commits/{sha}"),
    ("GET", "/repos/{repo}/git/ref/tags/{tag}"),
    ("GET", "/repos/{repo}/git/tags/{sha}"),
    ("GET", "/repos/{repo}/contents/{path}"),
    ("GET", "/repos/{repo}/releases"),
    ("GET", "/repos/{repo}/releases/{release}"),
    ("GET", "/repos/{repo}/releases/{release}/assets"),
    ("GET", "/repos/{repo}/releases/assets/{asset}"),
    ("GET", "/repos/upstream/releases/{release}"),
    ("GET", "/repos/upstream/git/ref/tags/{tag}"),
    ("GET", "/repos/upstream/git/tags/{sha}"),
})
WRITE_ENDPOINTS = frozenset({
    ("POST", "/repos/{repo}/releases"),
    ("POST", "/repos/{repo}/releases/{release}/assets"),
})


def _allowed_path(method: str, path: str) -> bool:
    """Concrete allowlist, expanded only with this module's fixed constants."""
    r, u = "/repos/" + fr.REPOSITORY, "/repos/" + fr.UPSTREAM_REPOSITORY
    dec, sha = r"[0-9]+", r"[0-9a-f]{40}"
    tag, wf, n = r"v[0-9A-Za-z.-]+", r"\.github/workflows/fork-release\.yml", r"[0-9]+"
    allowed = {
        "GET": (r, u + r"/releases/" + dec,
                r + r"/actions/runs/" + dec,
                r + r"/actions/workflows/" + dec + r"/runs",
                r + r"/actions/runs/" + dec + r"/attempts/" + n + r"/jobs",
                r + r"/actions/runs/" + dec + r"/artifacts",
                r + r"/actions/artifacts/" + dec,
                r + r"/actions/artifacts/" + dec + r"/zip",
                r + r"/git/commits/" + sha,
                r + r"/git/ref/tags/" + tag,
                r + r"/git/tags/" + sha,
                r + r"/contents/" + wf,
                r + r"/releases",
                r + r"/releases/" + dec,
                r + r"/releases/" + dec + r"/assets",
                r + r"/releases/assets/" + dec,
                u + r"/git/ref/tags/" + tag,
                u + r"/git/tags/" + sha),
        "POST": (r + r"/releases", r + r"/releases/" + dec + r"/assets"),
    }
    return any(_re.fullmatch(x, path) for x in allowed.get(method, ()))


class ApiRefuse(Exception):
    """An unsafe endpoint, incomplete read, or unauthorised write: stop."""


def redact(text: str, secrets=()) -> str:
    """Remove credentials and URL queries from anything loggable."""
    out = str(text)
    for secret in secrets:
        if secret:
            out = out.replace(str(secret), "<redacted>")
    parts = []
    for token in out.split():
        if token.startswith("https://") or token.startswith("http://"):
            p = urllib.parse.urlsplit(token)
            parts.append(f"{p.scheme}://{p.netloc}{p.path}<query-redacted>")
        else:
            parts.append(token)
    return _re.sub(r"Bearer\s+\S+", "Bearer <redacted>", " ".join(parts))


def redacted_url(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path}<query-redacted>"


def _version_tuple(v: str) -> tuple:
    if not fr.SEMVER_RE.fullmatch(v):
        raise ApiRefuse("invalid SemVer in trusted config")
    return tuple(int(x) for x in v.split("+")[0].split("-")[0].split("."))


def _utc(value: str):
    return fr._utc(value)


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    headers: tuple
    body: bytes | None = None
    purpose: str = ""


@dataclass(frozen=True)
class Response:
    """A real response is a status, headers and a bounded byte stream.

    `headers` is an http.client.HTTPMessage (the real sender preserves all
    repeated header names), or a plain offline dict. NEVER dict(r.headers):
    that collapses repeated `Link` lines and loses pagination evidence.
    """
    status: int
    headers: object
    body: object = b""            # bytes (offline) or file-like stream (real)
    url: str = ""

    def chunks(self, size=DOWNLOAD_CHUNK):
        b = self.body
        if b is None:
            return
        if isinstance(b, (bytes, bytearray)):
            for i in range(0, len(b), size):
                yield bytes(b[i:i + size])
            return
        while True:
            piece = b.read(size)
            if not piece:
                break
            yield piece

    def close(self):
        b = self.body
        if b is not None and hasattr(b, "close"):
            b.close()


@dataclass
class CallLog:
    """Independent observer: redacted URLs, non-secret headers, and statuses.

    Authorization is replaced by a marker: an observer can still prove that a
    credential was (or was not) sent, without ever holding its value.
    """
    calls: list = field(default_factory=list)

    def record(self, req, resp=None):
        headers = dict(req.headers)
        if "Authorization" in headers:
            headers["Authorization"] = "<bearer-present>"
        p = urllib.parse.urlsplit(req.url)
        host = p.hostname
        # A signed artifact host is logged only by its reviewed host CLASS;
        # the exact account name and every signature query byte stay out.
        hidden = host in SIGNED_HOSTS or (host is not None and BLOB_HOST_RE.fullmatch(host))
        self.calls.append({"method": req.method, "url": redacted_url(req.url),
                           "host": "<signed-download-host>" if hidden else host,
                           "path": urllib.parse.urlsplit(req.url).path,
                           "purpose": req.purpose, "headers": headers,
                           "body-len": len(req.body or b""),
                           "status": resp.status if resp else None})

    def methods(self):
        return [c["method"] for c in self.calls]

    def modifying(self):
        return [c for c in self.calls if c["method"] != "GET"]


@dataclass
class Client:
    """Injected sender + one scoped credential. No credential is ever logged."""
    sender: object
    credential: object = None       # callable -> opaque token string
    log: object = None
    label: str = "read"

    def _token(self):
        return self.credential() if self.credential else None

    def _secrets(self):
        t = self._token()
        return (t,) if t else ()

    def build(self, method, url, purpose, *, body=None, content_type=None, with_auth=True):
        """Construct ONLY a reviewed endpoint; redirect hosts are GET-only.

        A signed artifact download URL may carry query parameters we do not
        want to log; such a URL is only reachable through `download_archive`,
        which builds it with `signed=True` and strips credentials.
        """
        p = urllib.parse.urlsplit(url)
        signed = p.hostname in SIGNED_HOSTS or (
            p.hostname is not None and BLOB_HOST_RE.fullmatch(p.hostname))
        if p.scheme != "https" or p.port or p.username or p.password or p.fragment \
                or p.hostname not in API_HOSTS | REDIRECT_HOSTS and not signed:
            raise ApiRefuse("untrusted API URL")
        if not p.path.startswith("/") or "//" in p.path or any(c.isspace() for c in p.path):
            raise ApiRefuse("untrusted API path")
        if signed:
            # Kept verbatim for the real download; never logged, never
            # re-authenticated, never used for a modifying request.
            if method != "GET" or body is not None or with_auth:
                raise ApiRefuse("signed download host is read-only and unauthenticated")
        elif p.hostname in API_HOSTS:
            if not _allowed_path(method, p.path):
                raise ApiRefuse(f"unlisted endpoint: {method} {p.path}")
            q = urllib.parse.parse_qs(p.query)
            if set(q) - {"per_page", "page", "status", "ref", "name"}:
                raise ApiRefuse("untrusted API query")
        headers = [("Accept", "application/vnd.github+json"),
                   ("X-GitHub-Api-Version", API_VERSION),
                   ("User-Agent", USER_AGENT)]
        token = self._token()
        if with_auth and token:
            headers.append(("Authorization", "Bearer " + token))
        if body is not None:
            if content_type not in ("application/json", "application/octet-stream"):
                raise ApiRefuse("untrusted request content type")
            headers += [("Content-Type", content_type),
                        ("Content-Length", str(len(body)))]
        return Request(method, url, tuple(headers), body, purpose)

    def _send(self, req, *, redirects=0):
        if self.log:
            self.log.record(req)   # redacted URL / headers only; never a signed query
        try:
            resp = self.sender(req)
        except OSError as e:
            raise ApiRefuse("network disconnect: " + redact(str(e), self._secrets())) from None
        except (RuntimeError, ValueError, TypeError, KeyError) as e:
            raise ApiRefuse("transport failure: " + redact(str(e), self._secrets())) from None
        if resp.status in (301, 302, 307, 308):
            if redirects >= MAX_REDIRECTS:
                resp.close()
                raise ApiRefuse("too many redirects")
            # Create/upload never follow a redirect: an unknown write result
            # must stop all writes, never be replayed against another host.
            if req.method != "GET" or req.body is not None:
                resp.close()
                raise ApiRefuse("redirect on a modifying request: stop")
            loc = resp.headers.get("Location", "")
            resp.close()
            p = urllib.parse.urlsplit(loc)
            signed = p.hostname in SIGNED_HOSTS or (
                p.hostname is not None and BLOB_HOST_RE.fullmatch(p.hostname))
            if p.scheme != "https" or p.port or p.username or p.password or p.fragment \
                    or "//" in p.path or any(c.isspace() for c in p.path) \
                    or p.hostname not in REDIRECT_HOSTS and not signed:
                raise ApiRefuse("redirect to an untrusted host (URL redacted)")
            # Only a signed artifact download may leave api.github.com. Its
            # query is NEVER logged; after the first signed hop NO redirect
            # may add Authorization back, even on the same storage host.
            if signed and not req.purpose.startswith("artifact-zip"):
                raise ApiRefuse("signed redirect is not an artifact download")
            was_signed = urllib.parse.urlsplit(req.url).hostname in SIGNED_HOSTS or (
                urllib.parse.urlsplit(req.url).hostname is not None and
                BLOB_HOST_RE.fullmatch(urllib.parse.urlsplit(req.url).hostname))
            cross_host = p.hostname != urllib.parse.urlsplit(req.url).hostname
            new = self.build("GET", loc, req.purpose + "-redirect",
                             with_auth=not cross_host and not was_signed and not signed)
            return self._send(new, redirects=redirects + 1)
        return resp

    def json_call(self, method, path_or_url, purpose, *, params=None, body=None,
                  expect=200, host=API_ROOT):
        url = (host + path_or_url if path_or_url.startswith("/") else path_or_url)
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(sorted(params.items()))
        req = self.build(method, url, purpose, body=body,
                         content_type="application/json" if body is not None else None)
        resp = self._send(req)
        try:
            if resp.status != expect:
                raise ApiRefuse(f"{purpose}: HTTP {resp.status}")
            try:
                raw = b"".join(resp.chunks())
                if not raw:
                    return {}
                return fr._json(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, TypeError) as e:
                raise ApiRefuse(f"{purpose}: malformed response body: "
                                + redact(str(e), self._secrets())) from None
        finally:
            resp.close()

    def get(self, path, purpose, *, params=None):
        return self.json_call("GET", path, purpose, params=params)

    def pages(self, path, purpose, *, params=None):
        """Follow a verified Link rel="next", always rebuilding the URI locally.

        Real REST Link headers may use the numeric repository path
        `/repositories/{id}/...` while this adapter's allowlist uses
        `/repos/{owner}/{repo}/...`. Only the equivalent, ID-verified suffix
        is accepted; the next URI is reconstructed from THIS adapter's fixed
        path, host and original filter parameters. A malformed Link, a repeat,
        a page-number jump or a failed later page is an explicit ApiRefuse,
        never an empty or truncated list.
        """
        base = dict(params or {})
        if "per_page" in base or "page" in base:
            raise ApiRefuse("pagination parameters are fixed by the adapter")
        q = {"per_page": PER_PAGE, **base}
        if set(q) - {"per_page", "page", "status", "ref", "name"}:
            raise ApiRefuse("untrusted pagination filter")
        # The real REST shape is fixed by THIS endpoint, not by a response:
        # releases and release assets are bare arrays; jobs, artifacts and
        # workflow runs are objects with one exact named list and total_count.
        # Exact suffix contracts, derived only from the fixed callers.
        if path == REPO + "/releases" or (
                path.startswith(REPO + "/releases/") and path.endswith("/assets")):
            shape, key = "array", None
        elif path.startswith(REPO + "/actions/runs/") and "/attempts/" in path \
                and path.endswith("/jobs"):
            shape, key = "object", "jobs"
        elif path.startswith(REPO + "/actions/workflows/") and path.endswith("/runs"):
            shape, key = "object", "workflow_runs"
        elif path.startswith(REPO + "/actions/runs/") and path.endswith("/artifacts"):
            shape, key = "object", "artifacts"
        else:
            raise ApiRefuse("unlisted paged read endpoint")
        items, page, seen_ids, seen_urls = [], 1, set(), set()
        total = None
        while True:
            if page > MAX_PAGES:
                raise ApiRefuse(f"read-page-{page}: pagination budget exceeded")
            # Only the locally rebuilt, fixed URI is ever sent.
            url = API_ROOT + path + "?" + urllib.parse.urlencode(
                sorted({**q, "page": str(page)}.items()))
            if url in seen_urls:
                raise ApiRefuse(f"read-page-{page}: repeated next page")
            seen_urls.add(url)
            req = self.build("GET", url, purpose + f"-page-{page}")
            resp = self._send(req)
            try:
                if resp.status != 200:
                    raise ApiRefuse(f"read-page-{page}: HTTP {resp.status}")
                try:
                    chunk = fr._json(b"".join(resp.chunks()).decode("utf-8"))
                except (UnicodeDecodeError, ValueError, TypeError) as e:
                    raise ApiRefuse(f"read-page-{page}: malformed response body: "
                                    + redact(str(e), self._secrets())) from None
                if shape == "array":
                    if not isinstance(chunk, list):
                        raise ApiRefuse(f"read-page-{page}: unexpected response shape")
                    rows, count = chunk, None
                else:
                    if not isinstance(chunk, dict) or not isinstance(chunk.get(key), list):
                        raise ApiRefuse(f"read-page-{page}: unexpected response shape")
                    # A paged object has exactly this list and its stable count.
                    if set(chunk) != {key, "total_count"}:
                        raise ApiRefuse(f"read-page-{page}: unexpected response shape")
                    rows = chunk[key]
                    count = chunk["total_count"]
                    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                        raise ApiRefuse(f"read-page-{page}: malformed total_count")
                    if total is None:
                        total = count
                    elif count != total:
                        raise ApiRefuse(f"read-page-{page}: total_count drifted")
                    if len(items) + len(rows) > total:
                        raise ApiRefuse(f"read-page-{page}: rows exceed total_count")
                for row in rows:
                    if not isinstance(row, dict):
                        raise ApiRefuse(f"read-page-{page}: malformed row")
                    # Real REST IDs are external positive numeric IDs (an int
                    # in JSON); the reviewed offline fixtures use their
                    # canonical decimal string. Never a bool, float, empty,
                    # leading-zero, negative or foreign value.
                    ident = row.get("id")
                    if isinstance(ident, bool) or not isinstance(ident, (int, str)) \
                            or (isinstance(ident, int) and ident <= 0):
                        raise ApiRefuse(f"read-page-{page}: malformed row ID")
                    # Normalise the accepted external int / fixture decimal
                    # string to one canonical positive ID before seen_ids.
                    canonical = str(ident)
                    if not fr.DECIMAL_RE.fullmatch(canonical) or int(canonical) <= 0:
                        raise ApiRefuse(f"read-page-{page}: malformed row ID")
                    if canonical in seen_ids:
                        raise ApiRefuse(f"read-page-{page}: duplicate or conflicting row")
                    seen_ids.add(canonical)
                    items.append(row)
                # Headers: an HTTPMessage may carry the SAME name more than
                # once, and its dict() collapses them. Read every value of
                # every case-insensitive Link name, then verify each part.
                links = _link_header_values(resp.headers)
                nxt = _next_link(links, path, page, q)
            finally:
                resp.close()
            if nxt is None:
                if total is not None and len(items) != total:
                    raise ApiRefuse(f"read-page-{page}: truncated paged response")
                return items
            if not rows:
                raise ApiRefuse(f"read-page-{page}: empty page still has a next link")
            if nxt != page + 1:
                raise ApiRefuse(f"read-page-{page}: non-consecutive next page")
            page = nxt


def _link_header_values(headers) -> list[str]:
    """Every value of every case-insensitive Link header, in wire order.

    `urllib_sender` supplies the real `http.client.HTTPMessage` (an email
    Message) whose `get_all` returns repeated names; `dict(headers)` would
    silently drop a second Link line. Offline dicts are accepted too. A
    conflicting duplicate name is handled as multiple parts, never merged.
    """
    if headers is None:
        return []
    if hasattr(headers, "get_all"):
        try:
            values = headers.get_all("Link") or []
        except (TypeError, ValueError, AttributeError) as e:
            raise ApiRefuse("unreadable Link response headers") from None
    elif hasattr(headers, "items"):
        values = [v for k, v in headers.items() if str(k).lower() == "link"]
    else:
        raise ApiRefuse("unreadable Link response headers")
    if not all(isinstance(v, str) for v in values):
        raise ApiRefuse("unreadable Link response headers")
    return list(values)


def _next_link(header: str | list, path: str, page: int, q: dict | None = None):
    """Verify every Link part and return the one next page number, never a URL.

    `q` is the caller's ORIGINAL fixed query (per_page, page-less filters).
    Every comma-separated part of every Link header value must match the
    exact grammar: a mixed malformed fragment, a truncated or repeated
    rel="next", a wrong port (including 0), credentials, an invalid URL or
    a wrong repository is an explicit ApiRefuse, never a silent discard.
    Only the owner path or the equivalent, ID-verified numeric path with the
    same suffix is accepted; the next URI is rebuilt by the caller.
    """
    q = {"per_page": PER_PAGE} if q is None else q
    values = [header] if isinstance(header, str) else (
        list(header) if isinstance(header, (list, tuple)) else [])
    if not isinstance(header, (str, list, tuple)):
        raise ApiRefuse(f"read-page-{page}: malformed pagination link")
    if not any(v.strip() for v in values if isinstance(v, str)):
        return None
    owner = "/repos/" + fr.REPOSITORY
    numeric = "/repositories/" + fr.REPOSITORY_ID
    found = []
    for value in values:
        if not isinstance(value, str):
            raise ApiRefuse(f"read-page-{page}: malformed pagination link")
        for part in value.split(","):
            m = _LINK_RE.fullmatch(part.strip())
            if m is None:
                raise ApiRefuse(f"read-page-{page}: malformed pagination link")
            try:
                rels = _link_rels(m)
            except ApiRefuse:
                raise ApiRefuse(f"read-page-{page}: malformed pagination link") from None
            if "next" not in rels:
                # prev/last/first are legal, but never trusted as a route.
                continue
            url = m.group(1)
            try:
                p = urllib.parse.urlsplit(url)
                port = p.port
            except ValueError:
                raise ApiRefuse(f"read-page-{page}: untrusted pagination link") from None
            if p.scheme != "https" or p.hostname != "api.github.com" or port is not None \
                    or p.netloc != "api.github.com" or p.username or p.password \
                    or p.fragment or not p.path.startswith("/") \
                    or "//" in p.path or any(c.isspace() for c in url):
                raise ApiRefuse(f"read-page-{page}: untrusted pagination link")
            # Owner path, or the numeric-ID path of the SAME verified
            # repository, with an identical suffix. No arbitrary URL.
            root = next((x for x in (owner, numeric) if p.path.startswith(x + "/")), None)
            if root is None or p.path != path.replace(owner, root, 1) \
                    or not path.startswith(owner + "/"):
                raise ApiRefuse(f"read-page-{page}: untrusted pagination repository or path")
            try:
                pairs = urllib.parse.parse_qsl(
                    p.query, keep_blank_values=True, strict_parsing=True)
            except ValueError:
                raise ApiRefuse(f"read-page-{page}: untrusted pagination query") from None
            names = [k for k, _ in pairs]
            if len(names) != len(set(names)) or set(names) != (set(q) | {"page"}):
                raise ApiRefuse(f"read-page-{page}: untrusted pagination query")
            got = dict(pairs)
            if any(got[k] != str(v) for k, v in q.items()):
                raise ApiRefuse(f"read-page-{page}: pagination filter drifted")
            next_page = got["page"]
            if not fr.DECIMAL_RE.fullmatch(next_page) or int(next_page) != page + 1:
                raise ApiRefuse(f"read-page-{page}: non-consecutive next page")
            found.append(int(next_page))
    if not found:
        return None
    if len(found) != 1:
        raise ApiRefuse(f"read-page-{page}: repeated next page")
    return found[0]


# Exactly one complete `<uri>; rel="..."`, or `<uri>; rel=...` with both
# quotes absent. No unclosed quote on either side, no trailing junk.
_LINK_RE = _re.compile(r"<([^>]*)>\s*;\s*rel=(?:\"([^\"]+)\"|([^\";\s]+))")
_LINK_RELS = frozenset({"next", "last", "prev", "first"})


def _link_rels(m) -> list[str]:
    """The exact, closed rel token list of one well-formed Link part."""
    raw = m.group(2) if m.group(2) is not None else m.group(3)
    rels = raw.lower().split()
    if not rels or not set(rels) <= _LINK_RELS or len(rels) != len(set(rels)):
        raise ApiRefuse("unrecognised pagination link relation")
    return rels


class ActionsReader(Client):
    """Use the job identity only on direct Actions reads for this Fork."""

    def build(self, method, url, purpose, *, body=None, content_type=None, with_auth=True):
        if method != "GET" or body is not None:
            raise ApiRefuse("the Actions reader only supports GET")
        if with_auth and not url.startswith(API_ROOT + "/"):
            raise ApiRefuse("expected a direct API request")
        scoped = (with_auth and not purpose.endswith("-redirect")
                  and url.startswith(API_ROOT + REPO + "/actions/"))
        return super().build(method, url, purpose, with_auth=scoped)


def urllib_sender(request: Request, *, timeout: float = 20.0) -> Response:
    """The real sender the FUTURE trusted job may inject. Never used here.

    Automatic urllib redirects are disabled so `_send`'s explicit credential
    stripping and host allowlist govern every redirect. The body is a bounded
    file-like stream, never a whole multi-GB archive in memory.
    """
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(NoRedirect())
    req = urllib.request.Request(request.url, data=request.body,
                                 headers=dict(request.headers), method=request.method)
    try:
        r = opener.open(req, timeout=timeout)
        # Keep the real HTTPMessage: repeated Link/Location names survive.
        return Response(r.status, r.headers, r, r.url)
    except urllib.error.HTTPError as e:
        return Response(e.code, e.headers, e, request.url)


# ---------------------------------------------------------------------------
# Read-only mapping: real responses -> the frozen logic's plain snapshot
# ---------------------------------------------------------------------------

def _deref_tag(client, tag, *, root, purpose="tag-ref"):
    """Resolve refs/tags/<tag> -> annotated tag -> one real commit.

    Every response object must have an exact ref/type and a canonical 40-hex
    SHA of positive length; an annotated tag's own returned `sha` must equal
    the SHA it was fetched by. Loops, over-limit chains, missing objects,
    wrong types and wrong-pointing refs are explicit ApiRefuse. The GET range
    and the 4-hop bound are unchanged.
    """
    if not isinstance(tag, str) or not fr.TAG_RE.fullmatch(tag):
        raise ApiRefuse("tag is not a reviewed version tag")
    ref = client.get(f"{root}/git/ref/tags/{tag}", purpose)
    if not isinstance(ref, dict) or ref.get("ref") != "refs/tags/" + tag \
            or not isinstance(ref.get("object"), dict):
        raise ApiRefuse("tag ref is not the exact reviewed ref object")
    seen = set()
    obj = ref["object"]
    for _ in range(4):
        kind, sha = obj.get("type"), obj.get("sha")
        if not isinstance(kind, str) or not isinstance(sha, str) \
                or not fr.SHA1_RE.fullmatch(sha):
            raise ApiRefuse("tag does not dereference to one commit")
        if kind == "commit":
            if sha == "0" * 40:
                raise ApiRefuse("tag does not dereference to one commit")
            return sha
        if kind != "tag" or sha in seen:
            raise ApiRefuse("tag does not dereference to one commit")
        seen.add(sha)
        obj_data = client.get(f"{root}/git/tags/{sha}", purpose + "-annotated")
        if not isinstance(obj_data, dict) \
                or str(obj_data.get("sha")) != sha \
                or not isinstance(obj_data.get("object"), dict):
            raise ApiRefuse("annotated tag object ID or target does not agree")
        obj = obj_data["object"]
    raise ApiRefuse("tag dereference loop")


def _trailers(message: str) -> dict:
    """Four exact trailer lines from the read-only commit's FINAL trailer block.

    Only the trailing contiguous block of `Key: value` lines is considered;
    body text that merely looks like a trailer is data, not evidence. The four
    required keys must appear exactly once with canonical spacing. Other
    normal signed-off lines in the trailer block are allowed.
    """
    want = ("Upstream-Release-ID", "Upstream-Tag", "Upstream-Commit", "Fork-Main-Commit")
    lines = str(message).splitlines()
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    start = end
    while start:
        line = lines[start - 1]
        if not line or ":" not in line or line != line.strip() \
                or line.split(":", 1)[0].strip() != line.split(":", 1)[0] \
                or "  " in line.split(":", 1)[0]:
            break
        start -= 1
    block = lines[start:end]
    found = {}
    for line in block:
        for key in want:
            prefix = key + ": "
            if line.startswith(prefix):
                if key in found or line != prefix + line[len(prefix):].strip():
                    raise ApiRefuse(f"duplicate or malformed trailer: {key}")
                found[key] = line[len(prefix):]
    if set(found) != set(want):
        raise ApiRefuse("candidate commit is missing a required trailer")
    return found


def _upstream(client, s, *, frozen: dict | None = None) -> dict:
    """GET the upstream Release + tag, then verify EVERY frozen field twice.

    `frozen` is the independently sealed initial read-back for this batch;
    a later GET may never replace it. No synthetic fallback is given for a
    missing new-source field; an invalid read is an explicit ApiRefuse.
    """
    u = client.get(f"{UPSTREAM}/releases/{s.upstream_release_id}", "upstream-release")
    if not isinstance(u, dict) or not u:
        raise ApiRefuse("upstream Release read-back is missing or malformed")
    sha = _deref_tag(client, s.tag, root=UPSTREAM, purpose="upstream-tag-ref")
    out = {**u, "tag_commit": sha}
    try:
        return fr.verify_upstream_release(out, s, frozen=frozen)
    except fr.Refuse as e:
        raise ApiRefuse(redact(str(e), client._secrets())) from None


def _operator_identity(obj, label: str) -> dict:
    """One official run `actor` / `triggering_actor` object, verified alone.

    Both are the ORIGINAL human operator, but they are distinct REST objects
    (first dispatch vs. this attempt's trigger). Login, external numeric ID
    and type are checked separately for each; a bool, float, wrong login,
    wrong ID, wrong type, missing or non-object value is an explicit read
    failure, never a fallback to the other object or to a snapshot field.
    The official REST `id` is an external numeric ID (JSON int); the
    reviewed offline fixtures also use its canonical decimal string.
    """
    # The frozen policy and its tests expect `Refuse` for an untrusted run
    # identity; an adapter read failure is never caught and treated as absence.
    def refuse(why: str):
        raise fr.Refuse(f"run {label} {why}: {label}")

    if not isinstance(obj, dict):
        refuse("identity is not an official REST object")
    login, ident, kind = obj.get("login"), obj.get("id"), obj.get("type")
    if login != fr.ACTOR or kind != fr.ACTOR_TYPE:
        refuse("login or type mismatch")
    # bool is an int subclass: the external numeric ID is a positive JSON int
    # or, in the reviewed fixtures, its canonical decimal string. Never a
    # bool, float, "044139210", negative, empty or a foreign object's ID.
    if isinstance(ident, bool) or not isinstance(ident, (int, str)) \
            or (isinstance(ident, int) and ident <= 0) \
            or (isinstance(ident, str) and not fr.DECIMAL_RE.fullmatch(ident)):
        refuse("numeric ID is malformed")
    if str(ident) != fr.ACTOR_ID:
        refuse("numeric ID mismatch")
    return {"login": login, "id": str(ident), "type": kind}


def _run(client, s, upstream) -> dict:
    """Exact run read-back plus explicitly labelled Fork integration facts.

    B1: the real run API has 35 keys and does NOT provide repository_id,
    head_repository_id, ref_type, tree SHA, workflow SHA, dispatch inputs or
    trailers. Those come only from the external handoff record (`Source`) and
    the fixed read-only endpoints listed in TRUSTED_RUN_FIELDS, each with a
    verified source; a missing or malformed read is an explicit ApiRefuse,
    never an invented field.
    """
    r = client.get(f"{REPO}/actions/runs/{s.run_id}", "run")
    c = client.get(f"{REPO}/git/commits/{s.source_sha}", "candidate-commit")
    tree = (c.get("tree") or {}).get("sha")
    if tree != s.tree_sha:
        raise ApiRefuse("candidate commit tree differs from the trusted Y")
    wf = client.get(f"{REPO}/contents/{s.workflow_path}", "workflow-file",
                    params={"ref": s.source_sha})
    if wf.get("path") != s.workflow_path or wf.get("sha") != s.workflow_sha:
        raise ApiRefuse("workflow file SHA differs from the trusted workflow SHA")
    # repository_id/head_repository_id/head_sha/head_branch come from the
    # artifact API's real `workflow_run` object (read-only checked with gh).
    # No inventory self-dependency: the first inventory collection has no
    # inventory ID yet. Identity comes from the run's real repository objects
    # and the separately read, already verified Lite artifact's workflow_run.
    for key, want in (("repository", (s.repository_id, s.repository)),
                      ("head_repository", (s.repository_id, s.repository))):
        obj = r.get(key) or {}
        if str(obj.get("id")) != str(want[0]) or obj.get("full_name") != want[1]:
            raise ApiRefuse(f"run read-back mismatch on {key}")
    lite = client.get(f"{REPO}/actions/artifacts/{s.lite_artifact_id}",
                      "lite-identity-artifact")
    wr = lite.get("workflow_run") or {}
    for key, want in (("id", s.run_id), ("repository_id", s.repository_id),
                      ("head_repository_id", s.repository_id),
                      ("head_sha", s.source_sha), ("head_branch", s.tag)):
        if str(wr.get(key)) != str(want):
            raise ApiRefuse(f"Lite artifact workflow_run read-back mismatch on {key}")
    # The original `actor` (first dispatch) and `triggering_actor` (this
    # attempt's source) are two DIFFERENT official REST objects. Parse and
    # verify each one's login, numeric ID and type independently; neither may
    # substitute for the other. The frozen plain snapshot keeps its existing
    # key names and adds only the two labelled retry-source facts.
    actor = _operator_identity(r.get("actor"), "actor")
    trigger = _operator_identity(r.get("triggering_actor"), "triggering_actor")
    # An adapter-side identity failure must reach the frozen logic as a
    # refusal too: no caller may catch it and continue with a weaker read.
    if actor["login"] != s.actor or trigger["login"] != s.actor:
        raise fr.Refuse("run actor or triggering_actor login mismatch")
    out = {
        "id": str(r.get("id")), "workflow_id": str(r.get("workflow_id")),
        "path": r.get("path"), "event": r.get("event"), "name": r.get("name"),
        "head_branch": r.get("head_branch"), "head_sha": r.get("head_sha"),
        "repository_id": str(wr.get("repository_id")),
        "head_repository_id": str(wr.get("head_repository_id")),
        "run_attempt": str(r.get("run_attempt")),
        "triggering_actor": trigger["login"],
        "actor": actor["login"],
        "actor_id": actor["id"],
        "actor_type": actor["type"],
        "triggering_actor_id": trigger["id"],
        "triggering_actor_type": trigger["type"],
        "conclusion": r.get("conclusion"),
        "status": r.get("status"),
    }
    out.update({
        "upstream_release_id": s.upstream_release_id,  # external handoff record
        "tree_sha": tree,                              # GET git/commits/{F}
        "workflow_contents": wf,                      # F-anchored declaration
        "referenced_workflows": r.get("referenced_workflows"),
        "workflow_sha": wf.get("sha"),                 # GET contents/{path}?ref=F
        "lite_identity": {key: lite.get(key) for key in
                          ("id", "name", "digest", "size_in_bytes", "expired", "expires_at")},
        "ref_type": s.ref_type,                        # external dispatch record
        "prerelease": upstream["prerelease"],          # GET upstream release U
        "trailers": _trailers(c.get("message", "")),   # GET git/commits/{F}
    })
    return out


TRUSTED_RUN_FIELDS = frozenset({
    "upstream_release_id", "ref_type", "trailers", "tree_sha", "workflow_sha",
    "workflow_contents", "prerelease", "triggering_actor_id", "triggering_actor_type",
})


def build_snapshot(client, s, *, lite_outputs: dict, write_attempts: int = 1,
                   provenance: dict | None = None,
                   task: fr.TaskContext = fr.COMPLETED_RUN_TASK,
                   trusted_record: dict | None = None) -> dict:
    """GET-only. `write_attempts` (J) is the REAL run_attempt, not write count.

    `lite_outputs`, `provenance`, `task` and `trusted_record` are Fork
    integration facts supplied by the fixed call point, never by a candidate
    artifact or a dispatch input.
    """
    if not isinstance(write_attempts, int) or write_attempts < 1 or write_attempts > 20:
        raise ApiRefuse("write-attempt count J is not a bounded positive integer")
    upstream = _upstream(client, s)
    run = _run(client, s, upstream)
    jobs = []
    for a in range(1, write_attempts + 1):
        rows = client.pages(f"{REPO}/actions/runs/{s.run_id}/attempts/{a}/jobs",
                            "attempt-jobs")
        for j in rows:
            # WIRING-26 section 2: REST has check_run_url, not job.check_run_id.
            # Derive the check ID STRICTLY from the fixed repository's exact
            # HTTPS api.github.com path; a candidate-supplied check_run_id is
            # a conflict, never a fallback. Keep real runner evidence.
            url = j.get("check_run_url")
            if url:
                # REAL GET shape: the check ID is derived ONLY from the exact
                # reviewed URL. Any candidate-supplied check_run_id is a
                # conflict, never a preferred value or fallback.
                if "check_run_id" in j:
                    raise ApiRefuse("attempt-jobs row carries a synthetic check_run_id")
                try:
                    crid = fr.check_run_id_from_url(url, fr.REPOSITORY)
                except (fr.Refuse, ApiRefuse) as e:
                    raise ApiRefuse("attempt-jobs check_run_url: "
                                    + redact(str(e), client._secrets())) from None
            else:
                # Historical offline-only fixture, explicitly separate: no
                # URL, so its own check_run_id is accepted as-is. No new
                # path is given a fallback here.
                crid = str(j.get("check_run_id") or "")
            jobs.append({"id": str(j.get("id")), "run_id": str(j.get("run_id")),
                         "run_attempt": str(j.get("run_attempt")), "name": j.get("name"),
                         "conclusion": j.get("conclusion"), "status": j.get("status"),
                         "check_run_id": crid, "check_run_url": url,
                         "head_sha": j.get("head_sha"),
                         "runner_name": j.get("runner_name"),
                         "runner_group_name": j.get("runner_group_name"),
                         "labels": j.get("labels")})
    arts = client.pages(f"{REPO}/actions/runs/{s.run_id}/artifacts", "artifacts")
    artifacts = []
    for a in arts:
        wr = a.get("workflow_run") or {}
        artifacts.append({
            "id": str(a.get("id")), "name": a.get("name"),
            "size_in_bytes": a.get("size_in_bytes"), "digest": a.get("digest"),
            "expired": a.get("expired"), "expires_at": a.get("expires_at"),
            "workflow_run": {"id": str(wr.get("id")),
                             "repository_id": str(wr.get("repository_id")),
                             "head_repository_id": str(wr.get("head_repository_id")),
                             "head_sha": wr.get("head_sha"),
                             "head_branch": wr.get("head_branch")},
        })
    snap = {"upstream": upstream, "run": run, "jobs": jobs, "artifacts": artifacts,
            "lite_outputs": dict(lite_outputs), "write_attempt": write_attempts,
            "trusted_record": trusted_record}
    if provenance is not None:
        snap["provenance"] = provenance
    identity = fr.validate_source(s, snap, task)   # the same frozen production logic
    if fr.is_tag_reader(task):
        lite = next(a for a in artifacts if a["id"] == s.lite_artifact_id)
        if any(str(lite[k]) != str(v) for k, v in run["lite_identity"].items()):
            raise ApiRefuse("Lite identity GET differs from the attempt artifact list")
    # A first collection derives only OBSERVED verdicts (no inventory:success);
    # every other task still requires the full reviewed final contract.
    want_verdicts = (fr.observed_verdicts(snap, task)
                     if task is fr.INVENTORY_COLLECTION
                     else tuple(task.job_set.verdicts))
    if tuple(identity.get("verdicts", ())) != want_verdicts:
        raise ApiRefuse("derived production verdicts are not explicit successes")
    return snap


# ---------------------------------------------------------------------------
# B2/B3: stream, hash and read back one verified archive at a time
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AssetHandle:
    """A verified asset's path, size and SHA256, never its whole bytes.

    `read(limit)` is the ONLY way to obtain bytes, has a hard cap, and is
    used exclusively by the authorized one-asset upload step. There is no
    "read all handles" convenience method anywhere in this module.
    """
    name: str
    path: Path
    bytes: int
    sha256: str
    max_read: int = MAX_UPLOAD_READ

    def read(self, *, limit: int | None = None) -> bytes:
        cap = self.max_read if limit is None else min(limit, self.max_read)
        if not isinstance(cap, int) or cap <= 0:
            raise ApiRefuse("invalid bounded read limit")
        if self.bytes > cap:
            raise ApiRefuse(f"asset exceeds the bounded read limit: {self.name}")
        with self.path.open("rb") as f:
            data = f.read(cap + 1)
        if len(data) != self.bytes or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ApiRefuse(f"bounded read differs from the verified handle: {self.name}")
        return data


def canonical_fingerprints(handles: dict) -> tuple:
    """ONE canonical 29-fingerprint set shared by every path (no ZIP dupes)."""
    names = fr.expected_asset_names  # bound below by the version in the handles
    versions = {m.group(1) for n in handles
                if (m := _re.fullmatch(r"photocraft-lite-(.+)\.zip", n))}
    if len(versions) != 1:
        raise ApiRefuse("cannot bind the handles to exactly one version")
    want = names(versions.pop())
    if tuple(sorted(handles)) != want:
        raise ApiRefuse("handles are not the reviewed 29-file matrix")
    rows = []
    for n in sorted(handles):
        h = handles[n]
        path, size, sha = (h.path, h.bytes, h.sha256) if isinstance(h, AssetHandle) else h
        fr._check_asset_name(n)
        fr._check_sha256(sha)
        if not isinstance(size, int) or size <= 0:
            raise ApiRefuse(f"handle has no positive size: {n}")
        rows.append({"name": n, "bytes": size, "sha256": sha})
    return tuple(rows)


def sums_bytes_from_handles(handles: dict) -> bytes:
    """The 29th asset from ALREADY VERIFIED per-asset digests, zero asset reads."""
    rows = {r["name"]: r["sha256"] for r in canonical_fingerprints(handles)
            if r["name"] != fr.SHA256SUMS_NAME}
    return fr.sums_from_fingerprints(rows)


def download_archive(client, snapshot, s, name: str, *, workdir: Path) -> tuple[Path, str]:
    """One bounded ZIP download by real artifact ID; verify REST digest + size.

    The whole 4 GB historical corpus is NEVER in memory: the sender's stream
    is written to a temporary file while its SHA256 is computed in chunks.
    Only the 302 -> objects.githubusercontent.com redirect is trusted, and
    credentials are stripped on that host change by `Client._send`.
    """
    found = [a for a in snapshot["artifacts"] if a["name"] == name]
    if len(found) != 1:
        raise ApiRefuse("archive name is not unique in REST metadata")
    a = found[0]
    if a["expired"] is not False or not a["expires_at"]:
        raise ApiRefuse("artifact expired")
    want = str(a["digest"]).removeprefix("sha256:")
    if not fr.SHA256_RE.fullmatch(want):
        raise ApiRefuse("artifact digest is not a bare sha256")
    req = client.build("GET", API_ROOT + f"{REPO}/actions/artifacts/{a['id']}/zip",
                       "artifact-zip")
    resp = client._send(req)
    path = workdir / (str(a["id"]) + ".zip")
    h, total = hashlib.sha256(), 0
    try:
        if resp.status != 200:
            raise ApiRefuse(f"artifact-zip: HTTP {resp.status}")
        with path.open("wb") as f:
            for piece in resp.chunks():
                total += len(piece)
                if total > a["size_in_bytes"]:
                    raise ApiRefuse("downloaded archive exceeds REST size_in_bytes")
                h.update(piece)
                f.write(piece)
        if total != a["size_in_bytes"] or h.hexdigest() != want:
            raise ApiRefuse("downloaded archive length or outer SHA mismatch")
    finally:
        resp.close()
    return path, want


def outer_members(path: Path, *, max_uncompressed: int = 8 * 1024**3) -> dict:
    """Chunked flat-only central-directory read of one outer Actions ZIP.

    Returns {name: (size, sha256)} for members verified by CRC/length, with
    each member streamed to a bounded temporary buffer rather than a dict of
    all 4 GB of bytes. No extraction, no execution of any content.
    """
    out = {}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise ApiRefuse("archive has no members")
            total, seen = 0, set()
            for i in infos:
                name = i.filename
                if not isinstance(name, str) or not name or name != name.strip() \
                        or "\\" in name or "/" in name or name.startswith(".") \
                        or ".." in name or "\x00" in name:
                    raise ApiRefuse(f"unsafe member path: {name!r}")
                fr._check_asset_name(name)
                if name in seen or name.lower() in {x.lower() for x in seen}:
                    raise ApiRefuse(f"duplicate or case-colliding member: {name}")
                seen.add(name)
                mode = (i.external_attr >> 16) & 0o170000
                if i.flag_bits & 0x1 or mode not in (0, 0o100000) or i.is_dir():
                    raise ApiRefuse(f"special or encrypted ZIP member: {name}")
                if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ApiRefuse(f"unexpected compression for {name}")
                if i.file_size <= 0 or i.file_size > max_uncompressed:
                    raise ApiRefuse(f"member size out of bounds: {name}")
                total += i.file_size
                if total > max_uncompressed:
                    raise ApiRefuse("archive exceeds the uncompressed budget")
                h, size = hashlib.sha256(), 0
                with zf.open(i, "r") as src:
                    while True:
                        piece = src.read(DOWNLOAD_CHUNK)
                        if not piece:
                            break
                        size += len(piece)
                        h.update(piece)
                if size != i.file_size:
                    raise ApiRefuse(f"member length mismatch: {name}")
                out[name] = (size, h.hexdigest())
    except ApiRefuse:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError) as e:
        raise ApiRefuse(f"invalid Actions archive: {e}") from e
    return out


def stream_asset(zf, info, dest: Path, *, owned: bool = False) -> tuple[int, str]:
    """Stream one verified member to disk; return (size, sha256).

    `owned=True` means the caller already created `dest` exclusively and owns
    it, so "wb" reopens only OUR file. Default "wb" retains the historical
    offline rehearsal behaviour; callers that need no-overwrite guarantees
    create the file first with "xb" inside their own private directory.
    """
    h, size = hashlib.sha256(), 0
    with zf.open(info, "r") as src, dest.open("wb") as f:
        while True:
            piece = src.read(DOWNLOAD_CHUNK)
            if not piece:
                break
            size += len(piece)
            h.update(piece)
            f.write(piece)
    if size != info.file_size:
        raise ApiRefuse(f"member length mismatch: {info.filename}")
    return size, h.hexdigest()


def _cleanup_owned(paths: list) -> None:
    """Delete ONLY files this call created; never touch foreign names/links."""
    seen = set()
    for p in list(paths):
        try:
            if p.is_symlink():
                p.unlink(missing_ok=True)
            elif p.is_file():
                p.unlink(missing_ok=True)
            seen.add(p)
        except OSError:
            pass
    for p in seen:
        while p in paths:
            paths.remove(p)


def _check_platform_members(infos, expected):
    """Budget only the exact filenames from the reviewed platform group."""
    return fr.check_declared_members(
        infos, frozenset(expected), per_member={key: MAX_UPLOAD_READ for key in expected},
        total_limit=8 * 1024**3)


def collect_first_handles(client, snapshot, s, *, workdir: Path,
                          task: fr.TaskContext = fr.INVENTORY_COLLECTION) -> dict:
    """First-pass STREAMING inventory: 15 REST carriers -> 29 handles + evidence.

    An explicit reviewed task is required; the historical COMPLETED_RUN_TASK
    is never a default. There is no inventory carrier, no prior plan/sums/
    inventory ID or outer SHA. Each of the 14 producing carriers is
    downloaded ONCE by real ID into a NEW private work directory created for
    this call; only already-verified metadata/members are streamed to disk.
    The 29th sums handle and the canonical plan/sums/parity/fingerprint
    evidence are GENERATED by the shared pure `fr.generate_first_pass` from
    those verified rows, never read back as a whole multi-GB corpus and
    never taken from a second in-memory fixture.

    Returns {"handles": 29 disk handles, "evidence": {...}, "first-pass": {...},
             "carrier-metadata": ...}. No write authority or approval.
    """
    if task is not fr.INVENTORY_COLLECTION and task is not fr.TAG_COLLECTION and task is not fr.TAG_COMPLETE:
        raise ApiRefuse("first streaming collection needs the reviewed task")
    if s.plan_sha256 is not None or s.inventory_id or s.inventory_outer_sha256 \
            or s.sums_sha256 or s.parity_sha256:
        raise ApiRefuse("first collection must not carry a prior inventory receipt")
    fr.validate_source(s, snapshot, task)
    observed = fr.check_first_collection_jobs(snapshot, task)
    groups = fr.expected_groups(s.version)
    lite_name = fr.lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    par_name = fr.parity_artifact_name(s.run_id)
    inv_name = fr.inventory_artifact_name(s.run_id)
    wanted = set(groups) | {lite_name, par_name}
    if task is not fr.TAG_COMPLETE and any(a.get("name") == inv_name for a in snapshot["artifacts"]):
        raise ApiRefuse("an inventory carrier already exists before first collection")
    metas = {}
    for name in sorted(wanted):
        rows = [a for a in snapshot["artifacts"] if a["name"] == name]
        if len(rows) != 1:
            raise ApiRefuse("archive name is not unique in REST metadata")
        metas[name] = rows[0]
    contributor = "contributor-snapshot-" + s.run_id + "-1"
    if len(snapshot["artifacts"]) != (16 if task is fr.TAG_COMPLETE else 15) or contributor not in {
            a.get("name") for a in snapshot["artifacts"]}:
        raise ApiRefuse("first collection needs exactly the 15 REST carriers")
    # A NEW private directory owned by this call: no foreign file, link or
    # concurrent placeholder can be overwritten by "wb" or POSIX rename.
    import tempfile as _tempfile
    private = Path(_tempfile.mkdtemp(prefix="first-pass-", dir=str(workdir)))
    handles, owned, archive_rows = {}, [], []
    downloaded_ids, parity_bytes = [], None
    success = False
    report, cases, evidence, pa_row = None, None, None, None
    try:
        for name in sorted(wanted):
            path, digest = download_archive(client, snapshot, s, name,
                                            workdir=private)
            owned.append(path)
            downloaded_ids.append(str(metas[name]["id"]))
            # The FULL central-directory gate runs BEFORE outer_members (the
            # first decompression of any member). No `_zip_members`/read_bytes
            # path may precede it.
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                if name in groups:
                    gate = _check_platform_members(infos, groups[name])
                elif name == lite_name:
                    product = f"photocraft-lite-{s.version}.zip"
                    sidecar = product + ".sha256"
                    gate = fr.check_declared_members(
                        infos, frozenset({product, sidecar, "ci-provenance.json",
                                          "verification.json"}),
                        per_member={product: fr.LITE_INNER_BUDGET,
                                    sidecar: fr.LITE_SIDECAR_BUDGET},
                        total_limit=fr.LITE_REPORT_BUDGET)
                else:
                    gate = fr.check_declared_members(infos, frozenset({"parity.json"}))
            if name == lite_name:
                declared = gate
                fr.check_lite_declared_sizes(declared)
                members = outer_members(path,
                                        max_uncompressed=fr.LITE_REPORT_BUDGET)
            else:
                members = outer_members(path)
            a = metas[name]
            wr = a["workflow_run"]
            if digest != str(a["digest"]).removeprefix("sha256:") \
                    or str(wr.get("id")) != s.run_id \
                    or wr.get("head_sha") != s.source_sha \
                    or wr.get("head_branch") != s.tag \
                    or str(wr.get("repository_id")) != s.repository_id \
                    or str(wr.get("head_repository_id")) != s.repository_id:
                raise ApiRefuse(f"artifact {name}: REST or workflow_run mismatch")
            expect = set(groups[name]) if name in groups else (
                {f"photocraft-lite-{s.version}.zip",
                 f"photocraft-lite-{s.version}.zip.sha256",
                 "ci-provenance.json", "verification.json"}
                if name == lite_name else {"parity.json"})
            if set(members) != expect:
                raise ApiRefuse(f"artifact {name}: exact flat member set mismatch")
            if name in groups:
                archive_rows.append({"role": "platform", "artifact-id": str(a["id"]),
                                     "name": a["name"],
                                     "bytes": a["size_in_bytes"], "sha256": digest,
                                     "expires_at": a["expires_at"],
                                     "members": sorted(members)})
            elif name == lite_name:
                lo = snapshot["lite_outputs"]
                # The SAME bounded shared verifier; only the four Lite members
                # are read, into this call's private directory.
                got, sem = {}, []
                with zipfile.ZipFile(path, "r") as zf:
                    infos = zf.infolist()
                    for info in infos:
                        dest = private / ("semantic-" + info.filename)
                        fd = dest.open("xb"); fd.close()
                        sem.append(dest); owned.append(dest)
                        size, sha = stream_asset(zf, info, dest, owned=True)
                        if size != declared[info.filename] \
                                or size != members[info.filename][0] \
                                or sha != members[info.filename][1]:
                            raise ApiRefuse("semantic member differs from its hash")
                        got[info.filename] = dest.read_bytes()
                fr.verify_lite_report(s, got, lo, snapshot, task=task,
                                      declared_sizes=declared)
                archive_rows.append({
                    "role": "lite", "artifact-id": str(a["id"]), "name": a["name"],
                    "bytes": a["size_in_bytes"], "sha256": digest,
                    "expires_at": a["expires_at"], "members": sorted(got),
                    "lite-outputs": dict(sorted(lo.items()))})
            else:
                pa_row = a
            # Stream the publishable members ONCE as real disk handles.
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    key = info.filename
                    if name in groups or key in (
                            f"photocraft-lite-{s.version}.zip",
                            f"photocraft-lite-{s.version}.zip.sha256"):
                        dest = private / (str(a["id"]) + "-" + key)
                        fd = dest.open("xb"); fd.close()
                        owned.append(dest)
                        size, sha = stream_asset(zf, info, dest, owned=True)
                        if size != members[key][0] or sha != members[key][1]:
                            raise ApiRefuse(f"streamed member differs from its hash: {key}")
                        if key in handles:
                            raise ApiRefuse(f"asset streamed twice: {key}")
                        handles[key] = AssetHandle(key, dest, size, sha)
                    elif key == "parity.json":
                        dest = private / "first-parity.json"
                        fd = dest.open("xb"); fd.close()
                        owned.append(dest)
                        size, sha = stream_asset(zf, info, dest, owned=True)
                        if size != gate[key] or size > fr.LITE_JSON_BUDGET:
                            raise ApiRefuse("parity report exceeds its declared budget")
                        parity_bytes = dest.read_bytes()
        if tuple(sorted(handles)) != tuple(sorted(set(
                fr.expected_asset_names(s.version)) - {fr.SHA256SUMS_NAME})):
            raise ApiRefuse("streamed handles are not the reviewed 28-file matrix")
        # Independent parity verification from the REAL disk handles, no
        # second downloaded copy and no self-reported digest as a trust anchor.
        assert parity_bytes is not None
        if len(parity_bytes) > fr.LITE_JSON_BUDGET:
            raise ApiRefuse("parity carrier exceeds its bounded size")
        report = fr._json(parity_bytes.decode("utf-8"))
        cases = report.get("cases")
        evidence = _streamed_parity_digests(
            s, snapshot, private, handles,
            f"photocraft-web-{s.version}.zip",
            f"photocraft-lite-{s.version}.zip")
        for k, v in evidence.items():
            if report.get(k) != v:
                raise ApiRefuse(f"parity report disagrees with the real input on {k}")
        if report.get("web-artifact-id") != str(metas["release-web"]["id"]) \
                or report.get("lite-artifact-id") != str(metas[lite_name]["id"]):
            raise ApiRefuse("parity report does not name this run's real Web/Lite IDs")
        # The frozen independent parity raw copy supplied by the OFFLINE
        # transport layer, never by the carrier itself.
        independent = snapshot.get("parity-raw-bytes")
        if task is fr.TAG_COMPLETE:
            # Job outputs are unavailable after completion. Compare to the
            # digest in the separate inventory, then regenerate both files
            # from the real members and compare every byte on readback.
            if hashlib.sha256(parity_bytes).hexdigest() != snapshot.get("inventory-parity-sha256"):
                raise ApiRefuse("parity bytes differ from the completed inventory")
        elif not isinstance(independent, bytes) or independent != parity_bytes:
            raise ApiRefuse("parity carrier lacks the independent raw-byte copy")
        if fr.is_tag_reader(task) and parity_bytes != (
                json.dumps(report, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False).encode() + b"\n"):
            raise ApiRefuse("tag parity must be canonical JSON with one LF")
        # The SAME pure deterministic generator used by the in-memory path.
        rows = {n: {"bytes": h.bytes, "sha256": h.sha256}
                for n, h in handles.items()}
        class _Parity:
            artifact_id = str(pa_row["id"])
            name = pa_row["name"]
            size_in_bytes = pa_row["size_in_bytes"]
            digest = str(pa_row["digest"]).removeprefix("sha256:")
            expires_at = pa_row["expires_at"]
        first = fr.generate_first_pass(
            s, snapshot, rows, archive_rows, _Parity(), parity_bytes,
            report, cases, evidence, task=task, observed=observed)
        sums_path = private / "SHA256SUMS.txt"
        with sums_path.open("xb") as f:
            f.write(first["sums"])
        owned.append(sums_path)
        handles[fr.SHA256SUMS_NAME] = AssetHandle(
            fr.SHA256SUMS_NAME, sums_path, len(first["sums"]),
            first["sums-sha256"])
        if canonical_fingerprints(handles) != first["fingerprints"]:
            raise ApiRefuse("29 handles differ from the generated first-pass plan")
        ev = {"plan-bytes": first["plan_bytes"], "sums-bytes": first["sums"],
              "plan-sha256": first["plan-sha256"],
              "sums-sha256": first["sums-sha256"],
              "parity-sha256": first["parity-sha256"],
              "fingerprints": first["fingerprints"]}
        success = True
        return {"handles": handles, "evidence": ev, "first-pass": first,
                "carrier-metadata": {"downloaded-ids": tuple(downloaded_ids),
                                     "carriers": tuple(sorted(wanted)),
                                     "lite-name": lite_name,
                                     "parity-name": par_name,
                                     "workdir": str(private)}}
    except (ApiRefuse, fr.Refuse, OSError, ValueError) as e:
        # ONLY this call's files are cleaned; the private directory itself is
        # removed when empty. Foreign files/links in `workdir` are untouched.
        _cleanup_owned(owned)
        raise ApiRefuse("first-pass collection failed: "
                        + redact(str(e), client._secrets())) from None
    finally:
        # ONLY on failure: remove this call's private directory, which is
        # exclusively ours; foreign files/links in `workdir` are untouched.
        # Success keeps the directory because the 29 handles live there.
        if not success:
            _cleanup_owned(owned)
            try:
                private.rmdir()
            except OSError:
                pass


def build_handles(client, snapshot, s, *, workdir: Path,
                  task: fr.TaskContext = fr.COMPLETED_RUN_TASK) -> dict:
    """The ONE production inventory path: 29 disk handles, never 4 GB in RAM.

    Each carrier is downloaded once by immutable ID, verified by REST digest
    and streamed member-by-member to a temporary file while its SHA256 is
    computed. The global sums are produced from those 28 verified digests;
    no asset bytes are read again. `fr.build_inventory` is a fixture-only
    in-memory checker used by the offline rehearsal's first pass, never by a
    real 4 GB writer job.
    """
    groups = fr.expected_groups(s.version)
    lite_name = fr.lite_artifact_name(s.version, s.source_sha, s.run_id, s.run_attempt)
    inv_name = fr.inventory_artifact_name(s.run_id)
    par_name = fr.parity_artifact_name(s.run_id)
    wanted = set(groups) | {lite_name, inv_name, par_name}
    metas = {}
    for name in sorted(wanted):
        metas[name] = [a for a in snapshot["artifacts"] if a["name"] == name]
        if len(metas[name]) != 1:
            raise ApiRefuse("archive name is not unique in REST metadata")
    handles = {}
    for name in sorted(wanted):
        path, digest = download_archive(client, snapshot, s, name, workdir=workdir)
        # Lite: check the central directory's DECLARED uncompressed sizes
        # BEFORE outer_members decompresses anything. Other carriers keep
        # their existing bounded budget (8 GiB) and one download per ID.
        declared = None
        if name == lite_name:
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    declared = {i.filename: i.file_size for i in zf.infolist()}
                fr.check_lite_declared_sizes(declared)
            except (ApiRefuse, fr.Refuse, OSError, ValueError,
                    zipfile.BadZipFile) as e:
                path.unlink(missing_ok=True)
                raise ApiRefuse("Lite declared-size check failed: "
                                + redact(str(e), client._secrets())) from None
            members = outer_members(path, max_uncompressed=fr.LITE_REPORT_BUDGET)
        else:
            members = outer_members(path)
        a = metas[name][0]
        wr = a["workflow_run"]
        if digest != str(a["digest"]).removeprefix("sha256:") \
                or str(wr.get("id")) != s.run_id or wr.get("head_sha") != s.source_sha \
                or wr.get("head_branch") != s.tag \
                or str(wr.get("repository_id")) != s.repository_id \
                or str(wr.get("head_repository_id")) != s.repository_id:
            raise ApiRefuse(f"artifact {name}: REST or workflow_run mismatch")
        expect = set(groups[name]) if name in groups else (
            {f"photocraft-lite-{s.version}.zip", f"photocraft-lite-{s.version}.zip.sha256",
             "ci-provenance.json", "verification.json"} if name == lite_name else
            {"parity.json"} if name == par_name else {"plan.json", "SHA256SUMS.txt"})
        if set(members) != expect:
            raise ApiRefuse(f"artifact {name}: exact flat member set mismatch")
        if name == lite_name:
            # The SAME bounded semantic verifier as the in-memory inventory
            # pass. Every scratch and final path belongs to a NEW private
            # directory created by this call, so no foreign name, dangling
            # link or concurrent placeholder can be overwritten by "wb" or
            # by POSIX rename. Ownership is acquired only AFTER exclusive
            # creation succeeds; all owned paths are cleaned on any failure,
            # including a failure between the two adoptions.
            got, owned, adopted = {}, [], {}
            publish = (f"photocraft-lite-{s.version}.zip",
                       f"photocraft-lite-{s.version}.zip.sha256")
            private = None
            try:
                import tempfile as _tempfile
                private = Path(_tempfile.mkdtemp(
                    prefix="lite-semantic-", dir=str(workdir)))
                with zipfile.ZipFile(path, "r") as zf:
                    infos = zf.infolist()
                    for info in infos:
                        dest = private / ("semantic-" + info.filename)
                        # Exclusive create, then register ownership before
                        # stream_asset can write a single byte.
                        fd = dest.open("xb")
                        fd.close()
                        owned.append(dest)
                    for key in publish:
                        if key in handles:
                            raise ApiRefuse(f"asset streamed twice: {key}")
                    for info, dest in zip(infos, owned):
                        size, sha = stream_asset(zf, info, dest)
                        if size != declared[info.filename] \
                                or size != members[info.filename][0] \
                                or sha != members[info.filename][1]:
                            raise ApiRefuse("semantic member differs from its hash")
                        got[info.filename] = dest.read_bytes()
                fr.verify_lite_report(s, got, snapshot["lite_outputs"], snapshot,
                                      task=task,
                                      declared_sizes=declared)
                # Adopt publishable members by rename into the workdir, with
                # exclusive-create ("x") destinations: no overwrite of a
                # foreign placeholder, no POSIX rename clobber.
                for key, f in zip((i.filename for i in infos), list(owned)):
                    if key in publish:
                        final = workdir / (str(a["id"]) + "-" + key)
                        if final.exists() or final.is_symlink():
                            raise ApiRefuse(f"asset destination already exists: {key}")
                        with final.open("xb") as out_f:
                            out_f.write(f.read_bytes())
                        f.unlink()
                        owned.remove(f)
                        adopted[key] = final
                        handles[key] = AssetHandle(key, final, members[key][0], members[key][1])
                    else:
                        f.unlink()
                        owned.remove(f)
            except (ApiRefuse, fr.Refuse, OSError, ValueError) as e:
                _cleanup_owned(owned)
                # Also remove any already-adopted final file of THIS call.
                for key in publish:
                    if key in adopted:
                        try:
                            adopted[key].unlink(missing_ok=True)
                            handles.pop(key, None)
                        except OSError:
                            pass
                path.unlink(missing_ok=True)
                raise ApiRefuse(f"Lite semantic check failed: "
                                + redact(str(e), client._secrets())) from None
            finally:
                if private is not None:
                    try:
                        private.rmdir()
                    except OSError:
                        pass
        if name != lite_name:
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    key = info.filename
                    if name in groups:
                        dest = workdir / (str(a["id"]) + "-" + key)
                        size, sha = stream_asset(zf, info, dest)
                        if size != members[key][0] or sha != members[key][1]:
                            raise ApiRefuse(f"streamed member differs from its hash: {key}")
                        if key in handles:
                            raise ApiRefuse(f"asset streamed twice: {key}")
                        handles[key] = AssetHandle(key, dest, size, sha)
        path.unlink()   # the outer ZIP is no longer needed; only verified files stay
    if tuple(sorted(handles)) != tuple(sorted(set(
            fr.expected_asset_names(s.version)) - {fr.SHA256SUMS_NAME})):
        raise ApiRefuse("streamed handles are not the reviewed 28-file matrix")
    sums = fr.sums_from_fingerprints(
        {n: h.sha256 for n, h in handles.items()})
    sums_path = workdir / "SHA256SUMS.txt"
    sums_path.write_bytes(sums)
    handles[fr.SHA256SUMS_NAME] = AssetHandle(
        fr.SHA256SUMS_NAME, sums_path, len(sums), hashlib.sha256(sums).hexdigest())
    canonical_fingerprints(handles)   # the shared 29-row view, no asset reads
    return handles


def verify_first_pass_carrier(client, s, snapshot, carrier: dict,
                              handles: dict, *, workdir: Path,
                              task: fr.TaskContext = fr.INVENTORY_COLLECTION,
                              metadata_only: bool = False) -> dict:
    """Read back the 16th carrier against independent first-pass data.

    Re-reads the carrier by its real immutable ID from the injected offline
    client, verifies its outer digest, then compares its plan.json and
    SHA256SUMS.txt bytes with the generated first-pass evidence, the 29 real
    disk handles and the independent parity raw bytes. `metadata_only` never
    reports a complete result. No write authorization or approval is given.
    """
    if task is not fr.INVENTORY_COLLECTION and task is not fr.TAG_READBACK and task is not fr.TAG_COMPLETE:
        raise ApiRefuse("first-pass carrier needs the reviewed collection task")
    if not isinstance(carrier, dict) or not isinstance(handles, dict):
        raise ApiRefuse("first-pass carrier needs real evidence and 29 handles")
    inv_id = str(carrier.get("inventory-id", ""))
    outer = carrier.get("inventory-outer-sha256")
    if not fr.DECIMAL_RE.fullmatch(inv_id) \
            or not isinstance(outer, str) or not fr.SHA256_RE.fullmatch(outer):
        raise ApiRefuse("16th carrier has no real immutable ID or outer SHA")
    name = fr.inventory_artifact_name(s.run_id)
    # The declared inventory ID/outer MUST be the real REST row selected by
    # exact name in this snapshot, not a same-name/different-ID substitute.
    rows = [x for x in snapshot.get("artifacts", []) if x.get("name") == name]
    if len(rows) != 1 or str(rows[0].get("id")) != inv_id \
            or str(rows[0].get("digest")) != "sha256:" + outer \
            or rows[0].get("expired") is not False or not rows[0].get("expires_at"):
        raise ApiRefuse("16th carrier is not the real named REST artifact")
    a = client.get(f"{REPO}/actions/artifacts/{inv_id}", "first-pass-carrier")
    if str(a.get("id")) != inv_id or a.get("name") != name \
            or a.get("digest") != "sha256:" + outer:
        raise ApiRefuse("16th carrier does not match one real offline artifact")
    if fr.is_tag_reader(task):
        wr = a.get("workflow_run") or {}
        if (a.get("expired") is not False or a.get("expires_at") != rows[0]["expires_at"]
                or a.get("size_in_bytes") != rows[0]["size_in_bytes"]
                or any(str(wr.get(k)) != v for k, v in rows[0]["workflow_run"].items())):
            raise ApiRefuse("inventory identity GET differs from the attempt artifact list")
    ev = carrier.get("evidence")
    if not isinstance(ev, dict):
        raise ApiRefuse("16th carrier has no first-pass evidence")
    # A carrier may not keep a stale self-reported byte blob: any recorded
    # `carrier-bytes` must itself hash to the declared outer SHA. The real
    # proof is still the independent by-ID download below, never self-report.
    recorded = carrier.get("carrier-bytes")
    if recorded is not None and (not isinstance(recorded, bytes)
                                 or hashlib.sha256(recorded).hexdigest() != outer):
        raise ApiRefuse("16th carrier bytes differ from the declared outer SHA")
    path, _ = download_archive(client, snapshot, s, name, workdir=workdir)
    try:
        # Full central-directory gate BEFORE decompression/read_bytes.
        with zipfile.ZipFile(path, "r") as zf:
            gate = fr.check_declared_members(
                zf.infolist(), frozenset({"plan.json", "SHA256SUMS.txt"}),
                per_member={"plan.json": fr.LITE_JSON_BUDGET,
                            "SHA256SUMS.txt": fr.LITE_JSON_BUDGET},
                total_limit=fr.LITE_REPORT_BUDGET)
            if any(i.external_attr & 0x10 for i in zf.infolist()):
                raise ApiRefuse("inventory has a directory attribute")
        members = outer_members(path, max_uncompressed=fr.LITE_REPORT_BUDGET)
        if set(members) != set(gate) or any(
                size != gate[key] for key, (size, _sha) in members.items()):
            raise ApiRefuse("16th carrier declared sizes differ from streamed")
        got, owned = {}, []
        import tempfile as _tempfile
        cdir = Path(_tempfile.mkdtemp(prefix="carrier-first-", dir=str(workdir)))
        try:
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    dest = cdir / info.filename
                    fd = dest.open("xb"); fd.close()
                    owned.append(dest)
                    size, sha = stream_asset(zf, info, dest, owned=True)
                    if size != gate[info.filename] \
                            or size != members[info.filename][0] \
                            or sha != members[info.filename][1]:
                        raise ApiRefuse("carrier member differs from its hash")
                    if size <= fr.LITE_JSON_BUDGET:
                        got[info.filename] = dest.read_bytes()
                    else:
                        raise ApiRefuse("16th carrier member exceeds read budget")
        finally:
            _cleanup_owned(owned)
            try:
                cdir.rmdir()
            except OSError:
                pass
        if got["plan.json"] != ev["plan-bytes"] \
                or got["SHA256SUMS.txt"] != ev["sums-bytes"]:
            raise ApiRefuse("16th carrier bytes differ from the first-pass evidence")
        fps = canonical_fingerprints(handles)
        if tuple(sorted(fps, key=lambda r: r["name"])) != ev["fingerprints"]:
            raise ApiRefuse("29 handles differ from the first-pass fingerprints")
        if any(r["name"] == fr.SHA256SUMS_NAME and r["sha256"] != ev["sums-sha256"]
               for r in fps):
            raise ApiRefuse("global sums handle differs from first-pass evidence")
        if metadata_only:
            return {"carrier-verified": False, "metadata-only": True,
                    "inventory-id": inv_id, "plan-assets": 29}
        # Real disk handles, each re-read once in bounded chunks; the
        # independent parity raw bytes are bound by the frozen plan.
        for n, h in handles.items():
            if not isinstance(h, AssetHandle) or h.name != n or not h.path.is_file() \
                    or h.path.stat().st_size != h.bytes:
                raise ApiRefuse(f"first-pass handle is not a real file: {n}")
            digest, size = hashlib.sha256(), 0
            with h.path.open("rb") as src:
                while (piece := src.read(DOWNLOAD_CHUNK)):
                    size += len(piece)
                    digest.update(piece)
            if size != h.bytes or digest.hexdigest() != h.sha256:
                raise ApiRefuse(f"first-pass handle changed on disk: {n}")
        plan = fr._json(got["plan.json"].decode("utf-8"))
        rows = plan.get("assets")
        if not isinstance(rows, list) or len(rows) != 29 \
                or tuple(sorted(rows, key=lambda r: r["name"])) != fps:
            raise ApiRefuse("carrier plan does not reproduce the 29 fingerprints")
        if hashlib.sha256(got["plan.json"]).hexdigest() != ev["plan-sha256"]:
            raise ApiRefuse("carrier plan SHA differs from first-pass evidence")
        return {"carrier-verified": True, "inventory-id": inv_id,
                "inventory-outer-sha256": outer, "plan-assets": 29,
                "streamed-handles": len(handles),
                "sums-sha256": ev["sums-sha256"],
                "parity-sha256": ev["parity-sha256"]}
    finally:
        path.unlink(missing_ok=True)


def verify_inventory_receipt(client, s, snapshot, *, workdir: Path,
                             expected_bytes: bytes | None = None,
                             trusted_parity: dict | None = None,
                             handles: dict | None = None,
                             metadata_only: bool = False) -> dict:
    """Bind the trusted inventory ID + outer SHA to the real carrier bytes.

    B3: the immutable carrier's `plan.json` and `SHA256SUMS.txt` are real
    downloaded bytes, not a name-only anchor. Its global sums must equal the
    29th asset; its plan fingerprints must equal the frozen 29-handle set.
    A complete `carrier-verified` result additionally requires the frozen
    plan's independent parity evidence and all 29 real DISK handles, from
    which the six reviewed digests are recomputed again. `metadata_only` is
    a preliminary metadata read only; it NEVER reports a complete result.
    """
    if metadata_only:
        if trusted_parity is not None or handles is not None:
            raise ApiRefuse("metadata-only read cannot claim complete evidence")
    elif not isinstance(trusted_parity, dict) or not isinstance(handles, dict) \
            or not handles:
        raise ApiRefuse("inventory receipt needs the trusted parity and 29 real handles")
    a = client.get(f"{REPO}/actions/artifacts/{s.inventory_id}", "inventory-receipt")
    if str(a.get("id")) != s.inventory_id \
            or a.get("name") != fr.inventory_artifact_name(s.run_id) \
            or a.get("digest") != "sha256:" + s.inventory_outer_sha256:
        raise ApiRefuse("inventory receipt does not match one real artifact")
    path, _ = download_archive(client, snapshot, s, a["name"], workdir=workdir)
    members = outer_members(path)
    if set(members) != {"plan.json", "SHA256SUMS.txt"}:
        raise ApiRefuse("inventory carrier has unexpected members")
    with zipfile.ZipFile(path, "r") as zf:
        sums_path = workdir / "carrier-SHA256SUMS.txt"
        stream_asset(zf, next(i for i in zf.infolist() if i.filename == "SHA256SUMS.txt"), sums_path)
        plan_path = workdir / "carrier-plan.json"
        stream_asset(zf, next(i for i in zf.infolist() if i.filename == "plan.json"), plan_path)
    sums_bytes = sums_path.read_bytes()
    if expected_bytes is not None and sums_bytes != expected_bytes:
        raise ApiRefuse("inventory carrier sums differ from the frozen 29th asset")
    plan = fr._json(plan_path.read_text(encoding="utf-8"))
    rows = plan.get("assets")
    # B3: bind EVERY carrier row to the reviewed 29-name matrix and to well
    # formed positive sizes and bare SHA256 digests, not just the row count.
    if not isinstance(rows, list) or len(rows) != len(fr.expected_asset_names(s.version)) \
            or len(rows) != 29 \
            or tuple(sorted(r.get("name", "") for r in rows)) != \
            fr.expected_asset_names(s.version) or any(
                not isinstance(r, dict) or not isinstance(r.get("bytes"), int)
                or r["bytes"] <= 0 or not fr.SHA256_RE.fullmatch(str(r.get("sha256", "")))
                for r in rows):
        raise ApiRefuse("inventory carrier plan is not the reviewed 29-asset matrix")
    if hashlib.sha256(plan_path.read_bytes()).hexdigest() != s.plan_sha256:
        raise ApiRefuse("inventory carrier plan bytes differ from the trusted plan SHA")
    if metadata_only:
        path.unlink()
        return {"id": s.inventory_id, "name": a["name"], "digest": a["digest"],
                "carrier-verified": False, "metadata-only": True,
                "plan-assets": len(rows), "plan-bytes-sha256": s.plan_sha256,
                "sums-sha256": hashlib.sha256(sums_bytes).hexdigest()}
    # The trusted parity is the independently produced frozen plan, never the
    # carrier's own `plan["parity"]` (which is DATA under verification here).
    parity = plan.get("parity")
    if not isinstance(parity, dict) or trusted_parity is parity:
        raise ApiRefuse("inventory carrier plan is not independent parity evidence")
    for k in fr.pe.DIGEST_FIELDS:
        fr._check_sha256(trusted_parity.get(k))
    # Every handle must be one real, still-intact on-disk file of the reviewed
    # 29-name matrix; a name-only dict or a stale path cannot vouch for bytes.
    if canonical_fingerprints(handles) != tuple(
            sorted(rows, key=lambda r: r["name"])):
        raise ApiRefuse("streamed handles are not the reviewed 29-file matrix")
    for n, h in handles.items():
        if not isinstance(h, AssetHandle) or h.name != n or not h.path.is_file() \
                or h.path.stat().st_size != h.bytes:
            raise ApiRefuse(f"streamed handle is not a real file: {n}")
        digest, size = hashlib.sha256(), 0
        with h.path.open("rb") as src:
            while (piece := src.read(DOWNLOAD_CHUNK)):
                size += len(piece)
                digest.update(piece)
        if size != h.bytes or digest.hexdigest() != h.sha256:
            raise ApiRefuse(f"streamed handle changed on disk: {n}")
    # Same six reviewed digests, now recomputed from the 29 DISK handles and
    # compared against the frozen plan's parity evidence, not a self-report.
    real = _streamed_parity_digests(
        s, snapshot, workdir, handles,
        f"photocraft-web-{s.version}.zip",
        f"photocraft-lite-{s.version}.zip")
    if any(parity.get(k) != v or trusted_parity.get(k) != v
           for k, v in real.items()):
        raise ApiRefuse("streamed parity evidence differs from the frozen plan")
    path.unlink()
    return {"id": s.inventory_id, "name": a["name"], "digest": a["digest"],
            "carrier-verified": True, "plan-assets": len(rows),
            "parity-evidence-verified": True, "streamed-handles": len(handles),
            "plan-bytes-sha256": s.plan_sha256,
            "sums-sha256": hashlib.sha256(sums_bytes).hexdigest()}


def _streamed_parity_digests(s, snapshot, workdir: Path, handles: dict,
                             web_name: str, lite_name: str) -> dict:
    """Recompute the six reviewed SHA fields from the streamed DISK handles."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "parity_evidence", Path(__file__).with_name("parity_evidence.py"))
    pe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pe)
    web, lite = handles[web_name], handles[lite_name]
    web_outer = next(a["digest"].removeprefix("sha256:")
                     for a in snapshot["artifacts"] if a["name"] == "release-web")
    lite_outer = next(a["digest"].removeprefix("sha256:")
                      for a in snapshot["artifacts"]
                      if a["name"] == fr.lite_artifact_name(
                          s.version, s.source_sha, s.run_id, s.run_attempt))
    web_wasm_sha, _ = pe.web_wasm_from_zip(web.path, s.version, workdir=workdir)
    lite_wasm_sha = pe.lite_wasm_from_zip(lite.path, s.version)
    return dict(zip(pe.DIGEST_FIELDS,
                    (web_outer, lite_outer, web.sha256, lite.sha256,
                     web_wasm_sha, lite_wasm_sha)))


# ---------------------------------------------------------------------------
# Complete read view; any error is explicit and stops all writes
# ---------------------------------------------------------------------------

def _release(r) -> dict:
    # Keep the full real author object (login/id/type), never just a login.
    # `repository` is a real REST field where present; never hardcode "this
    # repo" so a wrong-fork check is actually reachable through the adapter.
    return {"id": str(r.get("id")), "tag_name": r.get("tag_name"),
            "draft": r.get("draft"), "prerelease": r.get("prerelease"),
            "author": r.get("author"),
            "body": r.get("body") or "", "target_commitish": r.get("target_commitish"),
            "repository": r.get("repository"), "published_at": r.get("published_at")}


def _asset(a, release_id: str | None = None) -> dict:
    # B5/M1: bind every real asset row to the exact Release ID that owns it.
    out = {"id": str(a.get("id")), "name": a.get("name"), "state": a.get("state"),
           "size": a.get("size"), "digest": a.get("digest"),
           "content_type": a.get("content_type")}
    if release_id is not None:
        out["release-id"] = release_id
    return out


def read_view(client, s, *, trusted_record: dict | None = None,
              frozen_upstream: dict | None = None) -> fr.ReadView:
    """A COMPLETE view. Read/page errors are never turned into absence.

    `frozen_upstream` is the independently sealed initial upstream read-back
    of THIS batch; every later read-back must equal it field by field.
    """
    errors = []

    def guarded(label, fn, default):
        try:
            return fn()
        except (ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
            errors.append(f"{label}: {redact(str(e), client._secrets())}")
            return default

    releases = guarded("releases", lambda: [_release(r) for r in
                       client.pages(f"{REPO}/releases", "releases")], [])
    match = [r for r in releases if r["tag_name"] == s.tag]
    known = (trusted_record or {}).get("draft-id")
    did = str(known) if known else (match[0]["id"] if len(match) == 1 else None)
    by_id = guarded("release-by-id", lambda: _release(
        client.get(f"{REPO}/releases/{did}", "release-by-id")) if did else None, None)
    assets = guarded("assets", lambda: [_asset(a, did) for a in
                     client.pages(f"{REPO}/releases/{did}/assets", "assets")] if did else [], [])
    upstream_ok = guarded(
        "upstream-recheck",
        lambda: _upstream(client, s, frozen=frozen_upstream) and True, False)
    tags_ok = guarded("tag-recheck", lambda:
                      _deref_tag(client, s.tag, root=REPO, purpose="fork-tag-ref") == s.source_sha,
                      False)
    authorization_ok = guarded("authorization-recheck", lambda: _authorization_ok(client, s), False)
    concurrency_ok = guarded("concurrency-recheck", lambda: _concurrency_ok(client, s), False)
    return fr.ReadView(releases=releases, assets=assets, release_by_id=by_id,
                       trusted_record=trusted_record, upstream_ok=upstream_ok,
                       tags_ok=tags_ok, authorization_ok=authorization_ok,
                       concurrency_ok=concurrency_ok, read_errors=tuple(errors))


def _authorization_ok(client, s) -> bool:
    """Check the exact repository by ID/full name; NO /user assumption.

    GET /user does not support an installation (GITHUB_TOKEN) token. The
    original human operator is bound from run.actor / triggering_actor ID,
    login and type; the draft author is the github-actions[bot] identity,
    checked against the Release read-back in fork_release._author_ok.
    """
    repo = client.get(REPO, "repository")
    return (str(repo.get("id")) == s.repository_id
            and repo.get("full_name") == s.repository)


def _concurrency_ok(client, s) -> bool:
    runs = client.pages(f"{REPO}/actions/workflows/{s.workflow_id}/runs",
                        "concurrency", params={"status": "in_progress"})
    for r in runs:
        if str(r.get("id")) != s.run_id and r.get("head_branch") == s.tag:
            return False
    return True


@dataclass(frozen=True)
class AttemptStore:
    """Abstract durable create-attempt contract for the external handoff record.

    This is deliberately NOT a new service, credential, permission or GitHub
    API field: the implementation must be supplied by the separately reviewed
    trusted writer job from its existing externally reviewed handoff record.
    A temporary disk file / in-process dict is NOT cross-attempt persistence;
    only `persistent=True` implementations may gate a create intent. Local
    test doubles are isolated from the production store and never enable it.
    """
    persistent: bool = False

    def confirm(self, record: dict) -> dict:
        raise NotImplementedError("no durable create-attempt store was supplied")

    def complete(self, record: dict, result: dict) -> None:
        raise NotImplementedError("no durable create-attempt store was supplied")


def _attempt_record(s, marker: str) -> dict:
    """The exact, externally reviewed fields bound to this frozen plan."""
    return {"kind": "create-attempt", "R": s.run_id, "B": s.run_attempt,
            "U": s.upstream_release_id, "tag": s.tag, "F": s.source_sha,
            "workflow-path": s.workflow_path, "workflow-sha": s.workflow_sha,
            "workflow-id": s.workflow_id, "repository": s.repository,
            "repository-id": s.repository_id,
            "inventory-id": s.inventory_id,
            "inventory-outer-sha256": s.inventory_outer_sha256,
            "plan-sha256": s.plan_sha256, "sums-sha256": s.sums_sha256,
            "marker": marker}


def _attempt_record_ok(s, rec: dict) -> bool:
    """A confirmed record may only ADD `create-attempted: True` to the plan."""
    return (isinstance(rec, dict)
            and {k: v for k, v in rec.items() if k != "create-attempted"}
            == _attempt_record(s, fr.marker(s)))



class ReadTransport:
    """`apply_draft_plan` recheck transport: GET-only, no write entry."""

    def __init__(self, client, s, *, trusted_record=None,
                 frozen_upstream=None):
        self.client, self.s = client, s
        self.trusted_record = trusted_record
        self.frozen_upstream = frozen_upstream
        self.views = []
        self.writes = []   # dry-run guard reads this; a GET-only adapter never appends

    def read(self, kind, key=None):
        if kind != "state":
            return fr.ReadResult(False, error=f"unsupported read kind: {kind}")
        view = read_view(self.client, self.s,
                         trusted_record=self.trusted_record,
                         frozen_upstream=self.frozen_upstream)
        self.views.append(view)
        if view.read_errors or not (view.upstream_ok and view.tags_ok and
                                   view.authorization_ok and view.concurrency_ok):
            return fr.ReadResult(False, error="; ".join(view.read_errors) or "recheck failed")
        return fr.ReadResult(True, value=view)

    def write(self, kind, payload=None):
        raise ApiRefuse("read-only adapter has no write entry")


# ---------------------------------------------------------------------------
# Authorization boundary for the future trusted write job (default OFF)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WriteAuthorization:
    """External, reviewed Fork configuration. This module cannot enable it.

    `enabled_since` is the approved UTC lower bound; `excluded_history` holds
    the historical tags/IDs; `writer_commit` and the file digests pin the
    reviewed writer bytes; `trusted_record` is the publisher's handoff record.
    The enable-after-new-version restriction, the expected operator and the
    writer's fixed commit all live here, on the Fork integration side, never
    in Lite packaging. There is no `enabled`, `test` or `dry_run` field.
    """
    repository: str
    repository_id: str
    actor: str
    tag: str
    version: str
    enabled_since: str
    excluded_history: tuple
    writer_commit: str
    writer_logic_sha256: str
    writer_adapter_sha256: str
    trusted_record: dict
    writer_evidence_sha256: str = ""


def _file_sha(name: str) -> str:
    return hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()


def check_authorization(s, auth: WriteAuthorization, *, client,
                        frozen_upstream=None) -> None:
    """Fail closed. No `enabled`, `test` or `dry-run` switch can bypass this.

    B1/A5: `client` is REQUIRED and the upstream `published_at` from the real
    API is the only enable-time source. There is no `client=None` fallback to
    a self-reported `Source.published_at`.
    """
    if not isinstance(auth, WriteAuthorization):
        raise ApiRefuse("write authorization was not supplied externally")
    if client is None or not isinstance(client, Client):
        raise ApiRefuse("no real read client for the authorization read-back")
    if (s.repository, s.repository_id, s.actor, s.tag, s.version) != (
            auth.repository, auth.repository_id, auth.actor, auth.tag, auth.version):
        raise ApiRefuse("trusted config does not match this candidate")
    if s.enabled_since != auth.enabled_since or set(s.excluded_history) != set(auth.excluded_history):
        raise ApiRefuse("trusted enable bound or historical exclusion differs")
    # A5/B1: the ONLY time source is the real upstream read-back, which is
    # now verified field-by-field against the frozen Source, not just its
    # published_at string.
    _upstream(client, s, frozen=frozen_upstream)
    if _version_tuple(s.version) <= (0, 24, 6):
        raise ApiRefuse("only a new version after the approved enable time is in scope")
    if not fr.SHA1_RE.fullmatch(auth.writer_commit) or not isinstance(auth.trusted_record, dict):
        raise ApiRefuse("trusted writer commit or handoff record is invalid")
    if _file_sha("fork_release.py") != auth.writer_logic_sha256 \
            or _file_sha("github_api.py") != auth.writer_adapter_sha256 \
            or _file_sha("parity_evidence.py") != auth.writer_evidence_sha256:
        raise ApiRefuse("writer file bytes differ from the reviewed digests")
    if auth.trusted_record.get("published") is True:
        raise ApiRefuse("publisher record says this release is already published")
    # The writer's fixed commit must not be F or a descendant of F: walk a
    # bounded parent chain from the writer commit and refuse if F appears.
    # Only read-only git/commits GETs, no invented GitHub fields.
    sha, seen = auth.writer_commit, set()
    for _ in range(8):
        if sha in seen or not fr.SHA1_RE.fullmatch(sha):
            raise ApiRefuse("trusted writer commit has a malformed ancestor chain")
        seen.add(sha)
        c = client.get(f"{REPO}/git/commits/{sha}", "writer-commit")
        if str(c.get("sha")) != sha:
            raise ApiRefuse("trusted writer commit read-back mismatch")
        if sha == s.source_sha:
            raise ApiRefuse("trusted writer commit is in the candidate's history")
        parents = [str(p.get("sha")) for p in (c.get("parents") or [])]
        if not parents:
            break
        sha = parents[0]


def _safe_error(e, client) -> str:
    return "write result unknown: " + redact(str(e), client._secrets())


def _body(s, upstream, flag: str) -> str:
    if not isinstance(flag, str) or flag.count(fr.MARKER_PREFIX) != 1:
        raise ApiRefuse("create intent has no unique draft marker")
    body = (f"{upstream.get('name') or s.tag}\n\n"
            f"Upstream: {fr.UPSTREAM_REPOSITORY} {s.tag} ({s.upstream_commit})\n"
            f"Fork candidate: {s.source_sha}\n"
            f"Production run: {s.run_id}/{s.run_attempt}\n"
            f"Reviewed writer: fixed commit and file digests\n"
            f"{flag}\n")
    if body.count(fr.MARKER_PREFIX) != 1:
        raise ApiRefuse("draft body marker is not unique")
    return body


class WriteTransport(ReadTransport):
    """The strictly limited HTTP write entry. Requires explicit authorization."""

    def __init__(self, read_client, write_client, s, auth, expected, receipt,
                 *, trusted_record=None, frozen_upstream=None):
        if frozen_upstream is None:
            raise ApiRefuse("first write attempt needs the independently sealed upstream")
        self.frozen_upstream = frozen_upstream
        check_authorization(s, auth, client=read_client,
                            frozen_upstream=frozen_upstream)
        super().__init__(read_client, s,
                         trusted_record=trusted_record or auth.trusted_record,
                         frozen_upstream=frozen_upstream)
        self.read_client = read_client
        receipt.bind(s, expected)   # A1: no self-consistent alternate byte set
        if tuple(sorted(expected)) != fr.expected_asset_names(s.version):
            raise ApiRefuse("expected bytes are not the reviewed 29-file matrix")
        if write_client is read_client or not isinstance(write_client, Client) \
                or write_client.credential is read_client.credential:
            raise ApiRefuse("write transport needs a separate write-scoped client")
        if receipt is None or not isinstance(receipt, rc.Receipt):
            raise ApiRefuse("write transport requires the externally reviewed Receipt")
        self.write_client, self.auth, self.expected = write_client, auth, expected
        rec = auth.trusted_record
        self.draft_id = str(rec["draft-id"]) if rec.get("draft-id") else None
        self.persist = None
        # The caller's independently sealed record is the ONLY source for
        # the create payload; never rebuilt from a later GET response.
        self.upstream = fr.frozen_upstream_mapping(frozen_upstream)
        self.attempt_store = AttemptStore()   # DEFAULT: no durable store, keep OFF

    def read(self, kind, key=None):
        res = super().read(kind, key)
        if res.ok:
            m = [r for r in res.value.releases if r["tag_name"] == self.s.tag]
            if len(m) == 1:
                self.draft_id = m[0]["id"]
        return res

    def write(self, kind, payload=None):
        check_authorization(self.s, self.auth, client=self.read_client,
                            frozen_upstream=self.frozen_upstream)
        if not isinstance(payload, dict) or not isinstance(kind, str):
            return fr.ReadResult(False, error="write result unknown: malformed intent")
        what = payload.get("kind")
        if what == "create-draft":
            return self._create(payload)
        if what == "upload":
            return self._upload(payload)
        return fr.ReadResult(False, error=f"write result unknown: unsupported kind {what}")

    def set_attempt_store(self, store: AttemptStore, *, offline_test_double=False):
        """The trusted writer job supplies its own durable handoff store.

        `offline_test_double=True` is reachable ONLY from the offline
        rehearsal module's isolated FileAttemptStore; no CLI flag, dispatch
        input or candidate artifact can enable it.
        """
        if not isinstance(store, AttemptStore) or not store.persistent:
            raise ApiRefuse("a temporary or in-process store cannot gate a create")
        if store.__class__.__name__ == "FileAttemptStore" and not offline_test_double:
            raise ApiRefuse("an offline test double is not durable handoff storage")
        self.attempt_store = store

    def _create(self, intent):
        if self.draft_id is not None:
            return fr.ReadResult(False, error="write result unknown: draft already known")
        for k, want in (("tag", self.s.tag), ("target_commitish", self.s.source_sha)):
            if intent.get(k) != want:
                return fr.ReadResult(False, error=f"write result unknown: {k} mismatch")
        if intent.get("draft") is not True or intent.get("prerelease") is not self.s.prerelease:
            return fr.ReadResult(False, error="write result unknown: not a draft")
        try:
            # Contract: BEFORE sending POST, a RELIABLE external store must
            # confirm an attempt record bound to this exact plan/attempt. A
            # lost response can then be recovered read-only; without one the
            # create intent is never sent (keep the writer OFF).
            rec = _attempt_record(self.s, intent["body-flag"])
            if not self.attempt_store.persistent:
                raise ApiRefuse("no reliable create-attempt persistence: writer stays OFF")
            confirmed = self.attempt_store.confirm(rec)
            if not _attempt_record_ok(self.s, confirmed) or \
                    not isinstance(confirmed, dict) or \
                    confirmed.get("create-attempted") is not True:
                raise ApiRefuse("create attempt was not durably confirmed for this plan")
            # LAST read BEFORE the create POST: bind to the sealed source,
            # verify the Fork tag still points at F, then build the payload
            # ONLY from that immutable record.
            _upstream(self.read_client, self.s, frozen=self.frozen_upstream)
            if _deref_tag(self.read_client, self.s.tag, root=REPO,
                          purpose="fork-tag-ref") != self.s.source_sha:
                raise ApiRefuse("Fork tag does not point at the frozen F")
            body = _body(self.s, self.upstream, intent["body-flag"])
            payload = json.dumps({"tag_name": self.s.tag,
                                  "target_commitish": self.s.source_sha,
                                  "draft": True, "prerelease": self.s.prerelease,
                                  "name": self.upstream.get("name") or self.s.tag,
                                  "body": body}, sort_keys=True).encode("utf-8")
            r = self.write_client.json_call("POST", REPO + "/releases", "create-draft",
                                            body=payload, expect=201)
            did = str(r.get("id", ""))
            fr._check_decimal(did)
            if r.get("draft") is not True or r.get("tag_name") != self.s.tag \
                    or not fr._author_ok(r.get("author")) \
                    or fr.MARKER_PREFIX not in (r.get("body") or ""):
                raise ApiRefuse("create response does not match the draft intent")
            back = self.read_client.get(f"{REPO}/releases/{did}", "create-readback")
            if str(back.get("id")) != did or back.get("draft") is not True \
                    or not fr._author_ok(back.get("author")) \
                    or intent["body-flag"] not in (back.get("body") or ""):
                raise ApiRefuse("create read-back differs from the response")
            self.draft_id = did
            # A4/B2: persist the confirmed ID to the external handoff record
            # immediately, BEFORE any upload, so a lost response can recover
            # by ID instead of adopting an unknown draft.
            self.persist = {"kind": "handoff-record", "draft-id": did,
                            "R": self.s.run_id, "B": self.s.run_attempt,
                            "inventory-id": self.s.inventory_id,
                            "plan-sha256": self.s.plan_sha256,
                            "sums-sha256": self.s.sums_sha256}
            self.trusted_record.update(self.persist)
            self.attempt_store.complete(confirmed, {"draft-id": did, "status": "confirmed"})
            return fr.ReadResult(True, value={"draft-id": did, "persist": self.persist})
        except (ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
            # The attempt record is deliberately NOT cleared: recovery after a
            # lost response must be able to discover the ID read-only.
            return fr.ReadResult(False, error=_safe_error(e, self.write_client))

    def _upload(self, intent):
        did = self.draft_id
        if did is None or not fr.DECIMAL_RE.fullmatch(str(did)):
            return fr.ReadResult(False, error="write result unknown: no confirmed draft ID")
        # Last read BEFORE every upload POST, including after a partial
        # upload: a withdrawn upstream or moved same-name tag stops all
        # further modifying requests.
        try:
            _upstream(self.read_client, self.s, frozen=self.frozen_upstream)
            if _deref_tag(self.read_client, self.s.tag, root=REPO,
                          purpose="fork-tag-ref") != self.s.source_sha:
                raise ApiRefuse("Fork tag does not point at the frozen F")
        except (ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
            return fr.ReadResult(False, error=_safe_error(e, self.write_client))
        name = intent.get("name")
        try:
            fr._check_asset_name(name)
            h = self.expected[name]
            want = fr._handle_fingerprint(name, h)
            data = (h.read(limit=want["bytes"]) if isinstance(h, AssetHandle)
                    else h)
            if want != {"name": intent.get("name"), "bytes": intent.get("bytes"),
                        "sha256": intent.get("sha256")}:
                raise ApiRefuse("upload intent does not match the verified bytes")
            quoted = urllib.parse.quote(name, safe="")
            url = (UPLOAD_ROOT + f"{REPO}/releases/{did}/assets?name={quoted}")
            req = self.write_client.build("POST", url, "upload-asset", body=data,
                                          content_type="application/octet-stream")
            resp = self.write_client._send(req)
            try:
                if resp.status != 201:
                    raise ApiRefuse(f"upload: HTTP {resp.status}")
                try:
                    a = fr._json(b"".join(resp.chunks()).decode("utf-8"))
                except (UnicodeDecodeError, ValueError, TypeError) as e:
                    raise ApiRefuse("upload: malformed response body: "
                                    + redact(str(e), self.write_client._secrets())) from None
            finally:
                resp.close()
            aid = str(a.get("id", ""))
            fr._check_decimal(aid)
            if a.get("name") != name or a.get("state") != "uploaded" \
                    or a.get("size") != want["bytes"] \
                    or (a.get("digest") is not None
                        and a.get("digest") != "sha256:" + want["sha256"]):
                raise ApiRefuse("upload response does not match the asset intent")
            # WIRING-26 section 4: a single asset is GET /releases/assets/{A}; the
            # /releases/{D}/assets/{A} shape is a real 404. Ownership of A by
            # D must first be proven from D's own fully paged asset list.
            owned = [x for x in self.read_client.pages(
                f"{REPO}/releases/{did}/assets", "upload-ownership")
                if str(x.get("id")) == aid]
            if len(owned) != 1 or owned[0].get("name") != name \
                    or owned[0].get("size") != want["bytes"] \
                    or owned[0].get("digest") != "sha256:" + want["sha256"]:
                raise ApiRefuse("uploaded asset is not owned by the target draft")
            back = self.read_client.get(f"{REPO}/releases/assets/{aid}", "upload-readback")
            if str(back.get("id")) != aid or back.get("name") != name \
                    or back.get("state") != "uploaded" or back.get("size") != want["bytes"] \
                    or back.get("digest") != "sha256:" + want["sha256"]:
                raise ApiRefuse("upload read-back differs from the response")
            return fr.ReadResult(True, value={"asset-id": aid})
        except (ApiRefuse, fr.Refuse, OSError, ValueError, KeyError, TypeError) as e:
            return fr.ReadResult(False, error=_safe_error(e, self.write_client))
