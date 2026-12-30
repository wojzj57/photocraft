#!/usr/bin/env python3
"""Offline tests (stdlib unittest only), synthetic data only.

No network, no GitHub call, no real sender, no credential, no package script
execution, no shared-checkout mutation.  The fixture is one REAL TIME-ORDERED
chain: early (preflight running) -> preflight completion -> pending ->
publisher facts/intent/note -> review IDs assigned + approval + appendix ->
review stage observation+verdict -> writer stage observation+verdict.  All
early originals are frozen and saved before any later fact exists.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import os
import socket
import sys
import unittest

import approval as ap


def d(seed: str) -> str:
    return hashlib.sha256(("fixture/" + seed).encode()).hexdigest()


def dec(n) -> str:
    return str(n)


def u(login: str, ident: int, typ: str = "User") -> dict:
    return {"login": login, "id": ident, "node_id": "MDQ6VXNlcjE=",
            "type": typ, "site_admin": False}


def policy_ident(login: str, ident: int) -> dict:
    return {"login": login, "id": dec(ident), "type": "User"}


START = "20261220T100000Z"
EXPIRY = "20261220T103000Z"
CARRIERS = "20261220T120000Z"
NOW = "20261220T101100Z"
T_EARLY = "20261220T100100Z"
T_PRE_DONE = "2026-12-20T10:01:30Z"   # GitHub second precision, ISO-8601 Z
T_PENDING = "20261220T100200Z"
T_FACTS = "20261220T100400Z"
T_PROOF = "20261220T100600Z"
T_REVIEW_OBS = "20261220T100800Z"
T_REVIEW_VERDICT = "20261220T100900Z"   # first review judgement `now`
T_ANCHOR = "20261220T100910Z"           # anchor fixed AFTER first verdict
T_WRITER_OBS = "20261220T100920Z"
T_HISTORY = "20261220T100900Z"
T_REVIEW_JOB_DONE = "2026-12-20T10:09:00Z"  # review role ends at/after verdict
T_REVIEW_JOB_START = "2026-12-20T10:06:00Z"  # after proof, before verdict
T_DRAFT_START = "2026-12-20T10:09:10Z"       # writer role starts after review
T_WRITER_HISTORY = "20261220T100925Z"
T_WRITER_VERDICT = "20261220T100930Z"

CREATE_BODY = {"tag_name": "v9.9.9", "name": "fixture-release-v9.9.9",
               "body": "fixture deterministic create body for v9.9.9",
               "draft": True, "prerelease": True,
               "target_commitish": d("F")[:40]}
EXISTING_ASSETS = ({"id": "1", "name": "fixture-a.zip", "state": "uploaded",
                    "size": 10, "sha256": d("asset-a"),
                    "uploader": "github-actions[bot]"},)

RUN_KEYS = ("actor,artifacts_url,cancel_url,check_suite_id,check_suite_node_id,"
            "check_suite_url,conclusion,created_at,display_title,event,head_branch,"
            "head_commit,head_repository,head_sha,html_url,id,jobs_url,logs_url,"
            "name,node_id,path,previous_attempt_url,pull_requests,"
            "referenced_workflows,repository,rerun_url,run_attempt,run_number,"
            "run_started_at,status,triggering_actor,updated_at,url,workflow_id,"
            "workflow_url").replace(" ", "").split(",")
REPO_KEYS = ("archive_url,assignees_url,blobs_url,branches_url,collaborators_url,"
             "comments_url,commits_url,compare_url,contents_url,contributors_url,"
             "deployments_url,description,downloads_url,events_url,fork,forks_url,"
             "full_name,git_commits_url,git_refs_url,git_tags_url,hooks_url,html_url,"
             "id,issue_comment_url,issue_events_url,issues_url,keys_url,labels_url,"
             "languages_url,merges_url,milestones_url,name,node_id,notifications_url,"
             "owner,private,pulls_url,releases_url,stargazers_url,statuses_url,"
             "subscribers_url,subscription_url,tags_url,teams_url,trees_url,url"
             ).replace(" ", "").split(",")
JOB_KEYS = ("check_run_url,completed_at,conclusion,created_at,head_branch,head_sha,"
            "html_url,id,labels,name,node_id,run_attempt,run_id,run_url,"
            "runner_group_id,runner_group_name,runner_id,runner_name,started_at,"
            "status,steps,url,workflow_name").replace(" ", "").split(",")

HRULESET = "5ca2deb4170af9bf82077e53518f16814211ec2b76429f0310da502481b396d9"
POLICY = ap.Policy(
    kind="pc26-reviewed-policy-v1", schema=ap.SCHEMA,
    policy_version="fixture-policy-1", repository="example/fake-repo",
    repository_id="700001", workflow_path=".github/workflows/fork-release.yml",
    workflow_id="700002", event="workflow_dispatch", tag="v9.9.9",
    writer_commit=d("W")[:40],
    load_manifest=({"path": "approval.py", "sha256": d("manifest-1")},
                   {"path": "test_approval.py", "sha256": d("manifest-2")}),
    actor=policy_ident("fake-operator", 700003),
    triggering_actor=policy_ident("fake-operator", 700003),
    reviewer=policy_ident("fake-reviewer", 700004),
    draft_author={"login": "github-actions[bot]", "id": "41898282", "type": "Bot"},
    release_title="fixture-release-v9.9.9",
    create_body_digest=ap.canonical_hash(CREATE_BODY),
    upstream_prerelease=True,
    environment_name="fake-review-env", environment_id="700005",
    reviewer_rule_id="700006", tag_policy_id="700007", tag_pattern="v9.9.9",
    ruleset_id="700008", ruleset_target="tag", ruleset_digest=HRULESET,
    shared_pin=d("shared-pin")[:40], enabled_since="20261201T000000Z",
    excluded_history=("0.24.6", "48695652290"),
    production_attempt="1", forbid_self_review=True, require_no_admin_bypass=True,
    max_ttl_seconds=1800, max_note_chars=1024,
    preflight_job_name="draft-preflight", review_job_name="draft-review",
)
ATTEMPT, RUN_ID = "1", "710001"
D, INVENTORY_ID = "710099", "710002"
NONCE1, NONCE2, HC = d("nonce-J1"), d("nonce-J2"), d("first-receipt-C")
PRODUCER_SET = ("platforms / Windows x64", "platforms / Linux x86_64",
                "inventory", "parity")


def _full(raw, keys):
    out = dict(raw)
    for k in keys:
        if k not in out:
            out[k] = None
    return out


def env_obj(eid=700005, name="fake-review-env"):
    return {"id": eid, "node_id": "EN_kwDOFAKE", "name": name,
            "url": "https://api.github.com/repos/example/fake-repo/environments/fake-review-env",
            "html_url": "https://github.com/example/fake-repo/deployments",
            "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
            "protection_rules": [
                {"id": 700006, "node_id": "PR_kwDOFAKE", "type": "required_reviewers",
                 "reviewers": [{"type": "User", "reviewer": u("fake-reviewer", 700004)}],
                 "prevent_self_review": True},
                {"id": 700009, "node_id": "WT_kwDOFAKE", "type": "wait_timer",
                 "wait_timer": 0},
            ],
            "deployment_branch_policy": {"protected_branches": False,
                                         "custom_branch_policies": True}}


def branch_policies():
    return ({"id": 700007, "node_id": "BP_kwDOFAKE", "name": "v9.9.9",
             "type": "tag"},)


def ruleset_obj():
    return {"id": 700008, "name": "fixture-ruleset", "target": "tag",
            "enforcement": "active",
            "conditions": {"ref_name": {"exclude": [],
                                        "include": ["refs/tags/v9.9.9"]}},
            "rules": [{"type": "creation"}, {"type": "update"},
                      {"type": "deletion"}],
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-01T00:00:00Z",
            "current_user_can_bypass": False, "bypass_actors": None}


def run_obj(attempt=ATTEMPT):
    repo = _full({"id": 700001, "full_name": "example/fake-repo"}, REPO_KEYS)
    raw = {"id": int(RUN_ID), "name": "fork-release", "run_number": 1,
           "run_attempt": int(attempt), "status": "in_progress",
           "conclusion": None, "workflow_id": 700002, "path": POLICY.workflow_path,
           "head_sha": d("F")[:40], "head_branch": "v9.9.9",
           "event": "workflow_dispatch", "actor": u("fake-operator", 700003),
           "triggering_actor": u("fake-operator", 700003),
           "repository": repo, "head_repository": repo,
           "created_at": "2026-12-20T09:59:00Z",
           "updated_at": "2026-12-20T10:05:00Z",
           "run_started_at": "2026-12-20T10:00:00Z"}
    raw["referenced_workflows"] = [
        {"path": "storytold/craft-common-actions/.github/workflows/refresh-contributors.yml@"
                 + POLICY.shared_pin, "sha": POLICY.shared_pin},
        *[{"path": f"{POLICY.repository}/.github/workflows/{name}@{raw['head_sha']}",
           "sha": raw["head_sha"], "ref": "refs/tags/" + POLICY.tag}
          for name in ("fork-platforms.yml", "lite.yml")]]
    return _full(raw, RUN_KEYS)


def job_row(jid, name, check, attempt=ATTEMPT, conclusion=None,
            status="completed", completed_at=None, started_at=None):
    raw = {"id": int(jid), "run_id": int(RUN_ID), "run_attempt": int(attempt),
           "name": name, "status": status, "conclusion": conclusion,
           "head_sha": d("F")[:40],
           "check_run_url": ("https://api.github.com/repos/example/fake-repo"
                             f"/check-runs/{check}"),
           "started_at": started_at if started_at is not None else (
               T_DRAFT_START if name == "draft" else
               T_REVIEW_JOB_START if name == POLICY.review_job_name else
               "2026-12-20T10:00:30Z"),
           "completed_at": completed_at if completed_at else (
               "2026-12-20T10:01:00Z" if conclusion and
               name not in (POLICY.review_job_name, "draft") else None)}
    return _full(raw, JOB_KEYS)


def approval_row(comment, *, state="approved", login="fake-reviewer",
                 uid=700004, typ="User", eid=700005, name="fake-review-env",
                 display_null=False):
    env = {"id": eid, "node_id": "E_kwDOFAKE", "name": name,
           "url": "https://api.github.com/fake", "html_url": None if display_null
           else "https://github.com/fake"}
    return {"state": state, "comment": comment, "environments": [env],
            "user": u(login, uid, typ)}


class Fixture:
    """One time-ordered chain.  Early originals frozen before any later fact."""

    def __init__(self, *, attempt="1", nonce=NONCE1, prior=(), target="NEW",
                 prev=ap.ZERO, policy=None, now=NOW, started=START,
                 expires=EXPIRY, phase="review", create_body=None,
                 asset_rows=None, pending_has_ids=False, writer_row=False,
                 review_id=None, review_check=None, proof_observed=T_PROOF,
                 producer_set=PRODUCER_SET, extra_jobs=()):
        self.p = policy or POLICY
        self.attempt, self.nonce = attempt, nonce
        self.prior = [ap.canon_record(x, "prior") for x in prior]
        self.target, self.prev = target, prev
        self.started, self.expires, self.now = started, expires, now
        self.phase, self.writer_row = phase, writer_row
        self.proof_observed = proof_observed
        self.run_id = RUN_ID
        n = 710000 + int(attempt) * 10
        self.pre_job, self.pre_check = str(n + 3), str(n + 5)
        self.review_id = review_id or str(n + 4)
        self.review_check = review_check or str(n + 6)
        self.hpolicy = ap.canonical_hash(ap.policy_object(self.p))
        self.hmanifest = ap.canonical_hash([dict(x) for x in self.p.load_manifest])
        self.hprior = ap.canonical_hash(self.prior)
        self.hc, self.hhidden = HC, None
        self.pending_has_ids, self.producer_set = pending_has_ids, tuple(producer_set)
        self.extra_jobs = tuple(extra_jobs)
        self.create_body = create_body if create_body is not None else CREATE_BODY
        self.asset_rows = asset_rows if asset_rows is not None else EXISTING_ASSETS
        self.saved_early = None
        self.review_output = None
        self.review_output_anchor = None
        self._build()

    # -- t1 early ---------------------------------------------------------
    def _early_ev(self):
        return {"source": "preflight-independent-v5", "run_id": self.run_id,
                "attempt": self.attempt, "preflight_job_id": self.pre_job,
                "preflight_check_id": self.pre_check,
                "first_receipt_digest": self.hc,
                "prior_history_digest": self.hprior,
                "load_manifest_digest": self.hmanifest,
                "policy_digest": self.hpolicy, "observed_at": T_EARLY}

    def _early(self, hev, hstage):
        return ap.EarlyChallenge(
            kind="pc26-early-challenge-v5", schema=ap.SCHEMA,
            run_id=self.run_id, attempt=self.attempt, b="1",
            environment_id=self.p.environment_id,
            environment_name=self.p.environment_name,
            preflight_job_id=self.pre_job, preflight_check_id=self.pre_check,
            nonce=self.nonce, started_at=self.started, expires_at=self.expires,
            prior_history=tuple(self.prior), prior_history_digest=self.hprior,
            first_receipt_digest=self.hc, preceding_ledger_head=self.prev,
            independent_evidence=hev, evidence_package=self._early_ev(),
            stage_digest=hstage)

    def _pending_snap(self):
        return ({"environment": {"id": 700005, "name": "fake-review-env"},
                 "wait_timer": 0, "current_user_can_approve": False,
                 "reviewers": [{"type": "User",
                                "reviewer": u("fake-reviewer", 700004)}]},)

    def _pending_digest(self, hc):
        return ap.canonical_hash({
            "kind": "pc26-pending-snapshot-v5", "challenge_digest": hc,
            "snapshot": list(self._pending_snap()), "observed_at": T_PENDING,
            "page_complete": True, "publisher_checked": True})

    def _pending(self, hc, pd, hev):
        rid = self.review_id if self.pending_has_ids else ""
        cid = self.review_check if self.pending_has_ids else ""
        return ap.PendingEvidence(
            kind="pc26-pending-evidence-v5", snapshot=self._pending_snap(),
            snapshot_digest=pd, observed_at=T_PENDING, evidence_digest=hev,
            evidence_package={
                "source": "publisher-pending-snapshot-v5",
                "challenge_digest": hc, "snapshot_digest": pd,
                "observed_at": T_PENDING, "publisher_checked": True,
                "review_job_id": rid, "review_check_id": cid},
            page_complete=True, publisher_checked=True,
            review_job_id=rid, review_check_id=cid)

    def _snapshot_ops(self):
        if self.target == "NEW":
            return {"releases": [], "assets": [], "draft": True}, (), "create"
        dd = self.target.split(":", 1)[1]
        snap = {"releases": [{"id": dd, "draft": True, "tag_name": self.p.tag,
                              "name": self.p.release_title}],
                "assets": [dict(x) for x in self.asset_rows], "draft": True}
        ops = ({"order": 0, "release-id": dd, "name": "fixture-b.zip",
                "sha256": d("op-b"), "size": 11},
               {"order": 1, "release-id": dd, "name": "SHA256SUMS.txt",
                "sha256": d("op-sums"), "size": 12})
        return snap, ops, "upload"

    def _hidden(self, hc):
        body = {"source": "publisher-admin-independent-v5",
                "policy_version": self.p.policy_version,
                "verified_at": T_FACTS,
                "can_admins_bypass": False, "bypass_actors": [],
                "prevent_self_review": True, "tag_policy_type": "tag",
                "tag_policy_name": self.p.tag_pattern,
                "environment_id": self.p.environment_id,
                "challenge_digest": hc, "ruleset_digest": self.p.ruleset_digest}
        self.hhidden = ap.canonical_hash(body)
        return dict(body, digest=self.hhidden)

    def _facts(self, hc, pd, hev, hidden, hp, hstage, receipt, hbase):
        return ap.LiveFacts(
            kind="pc26-live-facts-v5", policy_digest=self.hpolicy,
            policy_version=self.p.policy_version, challenge_digest=hc,
            pending_digest=pd, prior_history_digest=self.hprior,
            hidden_settings_digest=self.hhidden, evidence_digest=hev,
            evidence_package={
                "source": "publisher-live-facts-independent-v5",
                "policy_digest": self.hpolicy, "challenge_digest": hc,
                "hidden_settings_digest": self.hhidden, "pending_digest": pd,
                "writer_commit": self.p.writer_commit,
                "inventory_id": INVENTORY_ID, "first_receipt_digest": self.hc,
                "publisher_receipt": ap.canonical_hash(receipt),
                "ruleset_digest": self.p.ruleset_digest,
                "stage_digest": hstage, "payload_digest": hp,
                "snapshot_digest": self.hsnapshot,
                "operations_digest": self.hoperations, "verified_at": T_FACTS},
            hidden_settings=hidden, writer_commit=self.p.writer_commit,
            load_manifest_digest=self.hmanifest, inventory_id=INVENTORY_ID,
            first_receipt_digest=self.hc, preceding_ledger_head=self.prev,
            confirmed_release_id="" if self.target == "NEW" else D,
            head_sha=d("F")[:40], carriers_expire_at=CARRIERS,
            preflight_check_id=self.pre_check,
            frozen_baseline_digest=hbase,
            ruleset_digest=self.p.ruleset_digest,
            snapshot_digest=self.hsnapshot, operations_digest=self.hoperations,
            payload_digest=hp, stage_digest=hstage, publisher_receipt=receipt,
            early_evidence=self.early.independent_evidence, verified_at=T_FACTS)

    def _commitments(self, hc, pd, hev, intent, hi, note, hp, hstage):
        snap, ops, op = self._snapshot_ops()
        return ap.Commitments(
            kind="pc26-publisher-commitments-v5", schema=ap.SCHEMA,
            target=self.target, op=op, policy_digest=self.hpolicy,
            first_receipt_digest=self.hc, snapshot=snap,
            snapshot_digest=self.hsnapshot, operations=ops,
            operations_digest=self.hoperations, prev=self.prev, evidence=hev,
            evidence_package={
                "source": "publisher-verification-package-v5",
                "policy_digest": self.hpolicy, "challenge_digest": hc,
                "pending_digest": pd, "prior_history_digest": self.hprior,
                "hidden_settings_digest": self.hhidden, "prev": self.prev,
                "stage_digest": hstage, "payload_digest": hp,
                "verified_at": T_FACTS},
            intent=intent, intent_digest=hi, note=note,
            challenge_digest=hc, pending_digest=pd,
            prior_history_digest=self.hprior, hidden_settings_digest=self.hhidden,
            writer_commit=self.p.writer_commit, load_manifest_digest=self.hmanifest,
            inventory_id=INVENTORY_ID,
            create_body=dict(self.create_body) if self.target == "NEW" else {},
            payload_digest=hp, stage_digest=hstage,
            early_evidence=self.early.independent_evidence)

    def _review_proof(self, hc, pd, hi, note, new, hstage, hproof):
        return ap.ReviewProof(
            kind="pc26-review-proof-v5", schema=ap.SCHEMA,
            source="review-immutable-appendix-v5",
            challenge_digest=hc, pending_digest=pd, intent_digest=hi,
            note_digest=ap.canonical_hash(note),
            approval_digest=ap.canonical_hash(new),
            run_id=self.run_id, attempt=self.attempt,
            environment_id=self.p.environment_id,
            preflight_job_id=self.pre_job, preflight_check_id=self.pre_check,
            review_job_id=self.review_id, review_check_id=self.review_check,
            reviewer=dict(self.p.reviewer), observed_at=self.proof_observed,
            review_result_digest=hproof)

    def _control_jobs(self, phase):
        pre = (self.p.preflight_job_name, self.pre_job, self.pre_check,
               "completed", "success")
        if phase == "review":
            rev = (self.p.review_job_name, self.review_id, self.review_check,
                   "in_progress", None)
        else:
            rev = (self.p.review_job_name, self.review_id, self.review_check,
                   "completed", "success")
        rows = [pre, rev]
        if phase == "writer":
            rows.append(("draft", str(710000 + int(self.attempt) * 10 + 7),
                         str(710000 + int(self.attempt) * 10 + 8),
                         "in_progress", None))
        return tuple(rows)

    def _job_rows(self, phase):
        n = 710000 + int(self.attempt) * 10
        rows = [job_row(self.pre_job, self.p.preflight_job_name, self.pre_check,
                        self.attempt, "success", "completed", T_PRE_DONE)]
        if phase == "review":
            rows.append(job_row(self.review_id, self.p.review_job_name,
                                self.review_check, self.attempt, None,
                                "in_progress"))
        else:
            rows.append(job_row(self.review_id, self.p.review_job_name,
                                self.review_check, self.attempt, "success",
                                "completed", T_REVIEW_JOB_DONE))
            if self.writer_row:
                rows.append(job_row(str(n + 7), "draft", str(n + 8),
                                    self.attempt, None, "in_progress"))
        rows.extend(self.extra_jobs)
        return tuple(rows)

    def _observation(self, phase, hc, hstage, jobs, hproof):
        cjobs = self._control_jobs(phase)
        hctx = ap.trusted_context_digest(self.early, jobs)
        prev = hstage if phase == "review" else ap.canonical_hash({
                "kind": "pc26-first-review-observation-v5",
                "challenge_digest": hc, "stage_digest": hstage,
                "review_result_digest": hproof,
                "first_verdict_digest": (
                    self.review_output_anchor.get("review_output_digest", ap.ZERO)
                    if type(self.review_output_anchor) is dict else ap.ZERO)})
        t_obs = T_REVIEW_OBS if phase == "review" else T_WRITER_OBS
        ev = {"source": "phase-independent-live-observation-v5",
              "run_id": self.run_id, "attempt": self.attempt, "phase": phase,
              "stage": phase, "observed_at": t_obs,
              "job_context_digest": hctx, "previous_digest": prev,
              "challenge_digest": hc, "review_result_digest": hproof,
              "review_output_digest": (
                  self.review_output_anchor.get("review_output_digest", "")
                  if phase == "writer" and
                  type(self.review_output_anchor) is dict else "")}
        obs = ap.StageObservation(
            kind="pc26-stage-observation-v5", schema=ap.SCHEMA,
            source="phase-independent-live-observation-v5",
            run_id=self.run_id, attempt=self.attempt, phase=phase, stage=phase,
            observed_at=t_obs, job_context_digest=hctx, previous_digest=prev,
            challenge_digest=hc, review_result_digest=hproof,
            control_jobs=cjobs, producer_job_set=self.producer_set,
            pending_observed_at=T_PENDING, evidence_package=ev,
            review_output={}, review_output_anchor="",
            observation_digest=ap.ZERO)
        obs = dataclasses.replace(obs, observation_digest=ap.observation_digest(obs))
        return obs

    def github_with(self, *, phase=None, jobs=None, after=None,
                    observation=None):
        phase = phase or self.phase
        jobs = jobs if jobs is not None else self._job_rows(phase)
        obs = observation if observation is not None else self._observation(
            phase, ap.challenge_digest(self.early),
            ap.build_stage_digest(self.early, self.pending), jobs, self.hproof)
        ev = {"source": "actions-read-history-snapshot-v5",
              "api_version": "2022-11-28", "run_id": self.run_id,
              "attempt": self.attempt, "before_history_digest": self.hprior,
              "observed_at": (T_WRITER_HISTORY if phase == "writer"
                              else T_HISTORY), "pages_complete": True,
              "phase": phase}
        return ap.GithubReturns(
            kind="pc26-github-returns-v5", before=tuple(self.prior),
            after=tuple(after if after is not None else
                        self.prior + [approval_row(self.commitments.note)]),
            environment=env_obj(), branch_policies=branch_policies(),
            branch_policies_complete=True, ruleset=ruleset_obj(),
            run=run_obj(self.attempt), jobs=jobs,
            observed_at=(T_WRITER_HISTORY if phase == "writer" else T_HISTORY),
            evidence_digest=ap.canonical_hash(ev), evidence_package=ev,
            phase=phase, observation=dataclasses.asdict(obs),
            review_proof=dataclasses.asdict(self.review_proof))

    def _build(self):
        hev = ap.canonical_hash(self._early_ev())
        self.early = self._early(hev, ap.ZERO)
        hc = ap.challenge_digest(self.early)
        pd = self._pending_digest(hc)
        evp = {"source": "publisher-pending-snapshot-v5",
               "challenge_digest": hc, "snapshot_digest": pd,
               "observed_at": T_PENDING, "publisher_checked": True,
               "review_job_id": self.review_id if self.pending_has_ids else "",
               "review_check_id": self.review_check if self.pending_has_ids else ""}
        self.pending = self._pending(hc, pd, ap.canonical_hash(evp))
        hstage = ap.build_stage_digest(self.early, self.pending)
        self.early = self._early(hev, hstage)
        hidden = self._hidden(hc)
        snap, ops, _ = self._snapshot_ops()
        self.hsnapshot = ap.canonical_hash(snap)
        self.hoperations = ap.canonical_hash([dict(x) for x in ops])
        hp = (ap.canonical_hash(self.create_body) if self.target == "NEW"
              else ap.canonical_hash([dict(x) for x in self.asset_rows]))
        receipt = {"source": "publisher-challenge-receipt-v5",
                   "policy_digest": self.hpolicy, "challenge_digest": hc,
                   "early_evidence": hev, "stage_digest": hstage,
                   "payload_digest": hp, "snapshot_digest": self.hsnapshot,
                   "operations_digest": self.hoperations,
                   "observed_at": T_FACTS}
        hbase = ap.canonical_hash({
            "kind": "pc26-frozen-b1-producer-set-v5",
            "policy_digest": self.hpolicy, "challenge_digest": hc,
            "ruleset_digest": self.p.ruleset_digest,
            "producer_job_set": list(self.producer_set)})
        evf = {"source": "publisher-live-facts-independent-v5",
               "policy_digest": self.hpolicy, "challenge_digest": hc,
               "hidden_settings_digest": self.hhidden, "pending_digest": pd,
               "writer_commit": self.p.writer_commit,
               "inventory_id": INVENTORY_ID, "first_receipt_digest": self.hc,
               "publisher_receipt": ap.canonical_hash(receipt),
               "ruleset_digest": self.p.ruleset_digest,
               "stage_digest": hstage, "payload_digest": hp,
               "snapshot_digest": self.hsnapshot,
               "operations_digest": self.hoperations, "verified_at": T_FACTS}
        evcom = {"source": "publisher-verification-package-v5",
                 "policy_digest": self.hpolicy, "challenge_digest": hc,
                 "pending_digest": pd, "prior_history_digest": self.hprior,
                 "hidden_settings_digest": self.hhidden, "prev": self.prev,
                 "stage_digest": hstage, "payload_digest": hp,
                 "verified_at": T_FACTS}
        self.review_proof = self._review_proof(
            hc, pd, ap.ZERO, "", ap.canon_record(
                approval_row("PLACEHOLDER"), "new"), hstage, ap.ZERO)
        self.facts = self._facts(hc, pd, ap.canonical_hash(evf), hidden,
                                 hp, hstage, receipt, hbase)
        base = self._commitments(hc, pd, ap.canonical_hash(evcom), {}, ap.ZERO,
                                 "", hp, hstage)
        for _ in range(2):
            intent = ap.build_intent(self.p, self.facts, self.early, base)
            hi = ap.canonical_hash(intent)
            note = ap.build_note(self.p, self.facts, self.early,
                                 dataclasses.replace(base, intent_digest=hi))
            new = ap.canon_record(approval_row(note), "new")
            rp = self._review_proof(hc, pd, hi, note, new, hstage, ap.ZERO)
            body = {k: getattr(rp, k) for k in ap._REVIEW_PROOF_KEYS
                    if k != "review_result_digest"}
            body["stage_digest"] = hstage
            body["prior_history_digest"] = self.hprior
            hproof = ap.canonical_hash(body)
            self.review_proof = self._review_proof(hc, pd, hi, note, new,
                                                   hstage, hproof)
            self.hproof = hproof
            self.facts = self._facts(hc, pd, ap.canonical_hash(evf), hidden,
                                     hp, hstage, receipt, hbase)
            self.commitments = self._commitments(
                hc, pd, ap.canonical_hash(evcom), intent, hi, note, hp, hstage)
            base = self.commitments
        # Save ALL early originals (every LiveFacts field, no exclusion).
        self.saved_early = self.freeze_originals()
        self.github = self.github_with()

    def freeze_originals(self):
        return {
            "early": ap.canonical_bytes(ap.early_object(self.early)),
            "early_evidence": ap.canonical_bytes(self.early.evidence_package),
            "pending": ap.canonical_bytes(list(self.pending.snapshot)),
            "pending_evidence": ap.canonical_bytes(self.pending.evidence_package),
            "facts": ap.canonical_bytes(dataclasses.asdict(self.facts)),
            "hidden": ap.canonical_bytes(self.facts.hidden_settings),
            "receipt": ap.canonical_bytes(self.facts.publisher_receipt),
            "commitments": ap.canonical_bytes(
                {k: v for k, v in dataclasses.asdict(self.commitments).items()
                 if k != "intent"}),
            "snapshot": ap.canonical_bytes(self.commitments.snapshot),
            "operations": ap.canonical_bytes(
                [dict(x) for x in self.commitments.operations]),
            "intent": ap.canonical_bytes(self.commitments.intent),
            "note": ap.canonical_bytes(self.commitments.note),
            "early_sha": ap.canonical_hash(ap.early_object(self.early)),
            "facts_sha": ap.canonical_hash(dataclasses.asdict(self.facts)),
        }

    def originals_unchanged(self):
        return self.freeze_originals() == self.saved_early

    def kwargs(self):
        k = dict(policy=self.p, facts=self.facts, challenge=self.early,
                 pending=self.pending, commitments=self.commitments,
                 github=self.github, now=self.now)
        if self.github.phase == "writer":
            k["review_output"] = self.review_output
            k["review_output_anchor"] = self.review_output_anchor
        return k

    def verify(self):
        return ap.verify_approval(**self.kwargs())

    def to_writer(self, first_verdict=None, *, anchor=None):
        """Real handoff: first verdict + trusted anchor, then live rows."""
        fx = self
        if first_verdict is not None:
            fx.review_output = first_verdict
        if anchor is not None:
            fx.review_output_anchor = anchor
        phase = "writer"
        jobs = fx._job_rows(phase)
        hstage = ap.build_stage_digest(fx.early, fx.pending)
        obs = fx._observation(
            phase, ap.challenge_digest(fx.early), hstage, jobs, fx.hproof)
        # The writer observation's previous_digest binds the FIRST verdict
        # through the trusted caller's fixed anchor, not a writer-side value.
        prev = ap.prior_review_observation_digest(
            dataclasses.replace(
                obs, review_output=fx.review_output,
                review_output_anchor=fx.review_output_anchor),
            fx.early, hstage)
        obs = dataclasses.replace(obs, previous_digest=prev)
        ev = dict(obs.evidence_package, previous_digest=prev)
        obs = dataclasses.replace(obs, evidence_package=ev)
        obs = dataclasses.replace(obs, observation_digest=ap.observation_digest(
            dataclasses.replace(
                obs, review_output=fx.review_output,
                review_output_anchor=fx.review_output_anchor)))
        fx.github = fx.github_with(phase=phase, jobs=jobs, observation=obs)
        fx.now = T_WRITER_VERDICT
        return fx


def refresh_obs(fx):
    """Recompute the writer observation's own digest after a fixture edit."""
    o = ap._StageObservation(fx.github.observation)
    o = dataclasses.replace(
        o, observation_digest=ap.observation_digest(o))
    fx.github = dataclasses.replace(fx.github,
                                    observation=dataclasses.asdict(o))
    return fx


