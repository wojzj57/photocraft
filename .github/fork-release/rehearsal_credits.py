#!/usr/bin/env python3
"""SHARED pure contract for the reviewed contributor snapshot carrier.

The pinned shared action
`storytold/craft-common-actions@88148a57ef09ef407d73c0f385e04cc7f4c2720a`
(`actions/refresh-contributors/refresh_contributors.py:353-360,393-400`,
`action.yml:16-22`) writes ONE flat `contributors.json` member (the fixed
`upload-artifact` strips the parent dir for a single file). Its TOP-LEVEL
object carries:
  schema (integer 1), repo (the calling repository),
  branch (GITHUB_REF_NAME), head (GITHUB_SHA),
  head_date (git %cI-normalized UTC calendar time / ISO-8601),
  commits and unattributed_commits (NON-NEGATIVE INTEGERS),
  contributors (NON-EMPTY array of records carrying `login`),
  models (POSSIBLY-EMPTY array of objects whose real entries carry a
  non-empty `id`).
The action itself checks `repo`/`head` and a non-empty `contributors`
(refresh_contributors.py:193-195,269-270,375-381,395-400).

This module only READS bytes and applies exact shape/binding checks; it has
NO client, sender, credential, socket, write path or verification stub. It
is called by BOTH the generation-side `rehearsal_originals.build` (15
carriers, collection phase) and the completed-run `form_rehearsal.
read_rehearsal` (16 carriers), so the TWO phases share ONE rule. `repo`,
`head` and `branch` are bound to the independently verified R identity,
never to the JSON's own self-report: a wrong repo, wrong commit, wrong
branch, empty array, wrong top-level type, malformed record, missing field
or duplicate is a controlled `fr.Refuse`. No personal data is emitted,
stored or logged; only short desensitised reasons and counts.
"""
from __future__ import annotations

import fork_release as fr

# Exact reviewed top-level key set (no invented or missing fields).
SNAPSHOT_KEYS = frozenset({
    "schema", "repo", "branch", "head", "head_date", "commits",
    "unattributed_commits", "contributors", "models",
})


def check_contributor_snapshot(data: bytes, *, repo: str, head: str,
                               branch: str) -> dict:
    """Verify ONE real contributor snapshot member's bytes against R."""
    if not isinstance(data, bytes) or not data.strip():
        raise fr.Refuse("contributor snapshot has no real bytes")
    try:
        doc = fr._json(data.decode("utf-8"))
    except (ValueError, UnicodeError, fr.Refuse):
        raise fr.Refuse("contributor snapshot is not a real JSON object") from None
    # TOP-LEVEL MUST be an object with EXACTLY the reviewed key set. A list
    # of strings, a three-key toy dict or an opaque record is not enough.
    if type(doc) is not dict or frozenset(doc) != SNAPSHOT_KEYS:
        raise fr.Refuse("contributor snapshot is not the reviewed top-level object")
    if type(doc["schema"]) is not int or doc["schema"] != 1:
        raise fr.Refuse("contributor snapshot schema is not integer 1")
    if doc["repo"] != repo:
        raise fr.Refuse("contributor snapshot repo differs from the reviewed R")
    if doc["head"] != head or not fr.SHA1_RE.fullmatch(str(doc["head"])):
        raise fr.Refuse("contributor snapshot head differs from the reviewed R")
    if doc["branch"] != branch:
        raise fr.Refuse("contributor snapshot branch differs from the reviewed R")
    # head_date is normalized UTC calendar time (git %cI / ISO-8601), not
    # merely a non-empty string; reuse the reviewed fr._utc parser (datetime
    # with an explicit timezone), never hand-rolled calendar math.
    if not isinstance(doc["head_date"], str) or not doc["head_date"]:
        raise fr.Refuse("contributor snapshot head_date is not a real string")
    try:
        fr._utc(doc["head_date"])
    except fr.Refuse:
        raise fr.Refuse("contributor snapshot head_date is not a real UTC calendar time") from None
    # The two counts are NON-NEGATIVE INTEGERS (bool is not an int count,
    # and list/dict/string are not counts), as produced by the reviewed
    # generator (refresh_contributors.py:193-195,269-270,375-381,395-400).
    for key in ("commits", "unattributed_commits"):
        v = doc[key]
        if type(v) is not int or v < 0:
            raise fr.Refuse("contributor snapshot " + key + " is not a non-negative integer")
    # models is a POSSIBLY-EMPTY array of objects; a real entry carries a
    # non-empty `id`. Empty models and anonymous legal samples stay valid.
    models = doc["models"]
    if type(models) is not list:
        raise fr.Refuse("contributor snapshot models is not a real collection")
    for rec in models:
        if type(rec) is not dict or "id" not in rec \
                or not isinstance(rec["id"], str) or not rec["id"]:
            raise fr.Refuse("contributor snapshot model has no real id")
    people = doc["contributors"]
    if type(people) is not list or not people:
        raise fr.Refuse("contributor snapshot contributors is not a non-empty array")
    logins = set()
    for i, rec in enumerate(people):
        if type(rec) is not dict or "login" not in rec \
                or not isinstance(rec["login"], str) or not rec["login"]:
            raise fr.Refuse("contributor record has no real login")
        if rec["login"] in logins:
            raise fr.Refuse("contributor snapshot has a duplicate contributor")
        logins.add(rec["login"])
    # No personal data is returned: only the count of verified records.
    return {"records": len(people)}