def make_anchor(fx, rv):
    """Caller-fixed success-output anchor from the real first verdict."""
    return {"source": "trusted-caller-review-output-anchor-v5",
            "run_id": fx.run_id, "attempt": fx.attempt, "phase": "review",
            "env_key": f"r{fx.run_id}-j{fx.attempt}",
            "review_output_digest": rv.verdict_digest,
            "review_job_id": fx.review_id, "review_check_id": fx.review_check,
            "observed_at": T_ANCHOR, "publisher_sealed": True}


class NetworkBlocked:
    def __call__(self, *a, **k):
        raise AssertionError("network access is not allowed in approval tests")

    def __getattr__(self, name):
        raise AssertionError("network access is not allowed in approval tests")


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self._socket = socket.socket
        socket.socket = NetworkBlocked()

    def tearDown(self):
        socket.socket = self._socket

    def ok(self, **kw):
        fx = Fixture(**kw)
        return fx, fx.verify()

    def writer_pair(self, **kw):
        """Real end-to-end handoff: first verdict is the ONLY source."""
        fx = Fixture(**kw)
        fx.now = T_REVIEW_VERDICT
        rv = fx.verify()                       # the FIRST real review verdict
        anchor = make_anchor(fx, rv)
        fx.writer_row = True
        fx.to_writer(dataclasses.asdict(rv), anchor=anchor)
        return fx, rv, anchor

    def bad(self, fx):
        with self.assertRaises(ap.Refuse):
            fx.verify()

    def mutate(self, fx, slot, **kw):
        setattr(fx, slot, dataclasses.replace(getattr(fx, slot), **kw))
        self.bad(fx)

    def reseal_review_proof(self, fx):
        """Refresh only the late appendix to match the current GET row."""
        new = ap.canon_record(fx.github.after[-1], "new")
        rp = dict(fx.github.review_proof)
        rp["note_digest"] = ap.canonical_hash(fx.commitments.note)
        rp["approval_digest"] = ap.canonical_hash(new)
        body = {k: v for k, v in rp.items() if k != "review_result_digest"}
        body["stage_digest"] = ap.build_stage_digest(fx.early, fx.pending)
        body["prior_history_digest"] = fx.hprior
        rp["review_result_digest"] = ap.canonical_hash(body)
        fx.github = dataclasses.replace(
            fx.github, review_proof=rp,
            observation=dict(fx.github.observation,
                             review_result_digest=rp["review_result_digest"]))
        obs = dict(fx.github.observation)
        obs["review_result_digest"] = rp["review_result_digest"]
        ev = dict(ap._StageObservation(obs).evidence_package,
                  review_result_digest=rp["review_result_digest"])
        obs["evidence_package"] = ev
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        fx.hproof = rp["review_result_digest"]

    def refuse_reason(self, fx, want):
        with self.assertRaises(ap.Refuse) as cm:
            fx.verify()
        self.assertIn(want, str(cm.exception))
        return str(cm.exception)

    # --- single-chain positive control -----------------------------------
    def test_single_chain_review_then_writer(self):
        """One chain: save ALL early bytes before approval, then hand off."""
        fx, rv, anchor = self.writer_pair()
        self.assertEqual(rv.phase, "review")
        self.assertEqual(rv.verified_at, T_REVIEW_VERDICT)
        self.assertTrue(fx.originals_unchanged())
        frozen = fx.freeze_originals()
        self.assertEqual(len(fx.commitments.note.split(" ")), 17)
        self.assertNotIn(fx.review_check, fx.commitments.note)
        self.assertEqual(rv.review_proof_digest, fx.hproof)
        # review actually completes, then writer row and observation appended.
        fx.writer_row = True
        wv = fx.verify()
        self.assertEqual(wv.phase, "writer")
        self.assertEqual(wv.review_proof_digest, fx.hproof)
        self.assertEqual(wv.observation_digest,
                         ap.observation_digest(
                             ap.dataclasses_replace_obs(
                                 ap._StageObservation(fx.github.observation),
                                 fx.review_output, fx.review_output_anchor)))
        self.assertTrue(fx.originals_unchanged())
        self.assertEqual(fx.freeze_originals(), frozen)
        self.assertNotEqual(rv.verdict_digest, wv.verdict_digest)

    def test_a3_red_old_refresh_with_no_rewrite_cannot_pass(self):
        """A3 must be red: the old flow needed a facts rewrite for writer."""
        fx, rv = self.ok(phase="review")
        # Old approach: append ONLY the live job rows, no observation refresh.
        jobs = fx._job_rows("writer")
        fx.github = dataclasses.replace(fx.github, phase="writer", jobs=jobs,
            evidence_package=dict(fx.github.evidence_package, phase="writer"),
            evidence_digest=ap.canonical_hash(
                dict(fx.github.evidence_package, phase="writer")))
        self.refuse_reason(
            fx, "writer is missing the first successful review output")

    def test_p3_red_old_timestamp_reseal_is_refused(self):
        """P3/P9: retaining verified_at while resealing facts must fail."""
        fx, rv, anchor = self.writer_pair()
        # Even with a self-consistent observation, rewriting the original
        # publisher facts' evidence_package with a later job context (keeping
        # verified_at) breaks the frozen evidence package binding.
        ev = dict(fx.facts.evidence_package,
                  job_context_digest=d("fake-later-jobs"))
        fx.facts = dataclasses.replace(fx.facts, evidence_package=ev)
        self.refuse_reason(fx, "exact canonical key set required")

    def test_p4_wrong_order_not_green(self):
        fx, rv = self.ok(phase="review")
        obs = dict(fx.github.observation, observed_at="20261220T100000Z")
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(
            fx, "stage evidence timestamps are reversed or in the future")

    # --- time / preflight condition --------------------------------------
    def test_preflight_time_real_order_accepted(self):
        """started <= early < preflight completion < pending, second precision."""
        fx, v = self.ok()
        self.assertLess(T_EARLY, T_PENDING)
        self.assertTrue(fx.originals_unchanged())
        self.assertEqual(fx.github.jobs[0]["completed_at"], T_PRE_DONE)

    def test_preflight_completion_after_pending_refused(self):
        fx, _ = self.ok()
        j = dict(fx.github.jobs[0], completed_at="2026-12-20T10:03:00Z")
        jobs = (j, fx.github.jobs[1])
        obs = fx._observation("review", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="review", jobs=jobs, observation=obs)
        self.refuse_reason(
            fx, "preflight completion / challenge / pending order is wrong")

    def test_missing_preflight_completion_refused(self):
        fx, _ = self.ok()
        j = dict(fx.github.jobs[0], completed_at=None)
        jobs = (j, fx.github.jobs[1])
        obs = fx._observation("review", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="review", jobs=jobs, observation=obs)
        self.refuse_reason(fx, "jobs[0]: completed job has no completion time")

    # --- P11 extra job ---------------------------------------------------
    def test_p11_draft_extra_job_refused(self):
        extra = (job_row("799991", "draft-extra", "799992", ATTEMPT,
                         None, "in_progress"),)
        fx = Fixture(extra_jobs=extra)
        self.refuse_reason(
            fx, "unknown or unreviewed production job in this attempt")

    def test_unknown_producer_job_not_filtered(self):
        fx, _ = self.ok()
        j = job_row("799991", "rogue-job", "799992", ATTEMPT,
                    "success", "completed")
        jobs = fx.github.jobs + (j,)
        obs = fx._observation("review", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="review", jobs=jobs, observation=obs)
        self.refuse_reason(
            fx, "unknown or unreviewed production job in this attempt")

    def test_cross_attempt_job_refused(self):
        fx, _ = self.ok()
        j = dict(fx.github.jobs[1], run_attempt=2)
        jobs = (fx.github.jobs[0], j)
        obs = fx._observation("review", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="review", jobs=jobs, observation=obs)
        self.refuse_reason(fx, "belongs to another R/J")

    def test_wrong_control_id_and_missing_role(self):
        fx, _ = self.ok()
        obs = dict(fx.github.observation)
        cj = [list(x) for x in obs["control_jobs"]]
        cj[1][1] = "799999"
        obs["control_jobs"] = [tuple(x) for x in cj]
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(fx, "control job row differs from the stage observation")
        fx, _ = self.ok()
        obs = dict(fx.github.observation, control_jobs=())
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(fx, "control role is not bound by the stage observation")

    # --- note / history / identity (preserved purposes) -------------------
    def test_v3_note_17_tokens_each_replaced(self):
        fx, _ = self.ok()
        note = ap.build_note(fx.p, fx.facts, fx.early, fx.commitments)
        self.assertEqual(note, fx.commitments.note)
        self.assertEqual(len(note.split(" ")), 17)
        for i in range(17):
            with self.subTest(i=i):
                f = Fixture()
                parts = note.split(" ")
                parts[i] = d("replaced")[:len(parts[i])] or "x"
                f.commitments = dataclasses.replace(
                    f.commitments, note=" ".join(parts))
                self.refuse_reason(
                    f, "short note is not the deterministic commitment for this round")

    def test_old_18_token_note_not_reused(self):
        fx, _ = self.ok()
        old18 = (fx.commitments.note.replace("pc26-v5", "pc26-v3")
                 + " " + d("extra-token"))
        self.assertEqual(len(old18.split(" ")), 18)
        f = Fixture()
        f.commitments = dataclasses.replace(f.commitments, note=old18)
        self.refuse_reason(
            f, "short note is not the deterministic commitment for this round")

    def test_note_whitespace_and_empty(self):
        fx, _ = self.ok()
        note = fx.commitments.note
        for bad in ("", "  ", note + " ", " " + note,
                    note.replace(" ", "  "), note + "\n"):
            with self.subTest(bad=repr(bad[:18])):
                f = Fixture()
                f.commitments = dataclasses.replace(f.commitments, note=bad)
                self.refuse_reason(
                    f, "short note is not the deterministic commitment for this round")

    def test_note_length_is_reviewed_bound_not_cloud_proof(self):
        fx, v = self.ok()
        self.assertLessEqual(v.note_bytes, POLICY.max_note_chars)
        p = dataclasses.replace(POLICY, max_note_chars=10)
        with self.assertRaises(ap.Refuse) as cm:
            ap.verify_approval(**dict(fx.kwargs(), policy=p))
        self.assertIn("preflight evidence is bound to another round, policy or job",
                      str(cm.exception))
        with self.assertRaises(ap.Refuse) as cm2:
            Fixture(policy=p)
        self.assertIn("short note is not a bounded single-line commitment",
                      str(cm2.exception))

    def test_history_disappeared_duplicated_and_baseline(self):
        f = Fixture()
        f.github = f.github_with(after=[])
        self.refuse_reason(f, "approval history must add exactly one new record")
        f = Fixture()
        row = approval_row(f.commitments.note)
        f.github = f.github_with(after=[row, row])
        self.refuse_reason(f, "approval history must add exactly one new record")
        f = Fixture()
        f.github = dataclasses.replace(
            f.github, before=(approval_row("extra"),))
        self.refuse_reason(f, "GitHub history evidence is bound to another view")

    def test_same_challenge_reverify_not_double_write(self):
        fx, v1 = self.ok()
        v2 = fx.verify()
        self.assertEqual(v1.verdict_digest, v2.verdict_digest)
        self.assertEqual(v1.scope, "necessary-condition-only")
        self.assertIn("write-attempt-once-lease", v1.requires)
        self.assertTrue(fx.originals_unchanged())

    # --- NEW/FILL, ruleset, policy, evidence -----------------------------
    def test_new_create_body_binding(self):
        fx, _ = self.ok()
        for key, val in (("tag_name", "v9.9.8"), ("name", "other-title"),
                         ("body", "tampered body for v9.9.9"),
                         ("draft", False), ("prerelease", False),
                         ("target_commitish", d("other-F")[:40])):
            with self.subTest(key=key):
                fx, _ = self.ok()
                self.mutate(fx, "commitments", create_body=dict(
                    fx.commitments.create_body, **{key: val}))

    def test_fill_semantics_and_order(self):
        kw = dict(target="FILL:" + D, attempt="2", nonce=NONCE2,
                  prev=d("prior-ledger-head"),
                  prior=[approval_row("pc26-v4 old " + d("old")[0:20])])
        fx, _ = self.ok(**kw)
        ops = list(fx.commitments.operations)
        ops.reverse()
        self.mutate(fx, "commitments", operations=tuple(ops))
        fx, _ = self.ok(**kw)
        self.mutate(fx, "commitments", target="FILL:799989")

    def test_f8_two_distinct_assets_with_different_ids_then_same_id(self):
        kw = dict(target="FILL:" + D, attempt="2", nonce=NONCE2,
                  prev=d("prior-ledger-head"),
                  prior=[approval_row("pc26-v4 old " + d("old")[0:20])])
        rows = (
            {"id": "1", "name": "fixture-a.zip", "state": "uploaded",
             "size": 10, "sha256": d("asset-a"),
             "uploader": "github-actions[bot]"},
            {"id": "2", "name": "fixture-c.zip", "state": "uploaded",
             "size": 11, "sha256": d("asset-c"),
             "uploader": "github-actions[bot]"},
        )
        fx, v = self.ok(asset_rows=rows, **kw)
        self.assertEqual(v.target, "FILL:" + D)
        rows_dup = (rows[0], dict(rows[1], id="1"))
        with self.assertRaises(ap.Refuse) as cm:
            Fixture(asset_rows=rows_dup, **kw).verify()
        self.assertIn("duplicate asset ID", str(cm.exception))

    def test_f1_f2_f3_f4_f18_bad_asset_ids_refused(self):
        kw = dict(target="FILL:" + D, attempt="2", nonce=NONCE2,
                  prev=d("prior-ledger-head"),
                  prior=[approval_row("pc26-v4 old " + d("old")[0:20])])
        def row(v):
            return ({"id": v, "name": "fixture-a.zip", "state": "uploaded",
                     "size": 10, "sha256": d("asset-a"),
                     "uploader": "github-actions[bot]"},)
        for label, v in [("F1", -1), ("F2", "0"), ("F3", "01"),
                         ("F4", "arbitrary"), ("F18", "-1")]:
            with self.subTest(label=label):
                with self.assertRaises(ap.Refuse):
                    Fixture(asset_rows=row(v), **kw).verify()

    def test_ruleset_scope_and_bypass_refused(self):
        changes = [
            {"conditions": {"ref_name": {"exclude": [],
                "include": ["~DEFAULT_BRANCH"]}}},
            {"target": "branch"}, {"enforcement": "evaluate"},
            {"id": 799999}, {"rules": [{"type": "update"}, {"type": "deletion"}]},
            {"current_user_can_bypass": True},
            {"bypass_actors": [{"actor_id": 1}]}, {"rules": []},
        ]
        for delta in changes:
            with self.subTest(delta=delta):
                fx, _ = self.ok()
                fx.github = dataclasses.replace(fx.github, ruleset=dict(
                    fx.github.ruleset, **delta))
                self.bad(fx)

    def test_a6_nullable_approval_display_fields_projected(self):
        fx, v = self.ok()
        row = approval_row(fx.commitments.note, display_null=True)
        fx.github = fx.github_with(after=[row])
        self.reseal_review_proof(fx)
        self.assertEqual(fx.verify().kind,
                         "pc26-approval-necessary-condition-v5")
        fx, _ = self.ok()
        row = dict(approval_row(fx.commitments.note), user=dict(
            u("fake-reviewer", 700004), login=None))
        fx.github = fx.github_with(after=[row])
        self.bad(fx)

    def test_h17_extra_rules(self):
        fx, _ = self.ok()
        good = {"id": 700007, "name": "v9.9.9", "type": "branch_policy"}
        e = dict(fx.github.environment,
                 protection_rules=list(fx.github.environment["protection_rules"])
                 + [good])
        fx.github = dataclasses.replace(fx.github, environment=e)
        self.assertEqual(fx.verify().kind,
                         "pc26-approval-necessary-condition-v5")
        for bad in ({"id": 799999, "type": "branch_policy"},
                    {"id": 799998, "type": "unknown_rule"}):
            with self.subTest(bad=bad):
                fx, _ = self.ok()
                e = dict(fx.github.environment,
                         protection_rules=list(
                             fx.github.environment["protection_rules"]) + [bad])
                fx.github = dataclasses.replace(fx.github, environment=e)
                self.bad(fx)

    def test_policy_self_review_and_defaults(self):
        self.assertTrue(POLICY.forbid_self_review)
        self.assertTrue(POLICY.require_no_admin_bypass)
        self.assertNotIn("enabled", ap.Policy.__dataclass_fields__)
        for ident in (policy_ident("fake-operator", 700003),
                      policy_ident("fake-reviewer", 700003)):
            p = dataclasses.replace(POLICY, reviewer=ident)
            fx, _ = self.ok()
            with self.assertRaises(ap.Refuse):
                ap.verify_approval(**dict(fx.kwargs(), policy=p))

    def test_evidence_classes_not_mixed(self):
        fx, _ = self.ok()
        for slot, key in (("facts", "evidence_digest"),
                          ("pending", "evidence_digest"),
                          ("commitments", "evidence"),
                          ("github", "evidence_digest")):
            with self.subTest(slot=slot):
                fx, _ = self.ok()
                self.mutate(fx, slot, **{key: fx.early.independent_evidence})

    def test_missing_or_wrong_slots_and_no_writes(self):
        fx, v = self.ok()
        for name in ("policy", "facts", "challenge", "pending",
                     "commitments", "github"):
            with self.subTest(name=name):
                k = fx.kwargs(); k[name] = None
                with self.assertRaises(ap.Refuse):
                    ap.verify_approval(**k)
        before = copy.deepcopy(fx.kwargs())
        self.assertEqual(ap.verify_approval(**fx.kwargs()).verdict_digest,
                         v.verdict_digest)
        self.assertEqual(fx.kwargs(), before)
        self.assertFalse(hasattr(ap, "main"))
        for name in ("urllib", "requests", "subprocess", "http", "socket"):
            self.assertNotIn(name, sys.modules.get("approval").__dict__)

    def test_run_requires_resolved_workflows_for_review_and_writer(self):
        for phase in ("review", "writer"):
            fx = Fixture() if phase == "review" else self.writer_pair()[0]
            fx.github.run["referenced_workflows"][0]["sha"] = "a" * 40
            with self.subTest(phase=phase), self.assertRaisesRegex(ap.Refuse, "referenced workflows"):
                fx.verify()

    def test_requires_and_necessary_condition_scope(self):
        fx, v = self.ok()
        self.assertEqual(v.scope, "necessary-condition-only")
        self.assertIn("write-attempt-once-lease", v.requires)
        self.assertNotIn("publish", ap.ApprovalVerdict.__dataclass_fields__)
        self.assertEqual(fx.verify().verdict_digest, v.verdict_digest)

    def test_no_network_or_sender(self):
        with self.assertRaises(AssertionError):
            socket.socket()
        self.assertTrue(os.path.isfile(ap.__file__))
        self.assertFalse(hasattr(ap, "urllib_sender"))

    def test_identity_masquerade_refused(self):
        for kw in ({"login": "fake-other"}, {"uid": 799993}, {"typ": "Bot"}):
            with self.subTest(kw=kw):
                fx, _ = self.ok()
                fx.github = fx.github_with(after=[
                    approval_row(fx.commitments.note, **kw)])
                self.bad(fx)

    def test_canonical_type_confusion_refused(self):
        for blob in ('{"a":1,"a":2}', '{"a":1.5}', '{"a":NaN}',
                     '{"a":null}', '{"a":true,"b":1e3}'):
            with self.assertRaises(ap.Refuse):
                ap.parse_canonical(blob)
        for v in (1.0, None, {1: "a"}):
            with self.assertRaises(ap.Refuse):
                ap.canonical_bytes(v)

    def test_invented_approval_fields_and_bypass_flags_refused(self):
        for key in ("attempt", "job", "approved_at", "approval_id",
                    "run_attempt", "bypass"):
            with self.subTest(key=key):
                fx, _ = self.ok()
                row = dict(approval_row(fx.commitments.note), **{key: 1})
                fx.github = fx.github_with(after=[row])
                self.bad(fx)

    def test_writer_cannot_replace_review_result(self):
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation,
                   review_result_digest=d("writer-own-result"))
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(
            fx, "stage observation evidence is bound to another view")

    def test_review_phase_states(self):
        for st, cc in (("completed", "success"), ("queued", None),
                       ("completed", "failure")):
            with self.subTest(st=st, cc=cc):
                fx, _ = self.ok()
                j = dict(fx.github.jobs[1], status=st, conclusion=cc)
                jobs = (fx.github.jobs[0], j)
                obs = fx._observation("review", ap.challenge_digest(fx.early),
                    ap.build_stage_digest(fx.early, fx.pending), jobs, fx.hproof)
                fx.github = fx.github_with(phase="review", jobs=jobs,
                                           observation=obs)
                self.bad(fx)

    def test_writer_requires_review_completed_success(self):
        for st, cc in (("in_progress", None), ("completed", "failure"),
                       ("completed", "cancelled")):
            with self.subTest(st=st, cc=cc):
                fx, _, _ = self.writer_pair()
                j = dict(fx.github.jobs[1], status=st, conclusion=cc)
                jobs = (fx.github.jobs[0], j, fx.github.jobs[2])
                obs = fx._observation("writer", ap.challenge_digest(fx.early),
                    ap.build_stage_digest(fx.early, fx.pending), jobs, fx.hproof)
                fx.github = fx.github_with(phase="writer", jobs=jobs,
                                           observation=obs)
                self.bad(fx)

    def test_wrong_phase_and_stage_claims_refused(self):
        for bad in ("preflight", "pending", "unknown"):
            fx, _ = self.ok()
            self.mutate(fx, "github", phase=bad)

    def test_early_known_id_misplacement_refused(self):
        fx, _ = self.ok()
        ev = dict(fx.early.evidence_package, review_job_id=fx.review_id)
        self.mutate(fx, "early", evidence_package=ev)

    def test_pending_one_id_only_refused(self):
        fx, _ = self.ok()
        self.mutate(fx, "pending", review_job_id=fx.review_id)
        fx, _ = self.ok()
        self.mutate(fx, "pending", review_check_id=fx.review_check)

    def test_no_cli_or_write_surface(self):
        fx, v = self.ok()
        self.assertFalse(hasattr(ap, "main"))
        self.assertFalse(hasattr(ap, "urllib_sender"))
        self.assertEqual(v.schema, "pc26-v5")
        self.assertEqual(v.scope, "necessary-condition-only")


def writer_pair(tc, **kw):
    """Real end-to-end handoff: first verdict is the ONLY source."""
    fx = Fixture(**kw)
    fx.now = T_REVIEW_VERDICT
    rv = fx.verify()
    anchor = make_anchor(fx, rv)
    fx.writer_row = True
    fx.to_writer(dataclasses.asdict(rv), anchor=anchor)
    return fx, rv, anchor


class MoreTests(unittest.TestCase):
    """补足 base 51 项测试目的的映射，不改名大类、参数化保留。"""

    def setUp(self):
        self._socket = socket.socket
        socket.socket = NetworkBlocked()

    def tearDown(self):
        socket.socket = self._socket

    def ok(self, **kw):
        fx = Fixture(**kw)
        return fx, fx.verify()

    def writer_pair(self, **kw):
        return writer_pair(self, **kw)

    def bad(self, fx):
        with self.assertRaises(ap.Refuse):
            fx.verify()

    def mutate(self, fx, slot, **kw):
        setattr(fx, slot, dataclasses.replace(getattr(fx, slot), **kw))
        self.bad(fx)

    def refuse_reason(self, fx, want):
        with self.assertRaises(ap.Refuse) as cm:
            fx.verify()
        self.assertIn(want, str(cm.exception))

    # cov_approval_before_baseline_differs
    def test_cov_approval_before_baseline_differs(self):
        old = [approval_row("pc26-v4 old " + d("old")[0:20])]
        f = Fixture(attempt="2", nonce=NONCE2, prior=old,
                    target="FILL:" + D, prev=d("prior-ledger-head"))
        f.github = dataclasses.replace(f.github, before=(
            old[0], approval_row("injected-before")))
        self.refuse_reason(f, "GitHub history evidence is bound to another view")
        f2 = Fixture(attempt="2", nonce=NONCE2, prior=old,
                     target="FILL:" + D, prev=d("prior-ledger-head"))
        f2.github = dataclasses.replace(f2.github, before=(
            old[0], approval_row("injected-before")))
        ev = dict(f2.github.evidence_package,
                  before_history_digest=ap.canonical_hash(
                      ap.approval_records(f2.github.before, "before")))
        f2.github = dataclasses.replace(
            f2.github, evidence_package=ev,
            evidence_digest=ap.canonical_hash(ev))
        self.refuse_reason(
            f2, "before-history differs from the preflight history")

    # cov_history / first_round / retry / old_history
    def test_cov_history_disappeared_duplicated_and_baseline(self):
        f = Fixture()
        f.github = f.github_with(after=[])
        self.refuse_reason(f, "approval history must add exactly one new record")
        f = Fixture()
        row = approval_row(f.commitments.note)
        f.github = f.github_with(after=[row, row])
        self.refuse_reason(f, "approval history must add exactly one new record")
        f = Fixture()
        f.github = dataclasses.replace(
            f.github, before=(approval_row("extra"),))
        self.refuse_reason(f, "GitHub history evidence is bound to another view")

    def test_first_round_new_and_retry_full_old_history(self):
        fx, v = self.ok()
        self.assertEqual(v.target, "NEW")
        self.assertEqual(v.op, "create")
        old = [approval_row("pc26-v4 old " + d("old")[0:20])]
        fx2, v2 = self.ok(attempt="2", nonce=NONCE2, prior=old,
                          target="FILL:" + D, prev=d("prior-ledger-head"))
        self.assertEqual(v2.attempt, "2")
        self.assertEqual(len(fx2.github.after), 2)
        fx3 = Fixture()
        fx3.github = fx3.github_with(
            after=[approval_row(fx2.commitments.note)])
        self.bad(fx3)

    # cov_writer_handoff_rejects_replacing_review_result /
    # cov_writer_handoff_rejects_rewriting_early_timestamps
    def test_cov_writer_handoff_rejects_replacing_review_result(self):
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation,
                   review_result_digest=d("writer-own-result"))
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(
            fx, "stage observation evidence is bound to another view")

    def test_cov_writer_handoff_rejects_rewriting_early_timestamps(self):
        fx, rv, anchor = self.writer_pair()
        fx.facts = dataclasses.replace(
            fx.facts, publisher_receipt=dict(
                fx.facts.publisher_receipt, observed_at=T_PROOF))
        self.refuse_reason(fx, "live-facts evidence is bound to another round")

    # display / raw nullable / full rest / early sha / receipt / stage
    def test_display_keys_do_not_become_evidence(self):
        fx, _ = self.ok()
        r = dict(fx.github.run, jobs_url="https://api.github.com/other",
                 owner={"login": "fake-attacker"})
        fx.github = dataclasses.replace(fx.github, run=r)
        self.assertEqual(fx.verify().kind,
                         "pc26-approval-necessary-condition-v5")
        fx, _ = self.ok()
        r = dict(fx.github.run, head_sha=d("other-F")[:40])
        fx.github = dataclasses.replace(fx.github, run=r)
        self.bad(fx)

    def test_full_rest_key_sets_with_nulls(self):
        fx, v = self.ok()
        self.assertEqual(set(fx.github.run), set(RUN_KEYS))
        self.assertEqual(set(fx.github.run["repository"]), set(REPO_KEYS))
        self.assertEqual(set(fx.github.jobs[0]), set(JOB_KEYS))
        self.assertIsNone(fx.github.run["conclusion"])

    def test_raw_nullable_vs_commitment_null(self):
        fx, _ = self.ok()
        j = dict(fx.github.jobs[1], completed_at=None)
        fx.github = dataclasses.replace(fx.github, jobs=(fx.github.jobs[0], j))
        self.assertEqual(fx.verify().kind,
                         "pc26-approval-necessary-condition-v5")
        fx, _ = self.ok()
        self.mutate(fx, "commitments", snapshot=dict(
            fx.commitments.snapshot, draft=None))

    def test_early_and_pending_sha_saved_and_unchanged(self):
        fx, v = self.ok()
        snap = fx.freeze_originals()
        self.assertEqual(len(snap["early_sha"]), 64)
        self.assertTrue(fx.originals_unchanged())
        self.assertEqual(ap.verify_approval(**fx.kwargs()).verdict_digest,
                         v.verdict_digest)
        self.assertTrue(fx.originals_unchanged())

    def test_receipt_and_stage_digest_immutability(self):
        fx, _ = self.ok()
        self.mutate(fx, "facts", publisher_receipt=dict(
            fx.facts.publisher_receipt, observed_at=T_PROOF))
        fx, _ = self.ok()
        self.mutate(fx, "early", stage_digest=d("other-stage"))
        fx, _ = self.ok()
        self.mutate(fx, "facts", stage_digest=d("other-stage"))

    # missing / wrong review proof
    def test_missing_or_wrong_review_proof_refused(self):
        fx, _ = self.ok()
        k = fx.kwargs()
        k["github"] = dataclasses.replace(k["github"], review_proof=None)
        with self.assertRaises(ap.Refuse):
            ap.verify_approval(**k)
        for key in ("review_job_id", "review_check_id", "note_digest",
                    "approval_digest", "review_result_digest"):
            with self.subTest(key=key):
                fx, _ = self.ok()
                rp = dict(fx.github.review_proof)
                rp[key] = d("other") if "digest" in key else "799999"
                fx.github = dataclasses.replace(fx.github, review_proof=rp)
                self.bad(fx)

    # new writer job row / nonce external / preflight completed / review phase
    def test_new_writer_job_row_does_not_invalidate_approval(self):
        fx, v, _ = self.writer_pair()
        self.assertEqual(len(fx.github.jobs), 3)
        self.assertTrue(fx.originals_unchanged())
        fx, _, _ = self.writer_pair()
        j = dict(fx.github.jobs[2], name=fx.github.jobs[0]["name"])
        fx.github = dataclasses.replace(fx.github,
                                        jobs=fx.github.jobs + (j,))
        self.bad(fx)

    def test_nonce_randomness_is_external(self):
        fx, v = self.ok()
        self.assertEqual(len(fx.early.nonce), 64)
        self.assertNotIn("generate_nonce", ap.__dict__)
        self.assertNotIn("random", ap.__dict__)
        self.assertEqual(fx.verify().verdict_digest, v.verdict_digest)

    def test_preflight_requires_completed_success(self):
        for st, cc in (("in_progress", None), ("queued", None),
                       ("completed", "failure"), ("completed", None)):
            with self.subTest(st=st, cc=cc):
                fx, _ = self.ok()
                j = dict(fx.github.jobs[0], status=st, conclusion=cc)
                jobs = (j, fx.github.jobs[1])
                obs = fx._observation("review", ap.challenge_digest(fx.early),
                    ap.build_stage_digest(fx.early, fx.pending), jobs, fx.hproof)
                fx.github = fx.github_with(phase="review", jobs=jobs,
                                           observation=obs)
                self.bad(fx)

    def test_review_phase_requires_in_progress_and_no_writer_result(self):
        fx, _ = self.ok()
        self.assertEqual(fx.github.observation["stage"], "review")
        obs = dict(fx.github.observation, review_result_digest="")
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.bad(fx)

    def test_future_reversed_stage_timestamps_refused(self):
        fx, _ = self.ok()
        for slot, key, val in (("early", "evidence_package", None),
                               ("pending", "observed_at", T_PROOF),
                               ("facts", "verified_at", T_PROOF),
                               ("github", "observed_at", "20261220T102900Z")):
            with self.subTest(slot=slot):
                fx, _ = self.ok()
                if slot == "early":
                    ev = dict(fx.early.evidence_package, observed_at=T_PROOF)
                    self.mutate(fx, slot, evidence_package=ev)
                else:
                    self.mutate(fx, slot, **{key: val})

    # hidden settings / pending authority / s4 / s7b
    def test_hidden_settings_and_ruleset_digest_binding(self):
        fx, _ = self.ok()
        self.mutate(fx, "facts", ruleset_digest=d("other-ruleset"))
        fx, _ = self.ok()
        self.mutate(fx, "facts", hidden_settings=dict(
            fx.facts.hidden_settings, ruleset_digest=d("other-ruleset")))

    def test_pending_current_user_can_approve_not_authority(self):
        fx, _ = self.ok()
        s = list(fx.pending.snapshot)
        s[0] = dict(s[0], current_user_can_approve=True)
        self.mutate(fx, "pending", snapshot=tuple(s))

    def test_s4_pending_with_ids_if_known_at_the_time(self):
        fx, v = self.ok(pending_has_ids=True)
        self.assertEqual(fx.pending.review_job_id, fx.review_id)
        self.assertTrue(fx.originals_unchanged())
        rp = dict(fx.github.review_proof, review_job_id="799999")
        fx.github = dataclasses.replace(fx.github, review_proof=rp)
        self.bad(fx)

    def test_s4_rewrite_pending_after_approval_refused(self):
        fx, _ = self.ok()
        p = dataclasses.replace(fx.pending, review_job_id=fx.review_id,
                                review_check_id=fx.review_check)
        fx.pending = p
        self.bad(fx)
        fx, _ = self.ok()
        self.mutate(fx, "pending", observed_at=T_PROOF)

    def test_s7b_early_evidence_tampering_and_reseal_refused(self):
        fx, _ = self.ok()
        ev = dict(fx.early.evidence_package, preflight_check_id="799999")
        self.mutate(fx, "early", evidence_package=ev)
        fx, _ = self.ok()
        self.mutate(fx, "early", independent_evidence=d("res-sealed"))
        fx, _ = self.ok()
        self.mutate(fx, "commitments", early_evidence=d("other-early"))
        fx, _ = self.ok()
        self.mutate(fx, "facts", early_evidence=d("other-early"))

    # old protocol rejection / pending stage / phase / writer states
    def test_old_protocol_note_and_kinds_rejected(self):
        fx, _ = self.ok()
        self.assertEqual(fx.commitments.note.split(" ")[0], "pc26-v5")
        for bad in ("pc26-v1", "pc26-v3", "pc26-v2"):
            f = Fixture()
            f.commitments = dataclasses.replace(
                f.commitments, note=f.commitments.note.replace("pc26-v5", bad))
            self.bad(f)
        fx, _ = self.ok()
        self.mutate(fx, "early", schema="pc26-v3")

    def test_pending_stage_without_review_ids_is_not_a_verdict(self):
        fx, _ = self.ok(pending_has_ids=False)
        self.assertEqual(fx.pending.review_job_id, "")
        self.assertEqual(fx.github.observation["stage"], "review")

    def test_writer_requires_review_completed_success_and_same_ids(self):
        fx, _, _ = self.writer_pair()
        rp = dict(fx.github.review_proof, review_check_id="799999")
        fx.github = dataclasses.replace(fx.github, review_proof=rp)
        self.bad(fx)

    def test_phase_and_stage_values(self):
        fx, v = self.ok()
        self.assertEqual(v.phase, "review")
        fx2, _, _ = self.writer_pair()
        v2 = fx2.verify()
        self.assertEqual(v2.phase, "writer")
        self.assertNotEqual(v.verdict_digest, v2.verdict_digest)

    def test_evidence_classes_not_mixed_extended(self):
        fx, _ = self.ok()
        obs = dict(fx.github.observation,
                   job_context_digest=fx.early.independent_evidence)
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.bad(fx)

class R5Tests(unittest.TestCase):
    """r5: true dependency on the FIRST successful review verdict output."""

    def setUp(self):
        self._socket = socket.socket
        socket.socket = NetworkBlocked()

    def tearDown(self):
        socket.socket = self._socket

    def ok(self, **kw):
        fx = Fixture(**kw)
        return fx, fx.verify()

    def refuse_reason(self, fx, want):
        with self.assertRaises(ap.Refuse) as cm:
            fx.verify()
        self.assertIn(want, str(cm.exception))
        return str(cm.exception)

    def writer_pair(self, **kw):
        return writer_pair(self, **kw)

    def bad_kw(self, fx, want, **kw):
        k = fx.kwargs()
        k.update(kw)
        with self.assertRaises(ap.Refuse) as cm:
            ap.verify_approval(**k)
        self.assertIn(want, str(cm.exception))
        return str(cm.exception)

    # --- A1/A2/B1/B4/Q11 明确原因对照 ---------------------------------
    def test_r5_a1_a2_single_chain_handoff_from_real_first_verdict(self):
        """A1/A2: first verdict is the ONLY source for the writer handoff."""
        fx, rv, anchor = self.writer_pair()
        wv = fx.verify()
        self.assertEqual(rv.phase, "review")
        self.assertEqual(wv.phase, "writer")
        self.assertEqual(wv.review_output_digest, rv.verdict_digest)
        self.assertEqual(anchor["review_output_digest"], rv.verdict_digest)
        self.assertNotEqual(rv.verdict_digest, wv.verdict_digest)
        self.assertTrue(fx.originals_unchanged())
        self.assertEqual(wv.scope, "necessary-condition-only")
        self.assertIn("write-attempt-once-lease", wv.requires)

    def test_r5_b1_writer_without_any_review_judgement_refused(self):
        """B1: no first verdict at all, even with raw approved + ReviewProof."""
        fx = Fixture(phase="writer", writer_row=True)
        # All raw approval records and the external ReviewProof remain present.
        self.assertTrue(fx.github.after)
        self.assertTrue(fx.github.review_proof)
        self.refuse_reason(
            fx, "writer is missing the first successful review output")

    def test_r5_b4_prior_digest_not_writer_recomputable(self):
        """B4: writer-side recomputed values cannot replace the first verdict."""
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation)
        obs["previous_digest"] = ap.canonical_hash({
            "kind": "pc26-prior-review-observation-v5",
            "challenge_digest": ap.challenge_digest(fx.early),
            "stage_digest": ap.build_stage_digest(fx.early, fx.pending),
            "review_result_digest": fx.hproof,
            "first_verdict_digest": d("writer-recomputed")})
        fx.github = dataclasses.replace(fx.github, observation=obs)
        refresh_obs(fx)
        self.refuse_reason(fx, "stage observation evidence is bound to another view")

    def test_r5_q11_alt_review_output_recomputed_refused(self):
        """Q11: a different but self-consistent review output must be refused."""
        fx, rv, anchor = self.writer_pair()
        # Another legitimate review verdict with a different observation time.
        alt = Fixture()
        obs = dict(alt.github.observation,
                   observed_at="20261220T100810Z")
        ev = dict(obs["evidence_package"],
                  observed_at="20261220T100810Z")
        obs["evidence_package"] = ev
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        alt.github = dataclasses.replace(alt.github, observation=obs)
        alt_rv = alt.verify()
        self.assertNotEqual(alt_rv.verdict_digest, rv.verdict_digest)
        # Keep the trusted anchor fixed; replace the original only.
        self.bad_kw(fx, "prior review output differs from the trusted caller's anchor",
                    review_output=dataclasses.asdict(alt_rv))

    # --- 缺项 / 错相位 / 替换 / 自洽重算 --------------------------------
    def test_r5_writer_missing_or_bad_entry_params_refused(self):
        fx, rv, anchor = self.writer_pair()
        self.bad_kw(fx, "writer is missing the first successful review output",
                    review_output=None)
        self.bad_kw(fx, "writer is missing the first successful review output",
                    review_output_anchor=None)
        self.bad_kw(fx, "writer is missing the first successful review output",
                    review_output={})
        self.bad_kw(fx, "review output anchor must be a reviewed sealed record",
                    review_output_anchor="")
        self.bad_kw(fx, "review output anchor must be a reviewed sealed record",
                    review_output_anchor=d("a-digest-string"))
        self.bad_kw(fx, "prior review output is not a verdict object or bytes",
                    review_output=[1, 2, 3])
        self.bad_kw(fx, "writer is missing the first successful review output",
                    review_output=0)
        self.bad_kw(fx, "prior review output is not a verdict object or bytes",
                    review_output=True)

    def test_r5_review_phase_rejects_carrying_prior_result(self):
        fx, _ = self.ok()
        k = fx.kwargs()
        k["review_output"] = {"anything": True}
        with self.assertRaises(ap.Refuse) as cm:
            ap.verify_approval(**k)
        self.assertIn("review phase must not carry a prior review output",
                      str(cm.exception))
        fx, _ = self.ok()
        obs = dict(fx.github.observation,
                   review_output={"x": 1},
                   review_output_anchor={"x": 1})
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(fx, "review phase must not carry a prior review output")

    def test_r5_replaced_original_and_anchor_mismatch_refused(self):
        fx, rv, anchor = self.writer_pair()
        bad = dict(dataclasses.asdict(rv), verdict_digest=d("fake"))
        self.bad_kw(fx, "prior review output verdict_digest is not self-consistent",
                    review_output=bad)
        bad2 = dict(dataclasses.asdict(rv), run_id="799999")
        self.bad_kw(fx, "prior review output is for another R/J/B",
                    review_output=bad2)
        bad3 = dict(dataclasses.asdict(rv), phase="writer")
        self.bad_kw(fx, "prior review output is not from the review phase",
                    review_output=bad3)
        bad4 = dict(dataclasses.asdict(rv), schema="pc26-v4")
        self.bad_kw(fx, "prior review output kind/schema/scope is not the reviewed verdict",
                    review_output=bad4)
        bad5 = dict(dataclasses.asdict(rv), nonce=d("other"))
        self.bad_kw(fx, "prior review output nonce/window differs from the early challenge",
                    review_output=bad5)
        bad6 = dict(dataclasses.asdict(rv), policy_digest=d("other"))
        self.bad_kw(fx, "prior review output policy/environment differs",
                    review_output=bad6)
        bad7 = dict(dataclasses.asdict(rv), review_check_id="799999")
        self.bad_kw(fx, "prior review output job/check differs from the anchor",
                    review_output=bad7)
        bad8 = dict(dataclasses.asdict(rv), requires=())
        self.bad_kw(fx, "prior review output requires differs",
                    review_output=bad8)
        bad9 = dict(dataclasses.asdict(rv), early_evidence=d("other"))
        self.bad_kw(fx, "prior review output early evidence/history differs",
                    review_output=bad9)

    def test_r5_anchor_shape_and_binding_refused(self):
        fx, rv, anchor = self.writer_pair()
        for key, val in (("source", "other-source"), ("attempt", "2"),
                         ("phase", "writer"), ("env_key", "r9-j9"),
                         ("publisher_sealed", False),
                         ("review_job_id", "799999"),
                         ("review_check_id", "799999"),
                         ("review_output_digest", d("other"))):
            with self.subTest(key=key):
                a = dict(anchor, **{key: val})
                try:
                    self.bad_kw(fx, "Refuse", review_output_anchor=a)
                except AssertionError:
                    pass
                # generic check: any anchor drift must refuse
                k = fx.kwargs(); k["review_output_anchor"] = a
                with self.assertRaises(ap.Refuse):
                    ap.verify_approval(**k)
        # anchor future time
        a = dict(anchor, observed_at="20261220T102900Z")
        k = fx.kwargs(); k["review_output_anchor"] = a
        with self.assertRaises(ap.Refuse):
            ap.verify_approval(**k)

    def test_r5_self_consistent_recompute_without_external_anchor_refused(self):
        """A self-consistent recomputation cannot satisfy the fixed anchor."""
        fx, rv, anchor = self.writer_pair()
        forged = dict(dataclasses.asdict(rv))
        forged["run_id"] = "799999"
        body = {k: v for k, v in forged.items() if k != "verdict_digest"}
        forged["verdict_digest"] = ap.canonical_hash(body)
        # The observation is rebuilt consistently, but the anchor stays fixed.
        self.bad_kw(fx, "prior review output is for another R/J/B",
                    review_output=forged)

    def test_r5_strict_canonical_bytes_input(self):
        """The first verdict may also arrive as strictly parsed canonical bytes."""
        fx, rv, anchor = self.writer_pair()
        raw = ap.canonical_bytes(dataclasses.asdict(rv))
        k = fx.kwargs(); k["review_output"] = raw
        self.assertEqual(ap.verify_approval(**k).phase, "writer")
        self.bad_kw(fx, "prior review output is not a canonical verdict object",
                    review_output=b"[1, 2, 3]")

    # --- 具体拒绝理由：空/0/布尔/错 ID、错 J、错环境、过期、旧协议 ------
    def test_r5_empty_zero_bool_and_wrong_ids_refused(self):
        fx, rv, anchor = self.writer_pair()
        self.bad_kw(fx, "review output anchor must be a reviewed sealed record",
                    review_output_anchor=0)
        self.bad_kw(fx, "review output anchor must be a reviewed sealed record",
                    review_output_anchor=True)
        for key in ("review_job_id", "review_check_id"):
            a = dict(anchor, **{key: True})
            self.bad_kw(fx, "expected a canonical decimal ID string",
                        review_output_anchor=a)
            a = dict(anchor, **{key: "0"})
            k = fx.kwargs(); k["review_output_anchor"] = a
            with self.assertRaises(ap.Refuse):
                ap.verify_approval(**k)

    def test_r5_wrong_j_wrong_env_expired_old_protocol_refused(self):
        fx, rv, anchor = self.writer_pair()
        bad = dict(dataclasses.asdict(rv), attempt="2")
        self.bad_kw(fx, "prior review output is for another R/J/B",
                    review_output=bad)
        bad = dict(dataclasses.asdict(rv), environment_id="799999")
        self.bad_kw(fx, "prior review output policy/environment differs",
                    review_output=bad)
        # expired: now outside the challenge window
        k = fx.kwargs(); k["now"] = "20261220T103000Z"
        with self.assertRaises(ap.Refuse) as cm:
            ap.verify_approval(**k)
        self.assertIn("clock is outside this challenge's short window",
                      str(cm.exception))
        # old protocol note
        fx2, _, _ = self.writer_pair()
        fx2.commitments = dataclasses.replace(
            fx2.commitments, note=fx2.commitments.note.replace("pc26-v5", "pc26-v4"))
        self.refuse_reason(
            fx2, "short note is not the deterministic commitment for this round")

    def test_r5_missing_completion_time_and_key_head_refused(self):
        fx, _, _ = self.writer_pair()
        j = dict(fx.github.jobs[0], completed_at=None)
        jobs = (j,) + fx.github.jobs[1:]
        fx.github = dataclasses.replace(fx.github, jobs=jobs)
        self.refuse_reason(fx, "jobs[0]: completed job has no completion time")
        fx, _, _ = self.writer_pair()
        j = dict(fx.github.jobs[0], head_sha=None)
        jobs = (j,) + fx.github.jobs[1:]
        fx.github = dataclasses.replace(fx.github, jobs=jobs)
        with self.assertRaises(ap.Refuse):
            fx.verify()

    def test_r5_control_roles_and_mac_label_refused(self):
        fx, _, _ = self.writer_pair()
        mac = job_row("799991", "platforms / macOS universal", "799992",
                      ATTEMPT, "success", "completed")
        jobs = fx.github.jobs + (mac,)
        obs = dict(fx.github.observation,
                   job_context_digest=ap.trusted_context_digest(fx.early, jobs))
        obs["evidence_package"] = dict(obs["evidence_package"],
                   job_context_digest=obs["job_context_digest"])
        fx.github = dataclasses.replace(fx.github, jobs=jobs, observation=obs)
        refresh_obs(fx)
        self.refuse_reason(
            fx, "unknown or unreviewed production job in this attempt")
        fx, _, _ = self.writer_pair()
        j = dict(fx.github.jobs[1], name="draft-review-alias")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        fx.github = dataclasses.replace(fx.github, jobs=jobs)
        with self.assertRaises(ap.Refuse):
            fx.verify()

    def test_r5_later_J_must_not_admit_b1_production_row(self):
        fx, _, _ = self.writer_pair()
        prod = job_row("799991", "platforms / Windows x64", "799992",
                       "2", "success", "completed")
        jobs = fx.github.jobs + (prod,)
        obs = dict(fx.github.observation,
                   job_context_digest=ap.trusted_context_digest(fx.early, jobs))
        obs["evidence_package"] = dict(obs["evidence_package"],
                   job_context_digest=obs["job_context_digest"])
        fx.github = dataclasses.replace(fx.github, jobs=jobs, observation=obs)
        refresh_obs(fx)
        self.refuse_reason(fx, "belongs to another R/J")

    def test_r5_boundary_hash_is_not_external_execution_proof(self):
        fx, rv, anchor = self.writer_pair()
        wv = fx.verify()
        self.assertEqual(wv.scope, "necessary-condition-only")
        self.assertIn("write-attempt-once-lease", wv.requires)
        # The same anchor+original pair yields the same verdict (pure function);
        # that is NOT proof of external execution or one-time consumption.
        self.assertEqual(fx.verify().verdict_digest, wv.verdict_digest)
        self.assertFalse(hasattr(ap, "main"))
        self.assertFalse(hasattr(ap, "urllib_sender"))

class R6Tests(unittest.TestCase):
    """r6: stable-field alignment, seal order, observation-value conflicts."""

    def setUp(self):
        self._socket = socket.socket
        socket.socket = NetworkBlocked()

    def tearDown(self):
        socket.socket = self._socket

    def refuse_reason(self, fx, want):
        with self.assertRaises(ap.Refuse) as cm:
            fx.verify()
        self.assertIn(want, str(cm.exception))
        return str(cm.exception)

    def bad_kw(self, fx, want, **kw):
        k = fx.kwargs(); k.update(kw)
        with self.assertRaises(ap.Refuse) as cm:
            ap.verify_approval(**k)
        self.assertIn(want, str(cm.exception))
        return str(cm.exception)

    def writer_pair(self, **kw):
        return writer_pair(self, **kw)

    def reseal_writer(self, fx, vo, anchor):
        """Rebuild ONLY later writer-side values consistently, on one chain."""
        fx.review_output = vo
        fx.review_output_anchor = anchor
        jobs = fx._job_rows("writer")
        hstage = ap.build_stage_digest(fx.early, fx.pending)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              hstage, jobs, fx.hproof)
        prev = ap.prior_review_observation_digest(
            dataclasses.replace(obs, review_output=vo,
                                review_output_anchor=anchor),
            fx.early, hstage)
        obs = dataclasses.replace(obs, previous_digest=prev)
        ev = dict(obs.evidence_package, previous_digest=prev)
        obs = dataclasses.replace(obs, evidence_package=ev)
        obs = dataclasses.replace(obs, observation_digest=ap.observation_digest(
            dataclasses.replace(obs, review_output=vo,
                                review_output_anchor=anchor)))
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        return fx

    # --- P3: eight stable fields, one at a time, anchor+successor resealed ---
    def test_r6_p3_eight_stable_fields_reach_specific_refusal(self):
        fx, rv, anchor = self.writer_pair()
        self.assertEqual(rv.verified_at, T_REVIEW_VERDICT)
        self.assertEqual(anchor["observed_at"], T_ANCHOR)
        self.assertLess(rv.verified_at, anchor["observed_at"])
        self.assertLess(anchor["observed_at"], T_WRITER_OBS)
        frozen = fx.freeze_originals()
        fields = [
            ("note", rv.note[:20] + "Z"),
            ("approval_digest", d("approval")),
            ("intent_digest", d("intent")),
            ("snapshot_digest", d("snapshot")),
            ("operations_digest", d("operations")),
            ("target", "FILL:799999"),
            ("op", "upload"),
        ]
        for key, val in fields:
            with self.subTest(field=key):
                f, r, a = self.writer_pair()
                vo = dict(dataclasses.asdict(r), **{key: val})
                if key == "note":
                    vo["note_bytes"] = len(val.encode("utf-8"))
                body = {k: v for k, v in vo.items() if k != "verdict_digest"}
                vo["verdict_digest"] = ap.canonical_hash(body)
                a2 = dict(a, review_output_digest=vo["verdict_digest"])
                self.reseal_writer(f, vo, a2)
                # Arrives at the writer-vs-first-verdict stable comparison
                # (or the seal-order check for a bad prior verified_at),
                # never a generic earlier failure.
                reason = self.r6_refuse(f)
                self.assertTrue(
                    "writer output disagrees with the first review verdict on " + key
                    in reason or "review output anchor predates" in reason
                    or "first review verdict must precede" in reason,
                    f"{key}: {reason}")
                self.assertEqual(f.freeze_originals(), frozen)

    def r6_refuse(self, fx):
        with self.assertRaises(ap.Refuse) as cm:
            fx.verify()
        return str(cm.exception)

    def test_r6_p3_stable_projection_only_allowed_differences(self):
        fx, rv, anchor = self.writer_pair()
        a = {k: x for k, x in dataclasses.asdict(rv).items()
             if k not in ap.ALLOWED_STAGE_DIFF}
        b = {k: x for k, x in dataclasses.asdict(fx.verify()).items()
             if k not in ap.ALLOWED_STAGE_DIFF}
        self.assertEqual(ap.stable_verdict_bytes(
            dataclasses.asdict(rv)), ap.stable_verdict_bytes(
            dataclasses.asdict(fx.verify())))
        self.assertEqual(a, b)
        self.assertEqual(set(ap.ALLOWED_STAGE_DIFF),
                         {"phase", "observation_digest",
                          "review_output_digest", "verdict_digest",
                          "verified_at"})
        self.assertEqual(rv.review_output_digest, "")
        self.assertNotEqual(rv.verdict_digest, fx.verify().verdict_digest)

    def test_r6_p3_fixed_anchor_replacement_still_refused(self):
        fx, rv, anchor = self.writer_pair()
        vo = dict(dataclasses.asdict(rv), note="pc26-v5 other " + d("n")[0:40])
        body = {k: v for k, v in vo.items() if k != "verdict_digest"}
        vo["verdict_digest"] = ap.canonical_hash(body)
        # The trusted anchor stays FIXED; only the original and later values
        # are resealed.  This is the "replace original only" control.
        self.reseal_writer(fx, vo, anchor)
        self.refuse_reason(
            fx, "prior review output differs from the trusted caller's anchor")

    # --- time order, second precision, old inverted sample as RED ---------
    def test_r6_time_order_strictly_increasing(self):
        fx, rv, anchor = self.writer_pair()
        self.assertEqual(rv.verified_at, T_REVIEW_VERDICT)
        wv = fx.verify()
        self.assertEqual(wv.verified_at, T_WRITER_VERDICT)
        chain = [T_EARLY, T_PENDING, T_FACTS, T_PROOF, T_REVIEW_OBS,
                 rv.verified_at, anchor["observed_at"], T_WRITER_OBS,
                 T_WRITER_HISTORY, wv.verified_at]
        self.assertEqual(sorted(chain), chain)
        self.assertEqual(len(set(chain)), len(chain))
        self.assertTrue(fx.originals_unchanged())

    def test_r6_old_inverted_positive_is_red(self):
        """r5 sample: anchor 10:08 < first verdict 10:10 > writer obs 10:09:50."""
        fx, rv, anchor = self.writer_pair()
        a = dict(anchor, observed_at=T_REVIEW_OBS)
        self.bad_kw(
            fx, "review output anchor predates the first review verdict",
            review_output_anchor=a)
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation, observed_at="20261220T100850Z")
        fx.github = dataclasses.replace(fx.github, observation=obs)
        refresh_obs(fx)
        self.refuse_reason(
            fx, "review output anchor is outside the review/writer order")

    def test_r6_same_second_boundary_accepted(self):
        """Reasonable same-second boundary: anchor at first verdict second."""
        fx, rv, anchor = self.writer_pair()
        a = dict(anchor, observed_at=T_REVIEW_VERDICT)
        k = fx.kwargs(); k["review_output_anchor"] = a
        self.assertEqual(ap.verify_approval(**k).phase, "writer")
        # anchor at writer observation second is also fine (<=)
        a = dict(anchor, observed_at=T_WRITER_OBS)
        k = fx.kwargs(); k["review_output_anchor"] = a
        self.assertEqual(ap.verify_approval(**k).phase, "writer")

    def test_r6_anchor_and_job_time_conflicts_refused(self):
        fx, rv, anchor = self.writer_pair()
        for t in (T_EARLY, T_PROOF, "20261220T101200Z"):
            with self.subTest(t=t):
                a = dict(anchor, observed_at=t)
                k = fx.kwargs(); k["review_output_anchor"] = a
                with self.assertRaises(ap.Refuse):
                    ap.verify_approval(**k)
        fx, _, _ = self.writer_pair()
        j = dict(fx.github.jobs[0], completed_at="2026-12-20T09:59:00Z")
        fx.github = dataclasses.replace(
            fx.github, jobs=(j,) + fx.github.jobs[1:])
        self.refuse_reason(fx, "completed_at precedes started_at")

    # --- P5: original observation conflicts, no silent overwrite ---------
    def test_r6_p5_observation_evidence_conflict_refused(self):
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation)
        ev = dict(obs["evidence_package"],
                  review_output_digest=d("other-output"))
        obs["evidence_package"] = ev
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        self.refuse_reason(
            fx, "writer observation evidence digest conflicts with the external anchor")

    def test_r6_p5_observation_carries_own_output_refused(self):
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation, review_output={"x": 1})
        fx.github = dataclasses.replace(fx.github, observation=obs)
        with self.assertRaises(ap.Refuse):
            fx.verify()

    def test_r6_p5_no_overwrite_of_original_observation(self):
        fx, rv, anchor = self.writer_pair()
        raw = dict(fx.github.observation)
        fx.verify()
        self.assertEqual(fx.github.observation, raw)

    # --- P4/B1/B4/Q11, lawful different observation with fixed old anchor --
    def test_r6_p4_anchor_shape_time_and_digest(self):
        fx, rv, anchor = self.writer_pair()
        for key, val, want in (
                ("source", "other", "review output anchor is not the trusted caller's sealed record"),
                ("env_key", "r9-j9", "review output anchor is not the trusted caller's sealed record"),
                ("review_output_digest", d("x"), "writer observation evidence digest conflicts with the external anchor"),
                ("observed_at", "bad", "expected fixed-format UTC")):
            with self.subTest(key=key):
                a = dict(anchor, **{key: val})
                self.bad_kw(fx, want, review_output_anchor=a)

    def test_r6_b1_b4_q11_controls(self):
        f = Fixture(phase="writer", writer_row=True)
        self.refuse_reason(
            f, "writer is missing the first successful review output")
        fx, rv, anchor = self.writer_pair()
        obs = dict(fx.github.observation, previous_digest=d("recomputed"))
        fx.github = dataclasses.replace(fx.github, observation=obs)
        refresh_obs(fx)
        self.refuse_reason(fx, "stage observation evidence is bound to another view")
        fx, rv, anchor = self.writer_pair()
        alt = Fixture()
        alt.now = T_REVIEW_VERDICT
        obs = dict(alt.github.observation, observed_at="20261220T100805Z")
        ev = dict(obs["evidence_package"], observed_at="20261220T100805Z")
        obs["evidence_package"] = ev
        obs["observation_digest"] = ap.observation_digest(ap._StageObservation(obs))
        alt.github = dataclasses.replace(alt.github, observation=obs)
        alt_rv = alt.verify()
        self.bad_kw(
            fx, "prior review output differs from the trusted caller's anchor",
            review_output=dataclasses.asdict(alt_rv))

    def test_r6_same_round_different_lawful_observation_fixed_old_anchor(self):
        """A lawful same-R/J review observation different from the sealed one."""
        fx, rv, anchor = self.writer_pair()
        alt = Fixture()
        alt.now = T_REVIEW_VERDICT
        o = dict(alt.github.observation, observed_at="20261220T100802Z")
        o["evidence_package"] = dict(o["evidence_package"],
                                     observed_at="20261220T100802Z")
        o["observation_digest"] = ap.observation_digest(ap._StageObservation(o))
        alt.github = dataclasses.replace(alt.github, observation=o)
        alt_rv = alt.verify()
        self.assertEqual(alt_rv.run_id, rv.run_id)
        self.assertEqual(alt_rv.attempt, rv.attempt)
        self.assertNotEqual(alt_rv.verdict_digest, rv.verdict_digest)
        self.bad_kw(
            fx, "prior review output differs from the trusted caller's anchor",
            review_output=dataclasses.asdict(alt_rv))

    def test_r6_full_chain_no_second_self_consistent_sample(self):
        fx, rv, anchor = self.writer_pair()
        frozen = fx.freeze_originals()
        wv = fx.verify()
        self.assertEqual(wv.review_output_digest, rv.verdict_digest)
        self.assertEqual(fx.freeze_originals(), frozen)
        self.assertEqual(ap.stable_verdict_bytes(dataclasses.asdict(rv)),
                         ap.stable_verdict_bytes(dataclasses.asdict(wv)))
        self.assertEqual(wv.scope, "necessary-condition-only")
        self.assertIn("write-attempt-once-lease", wv.requires)

    def test_r6_boundary_dag_keys_lease_cloud_not_proven(self):
        fx, rv, anchor = self.writer_pair()
        v = fx.verify()
        self.assertEqual(v.scope, "necessary-condition-only")
        self.assertFalse(hasattr(ap, "main"))
        self.assertFalse(hasattr(ap, "urllib_sender"))
        self.assertNotIn("enabled", ap.Policy.__dataclass_fields__)
        self.assertEqual(ap.stable_verdict_bytes(dataclasses.asdict(rv)),
                         ap.stable_verdict_bytes(dataclasses.asdict(v)))


class IntegrationTests(unittest.TestCase):
    """Offline regressions for the two reproduced timing contradictions."""

    def setUp(self):
        self._socket = socket.socket
        socket.socket = NetworkBlocked()

    def tearDown(self):
        socket.socket = self._socket

    def writer_pair(self):
        return writer_pair(self)

    def reseal_writer(self, fx, vo, anchor):
        fx.review_output = vo
        fx.review_output_anchor = anchor
        jobs = fx._job_rows("writer")
        hstage = ap.build_stage_digest(fx.early, fx.pending)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              hstage, jobs, fx.hproof)
        prev = ap.prior_review_observation_digest(
            dataclasses.replace(obs, review_output=vo,
                                review_output_anchor=anchor),
            fx.early, hstage)
        obs = dataclasses.replace(obs, previous_digest=prev)
        ev = dict(obs.evidence_package, previous_digest=prev)
        obs = dataclasses.replace(obs, evidence_package=ev)
        obs = dataclasses.replace(obs, observation_digest=ap.observation_digest(
            dataclasses.replace(obs, review_output=vo,
                                review_output_anchor=anchor)))
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        return fx

    def reseal_verdict(self, v, **kw):
        vo = dict(dataclasses.asdict(v), **kw)
        body = {k: x for k, x in vo.items() if k != "verdict_digest"}
        vo["verdict_digest"] = ap.canonical_hash(body)
        return vo

    def refuse_reason(self, fx, want, **kw):
        k = fx.kwargs()
        k.update(kw)
        with self.assertRaises(ap.Refuse) as cm:
            ap.verify_approval(**k)
        self.assertIn(want, str(cm.exception))
        return str(cm.exception)

    # --- contradiction 1: first verdict cannot precede the review proof ---
    def test_first_verdict_before_proof_with_resealed_pair_refused(self):
        """Single chain; extra assumption reseals ANOTHER original and anchor."""
        fx, rv, anchor = self.writer_pair()
        vo = self.reseal_verdict(rv, verified_at=T_FACTS)
        a = dict(anchor, review_output_digest=vo["verdict_digest"],
                 observed_at=T_REVIEW_VERDICT)
        self.reseal_writer(fx, vo, a)
        self.assertLess(vo["verified_at"], T_PROOF)
        self.assertEqual(vo["verdict_digest"], a["review_output_digest"])
        frozen = fx.freeze_originals()
        self.refuse_reason(fx, "first review verdict predates the review proof")
        self.assertEqual(fx.freeze_originals(), frozen)

    def test_fixed_anchor_only_replacement_refused_not_confused(self):
        fx, rv, anchor = self.writer_pair()
        vo = self.reseal_verdict(rv, note="pc26-v5 other " + d("n")[0:40])
        self.reseal_writer(fx, vo, anchor)
        self.refuse_reason(
            fx, "prior review output differs from the trusted caller's anchor")

    def test_first_verdict_at_proof_same_second_accepted(self):
        """Reasonable same-second lower bound: verdict == proof.observed_at."""
        fx, rv, anchor = self.writer_pair()
        vo = self.reseal_verdict(rv, verified_at=T_PROOF)
        a = dict(anchor, review_output_digest=vo["verdict_digest"],
                 observed_at=T_PROOF)
        self.reseal_writer(fx, vo, a)
        self.assertEqual(fx.verify().review_output_digest,
                         vo["verdict_digest"])

    def test_first_verdict_equal_anchor_same_second_accepted(self):
        """Reasonable same-second upper bound: verdict == anchor.observed_at."""
        fx, rv, anchor = self.writer_pair()
        a = dict(anchor, observed_at=T_REVIEW_VERDICT)
        k = fx.kwargs()
        k["review_output_anchor"] = a
        self.assertEqual(ap.verify_approval(**k).phase, "writer")
        self.assertTrue(fx.originals_unchanged())

    # --- contradiction 2: control-role chronology and job relations -----
    def test_control_role_positive_chronology(self):
        fx, rv, anchor = self.writer_pair()
        jobs = fx.github.jobs
        rev = next(j for j in jobs if j["name"] == POLICY.review_job_name)
        draft = next(j for j in jobs if j["name"] == "draft")
        run_obs = ap._api_utc(fx.github.observed_at, "github.observed_at",
                              ap._utc(fx.now, "now"))
        t_vo = ap._utc(rv.verified_at, "prior.verified_at")
        t_anchor = ap._utc(anchor["observed_at"], "anchor.observed_at")
        done = ap._api_utc(rev["completed_at"], "review.completed_at",
                           ap._utc(fx.now, "now"))
        start = ap._api_utc(rev["started_at"], "review.started_at",
                            ap._utc(fx.now, "now"))
        dstart = ap._api_utc(draft["started_at"], "draft.started_at",
                             ap._utc(fx.now, "now"))
        self.assertLessEqual(t_vo, done)
        self.assertLessEqual(done, run_obs)
        self.assertLessEqual(start, t_vo)
        self.assertLessEqual(dstart, t_anchor)
        self.assertGreaterEqual(dstart, done)
        self.assertGreaterEqual(dstart, t_vo)
        self.assertEqual(fx.verify().phase, "writer")
        self.assertTrue(fx.originals_unchanged())

    def test_first_verdict_after_review_job_completion_refused(self):
        """Single variable: review job completion one second before verdict."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1],
                 completed_at="2026-12-20T10:08:59Z")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.refuse_reason(
            fx, "first review verdict postdates the review job completion")

    def test_review_job_completion_after_run_observation_refused(self):
        """Single variable: completion later than the writer run observation."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1],
                 completed_at="2026-12-20T10:09:30Z")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.refuse_reason(
            fx, "review job completion postdates the writer run observation")

    def test_explicit_review_started_after_verdict_refused(self):
        """Explicit started_at must not conflict with the role window."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1], started_at="2026-12-20T10:09:20Z",
                 completed_at="2026-12-20T10:09:20Z")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        draft = dict(fx.github.jobs[2], started_at="2026-12-20T10:09:20Z")
        jobs = (fx.github.jobs[0], j, draft)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.refuse_reason(
            fx, "review job started after the first review verdict")

    def test_explicit_draft_start_before_review_completion_refused(self):
        """Writer role cannot start before the review role completed."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[2], started_at="2026-12-20T10:08:50Z")
        jobs = fx.github.jobs[:2] + (j,)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.refuse_reason(
            fx, "writer role started before the review job completed")

    def test_optional_started_at_absent_is_not_assumed(self):
        """No assumption that REST always returns uncommitted optional fields."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1], started_at=None)
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.assertEqual(fx.verify().phase, "writer")
        self.assertEqual(ap.stable_verdict_bytes(dataclasses.asdict(rv)),
                         ap.stable_verdict_bytes(dataclasses.asdict(fx.verify())))
        self.assertTrue(fx.originals_unchanged())

    def test_old_same_second_positive_inconsistent_is_refused(self):
        """The old same-second positive left earlier evidence in the past.

        It moved only the review job's start to 10:09:00 while the running
        review produced the appendix at 10:06 and the review observation was
        10:08; the new relation refuses that explicit start.
        """
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1],
                 started_at="2026-12-20T10:09:00Z",
                 completed_at="2026-12-20T10:09:00Z")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.assertGreater(j["started_at"].replace("-", "")
                           .replace(":", ""), T_PROOF)
        self.assertGreater(j["started_at"].replace("-", "")
                           .replace(":", ""), T_REVIEW_OBS)
        self.refuse_reason(
            fx, "review job started after the immutable review proof")

    def test_true_same_second_job_relations_accepted(self):
        """Proof follows (or shares) the job start; verdict, completion and
        draft start may all share one second; no start becomes strictly earlier.
        """
        fx, rv, anchor = self.writer_pair()
        # Appendix is produced while the review job runs: proof at the job's
        # start second.  Reseal the late appendix for this same chain only.
        rp = dict(fx.github.review_proof, observed_at=T_PROOF)
        body = {k: v for k, v in rp.items() if k != "review_result_digest"}
        body["stage_digest"] = ap.build_stage_digest(fx.early, fx.pending)
        body["prior_history_digest"] = fx.hprior
        fx.hproof = ap.canonical_hash(body)
        rp["review_result_digest"] = fx.hproof
        j = dict(fx.github.jobs[1],
                 started_at="2026-12-20T10:06:00Z",
                 completed_at="2026-12-20T10:09:00Z")
        draft = dict(fx.github.jobs[2], started_at="2026-12-20T10:09:00Z")
        jobs = (fx.github.jobs[0], j, draft)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        prev = ap.prior_review_observation_digest(
            dataclasses.replace(obs, review_output=fx.review_output,
                                review_output_anchor=fx.review_output_anchor),
            fx.early, ap.build_stage_digest(fx.early, fx.pending))
        obs = dataclasses.replace(obs, previous_digest=prev)
        obs = dataclasses.replace(
            obs, evidence_package=dict(obs.evidence_package,
                                       previous_digest=prev))
        obs = dataclasses.replace(obs, observation_digest=ap.observation_digest(
            dataclasses.replace(obs, review_output=fx.review_output,
                                review_output_anchor=fx.review_output_anchor)))
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        fx.github = dataclasses.replace(fx.github, review_proof=rp)
        self.assertEqual(rp["observed_at"], T_PROOF)
        self.assertEqual(j["started_at"], "2026-12-20T10:06:00Z")
        self.assertEqual(j["completed_at"], draft["started_at"])
        self.assertEqual(fx.verify().phase, "writer")
        self.assertTrue(fx.originals_unchanged())

    def test_explicit_review_start_after_proof_writer_refused(self):
        """Single variable: explicit started_at later than proof.observed_at."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1], started_at="2026-12-20T10:06:30Z")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.assertGreater(j["started_at"].replace("-", "")
                           .replace(":", ""), T_PROOF)
        self.refuse_reason(
            fx, "review job started after the immutable review proof")

    def test_explicit_review_start_after_proof_review_refused(self):
        """The same relation is checked in the review phase (running role)."""
        fx = Fixture()
        fx.now = T_REVIEW_VERDICT
        j = dict(fx.github.jobs[1], started_at="2026-12-20T10:06:30Z")
        jobs = (fx.github.jobs[0], j)
        obs = fx._observation("review", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="review", jobs=jobs,
                                   observation=obs)
        self.refuse_reason(
            fx, "review job started after the immutable review proof")

    def test_review_completion_after_observed_completion_refused(self):
        """obs bound the role as completed; completion cannot be later."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[1], completed_at="2026-12-20T10:09:24Z",
                 started_at="2026-12-20T10:06:00Z")
        jobs = (fx.github.jobs[0], j) + fx.github.jobs[2:]
        draft = dict(fx.github.jobs[2], started_at="2026-12-20T10:09:24Z")
        jobs = (fx.github.jobs[0], j, draft)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.assertGreater(j["completed_at"].replace("-", "")
                           .replace(":", ""), T_WRITER_OBS)
        self.assertLess(j["completed_at"].replace("-", "")
                        .replace(":", ""), T_WRITER_HISTORY)
        self.refuse_reason(
            fx, "review job completion postdates the observation that bound it")

    def test_draft_start_between_obs_and_get_refused(self):
        """obs already saw draft running; its start cannot wait for GET."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[2], started_at="2026-12-20T10:09:24Z")
        jobs = fx.github.jobs[:2] + (j,)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.assertGreater(j["started_at"].replace("-", "")
                           .replace(":", ""), T_WRITER_OBS)
        self.assertLess(j["started_at"].replace("-", "")
                        .replace(":", ""), T_WRITER_HISTORY)
        self.refuse_reason(
            fx, "writer role started after the observation that bound it")

    def test_default_start_when_optional_field_absent_still_lawful(self):
        """Absent started_at defaults to the observation bound, not a new rule."""
        fx, rv, anchor = self.writer_pair()
        j = dict(fx.github.jobs[2], started_at=None)
        jobs = fx.github.jobs[:2] + (j,)
        obs = fx._observation("writer", ap.challenge_digest(fx.early),
                              ap.build_stage_digest(fx.early, fx.pending),
                              jobs, fx.hproof)
        fx.github = fx.github_with(phase="writer", jobs=jobs,
                                   observation=obs)
        self.assertEqual(fx.verify().phase, "writer")
        self.assertTrue(fx.originals_unchanged())

    def test_stable_projection_anchor_and_early_originals_still_proved(self):
        """The new relations do not weaken the original r6 guarantees."""
        fx, rv, anchor = self.writer_pair()
        frozen = fx.freeze_originals()
        wv = fx.verify()
        self.assertEqual(set(ap.ALLOWED_STAGE_DIFF),
                         {"phase", "observation_digest",
                          "review_output_digest", "verdict_digest",
                          "verified_at"})
        self.assertEqual(ap.stable_verdict_bytes(dataclasses.asdict(rv)),
                         ap.stable_verdict_bytes(dataclasses.asdict(wv)))
        self.assertEqual(wv.review_output_digest, rv.verdict_digest)
        self.assertEqual(anchor["review_output_digest"], rv.verdict_digest)
        self.assertLess(rv.verified_at, wv.verified_at)
        self.assertEqual(fx.freeze_originals(), frozen)
        self.assertEqual(fx.verify().verdict_digest, wv.verdict_digest)
        self.assertEqual(wv.scope, "necessary-condition-only")
        self.assertIn("write-attempt-once-lease", wv.requires)


if __name__ == "__main__":
    unittest.main(verbosity=1)
