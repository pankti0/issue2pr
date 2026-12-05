from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import agents, sandbox
from app.config import settings
from app.github_client import GitHubClient
from app.models import PipelineRun, VerifierCheck


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _add_tokens(run: PipelineRun, tokens: int) -> None:
    run.tokens_used += tokens
    # Blended estimate for Gemini Flash Lite (~$0.15 / 1M tokens)
    run.estimated_cost_usd = round(run.tokens_used * 0.00000015, 5)


def evaluate_test_delta(
    baseline: sandbox.TestRunResult,
    after: sandbox.TestRunResult,
) -> tuple[bool, str]:
    """Compare test results before and after the patch to prevent regressions."""
    new_failures = sorted(after.failing_tests - baseline.failing_tests)
    fixed_tests = sorted(baseline.failing_tests - after.failing_tests)

    if new_failures:
        return False, f"Regression: new test failure(s): {', '.join(new_failures)}"
    if after.passed:
        return True, "All unit tests passed (0 failures)."
    if baseline.failing_tests and not new_failures:
        if fixed_tests:
            return (
                True,
                f"Fixed {len(fixed_tests)} baseline failure(s) ({', '.join(fixed_tests)}); "
                f"{len(after.failing_tests)} unrelated baseline failure(s) remain on main.",
            )
        return (
            True,
            f"0 new regressions ({len(after.failing_tests)} pre-existing baseline failure(s) on main).",
        )
    return False, f"Tests failed: {', '.join(sorted(after.failing_tests)) or 'unknown error'}"


class RunStore:
    """Thread-safe in-memory store with JSON file persistence for ephemeral Cloud Run."""

    def __init__(self, log_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, PipelineRun] = {}
        self._order: list[str] = []
        self._log_path = log_path or settings.RUN_LOG_PATH
        self._load()

    def _load(self) -> None:
        if not self._log_path.exists():
            return
        try:
            raw = json.loads(self._log_path.read_text(encoding="utf-8"))
            for item in raw:
                run = PipelineRun.model_validate(item)
                self._runs[run.run_id] = run
                self._order.append(run.run_id)
        except Exception:
            pass

    def save(self, run: PipelineRun) -> None:
        with self._lock:
            if run.run_id not in self._runs:
                self._order.insert(0, run.run_id)
            self._runs[run.run_id] = run
            self._persist()

    def _persist(self) -> None:
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            data = [self._runs[rid].model_dump() for rid in self._order]
            self._log_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def list_runs(self) -> list[PipelineRun]:
        with self._lock:
            return [self._runs[rid] for rid in self._order]

    def get_run(self, run_id: str) -> PipelineRun | None:
        with self._lock:
            return self._runs.get(run_id)

    def delete_run(self, run_id: str) -> bool:
        with self._lock:
            if run_id not in self._runs:
                return False
            del self._runs[run_id]
            self._order = [rid for rid in self._order if rid != run_id]
            self._persist()
            return True

    def clear(self) -> None:
        with self._lock:
            self._runs.clear()
            self._order.clear()
            self._persist()

    def metrics(self) -> dict[str, Any]:
        runs = self.list_runs()
        total = len(runs)
        prs_opened = sum(1 for r in runs if r.status == "pr_opened")
        escalated = sum(1 for r in runs if r.status == "escalated")
        errors = sum(1 for r in runs if r.status == "error")
        finished = [r for r in runs if r.status in ("pr_opened", "escalated", "error")]
        attempted = [r for r in runs if r.attempts > 0 and r.status != "running"]
        check_pass_rate = (
            round((prs_opened / len(attempted)) * 100, 1) if attempted else 0.0
        )
        avg_duration = (
            round(sum(r.duration_sec for r in finished) / len(finished), 1)
            if finished
            else 0.0
        )
        total_tokens = sum(r.tokens_used for r in runs)
        return {
            "total_runs": total,
            "prs_opened": prs_opened,
            "escalated": escalated,
            "errors": errors,
            "check_pass_rate": check_pass_rate,
            "avg_duration_sec": avg_duration,
            "total_tokens": total_tokens,
        }


store = RunStore()


def _set_stage(
    run: PipelineRun,
    name: str,
    status: str,
    summary: str = "",
    duration_ms: int = 0,
) -> None:
    run.current_stage = name
    for st in run.stages:
        if st.name == name:
            st.status = status  # type: ignore[assignment]
            if summary:
                st.summary = summary
            if duration_ms:
                st.duration_ms = duration_ms
    store.save(run)


def _log(run: PipelineRun, message: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    run.logs.append(f"[{ts}] {message}")
    store.save(run)


def _create_followup_issue(
    run: PipelineRun,
    gh: GitHubClient,
    title: str,
    body: str,
    source_stage: str,
    dry_run: bool = False,
) -> None:
    if dry_run:
        _log(run, f"[dry-run] Would file follow-up issue from {source_stage}: {title}")
        return
    try:
        full_body = (
            f"{body}\n\n---\n"
            f"*Auto-filed by Issue2PR (`{source_stage}`) while processing #{run.issue_number}.*"
        )
        created = gh.create_issue(title=title, body=full_body, labels=["auto-followup"])
        run.followup_issue_number = created["number"]
        run.followup_issue_url = created["html_url"]
        _log(run, f"Filed follow-up issue #{created['number']}: {created['html_url']}")
    except Exception as exc:
        _log(run, f"Warning: could not file follow-up issue: {exc}")


def _escalate(
    run: PipelineRun,
    gh: GitHubClient,
    stage_name: str,
    reason: str,
    t_start: float,
    dry_run: bool = False,
) -> PipelineRun:
    run.status = "escalated"
    run.escalation_reason = reason
    run.duration_sec = round(time.monotonic() - t_start, 2)
    run.finished_at = _now_iso()
    _set_stage(run, stage_name, "failed", summary=f"Escalated: {reason}")
    for st in run.stages:
        if st.status == "pending":
            st.status = "skipped"
    _log(run, f"ESCALATED at [{stage_name}]: {reason}")

    if not dry_run:
        try:
            followup_note = ""
            if run.followup_issue_number and run.followup_issue_url:
                followup_note = (
                    f"- **Suggested Sub-Issue:** #{run.followup_issue_number} "
                    f"({run.followup_issue_url})\n"
                )
            comment = (
                f"### Issue2PR Escalation\n\n"
                f"This issue was **not** automated and has been escalated for human review.\n\n"
                f"- **Stage:** `{stage_name}`\n"
                f"- **Reason:** {reason}\n"
                f"{followup_note}"
                f"- **Run ID:** `{run.run_id}`\n"
            )
            gh.comment_on_issue(run.issue_number, comment)
            _log(run, f"Posted escalation comment on GitHub issue #{run.issue_number}.")
        except Exception as exc:
            _log(run, f"Warning: could not post escalation comment to GitHub: {exc}")

    store.save(run)
    return run


def run_pipeline(
    issue_number: int,
    trigger: str = "manual",
    run_id: str | None = None,
    dry_run: bool = False,
) -> PipelineRun:
    """Execute the full Triage -> Implementer -> Verifier -> PR pipeline for an issue."""
    rid = run_id or uuid.uuid4().hex[:8]
    t_start = time.monotonic()
    gh = GitHubClient()

    run = PipelineRun(
        run_id=rid,
        issue_number=issue_number,
        issue_title=f"Issue #{issue_number}",
        trigger=trigger,  # type: ignore[arg-type]
        started_at=_now_iso(),
    )
    store.save(run)

    sandbox_dir: Path | None = None
    try:
        _log(run, f"Fetching issue #{issue_number} from {settings.GITHUB_REPO}...")
        issue = gh.get_issue(issue_number)
        existing_issues = gh.list_open_issues()
        run.issue_title = issue["title"]
        run.issue_url = issue["html_url"]
        store.save(run)

        existing_pr = gh.find_open_pr_for_issue(issue_number)
        if existing_pr:
            run.pr_number = existing_pr["number"]
            run.pr_url = existing_pr["html_url"]
            run.status = "escalated"
            run.escalation_reason = (
                f"Open PR #{existing_pr['number']} already exists for issue #{issue_number}."
            )
            run.duration_sec = round(time.monotonic() - t_start, 2)
            run.finished_at = _now_iso()
            _set_stage(run, "triage", "skipped", summary=run.escalation_reason)
            for st in run.stages:
                if st.status == "pending":
                    st.status = "skipped"
            _log(run, f"Skipped: {run.escalation_reason}")
            store.save(run)
            return run

        # ------------------------------------------------------------------
        # [1] TRIAGE
        # ------------------------------------------------------------------
        _set_stage(run, "triage", "running", "Classifying issue & checking safety...")
        _log(run, "[1] TRIAGE: Running Gemini triage agent...")
        t0 = time.monotonic()
        triage, tok = agents.triage_issue(issue, existing_issues)
        _add_tokens(run, tok)
        dt_ms = int((time.monotonic() - t0) * 1000)

        triage_summary = (
            f"{triage.classification.upper()} | Scope: {triage.scope} | "
            f"Risk: {triage.risk} | Decision: {triage.decision}"
        )
        _log(run, f"[1] TRIAGE result: {triage_summary} ({triage.reason})")

        if triage.decision == "ESCALATE" or triage.is_duplicate:
            reason = triage.reason
            if triage.is_duplicate and triage.duplicate_of:
                reason = f"Duplicate of #{triage.duplicate_of}: {reason}"
            if triage.suggested_sub_issue and not triage.is_duplicate:
                _create_followup_issue(
                    run,
                    gh,
                    triage.suggested_sub_issue.title,
                    triage.suggested_sub_issue.body,
                    "triage",
                    dry_run=dry_run,
                )
            return _escalate(run, gh, "triage", reason, t_start, dry_run=dry_run)

        _set_stage(run, "triage", "passed", summary=triage_summary, duration_ms=dt_ms)

        if run.tokens_used > settings.MAX_TOKEN_BUDGET:
            return _escalate(run, gh, "triage", "Token budget exceeded.", t_start)

        # ------------------------------------------------------------------
        # Clone Sandbox & Record Baseline Tests
        # ------------------------------------------------------------------
        branch_name = f"fix/issue-{issue_number}-{rid}"
        run.branch_name = branch_name
        _log(run, f"Cloning {settings.GITHUB_REPO} into sandbox branch {branch_name}...")
        sandbox_dir = sandbox.clone_sandbox(rid, branch_name)
        baseline_tests = sandbox.run_tests(sandbox_dir)
        _log(
            run,
            f"Baseline tests: {len(baseline_tests.failing_tests)} pre-existing failure(s).",
        )
        repo_files = sandbox.read_repo_context(sandbox_dir)

        # ------------------------------------------------------------------
        # [2] IMPLEMENTER <-> [3] VERIFIER RETRY LOOP
        # ------------------------------------------------------------------
        max_attempts = settings.MAX_RETRIES
        feedback_history: list[str] = []
        verified = False
        final_guardrails: sandbox.GuardrailCheckResult | None = None
        final_test_summary = ""
        final_lint_summary = ""
        final_followup = None

        for attempt in range(1, max_attempts + 1):
            run.attempts = attempt
            run.retries = attempt - 1
            sandbox.reset_working_tree(sandbox_dir)

            # [2] IMPLEMENTER
            _set_stage(
                run,
                "implementer",
                "running",
                f"Attempt {attempt}/{max_attempts}: generating patch...",
            )
            _log(run, f"[2] IMPLEMENTER (Attempt {attempt}/{max_attempts}): generating edits...")
            t_imp = time.monotonic()
            impl, tok = agents.implement_fix(issue, repo_files, feedback_history)
            _add_tokens(run, tok)
            imp_ms = int((time.monotonic() - t_imp) * 1000)

            touched = sandbox.apply_edits(sandbox_dir, impl.edits)
            _set_stage(
                run,
                "implementer",
                "passed",
                summary=f"Edited {', '.join(touched) or 'none'} ({impl.plan[:80]})",
                duration_ms=imp_ms,
            )
            _log(run, f"[2] IMPLEMENTER applied edits to: {', '.join(touched)}")

            if run.tokens_used > settings.MAX_TOKEN_BUDGET:
                return _escalate(run, gh, "verifier", "Token budget exceeded.", t_start)

            # [3] VERIFIER (deterministic + LLM judge)
            _set_stage(
                run,
                "verifier",
                "running",
                f"Attempt {attempt}/{max_attempts}: running tests, linter & judge...",
            )
            t_ver = time.monotonic()

            guard = sandbox.check_deterministic_guardrails(
                sandbox_dir,
                require_test_addition=(triage.classification == "feature"),
            )
            run.diff_preview = guard.diff_text[:4000]
            after_tests = sandbox.run_tests(sandbox_dir)
            test_ok, test_summary = evaluate_test_delta(baseline_tests, after_tests)
            lint_ok, lint_summary = sandbox.run_linter(sandbox_dir)

            run.test_summary = test_summary
            run.lint_summary = lint_summary
            _log(run, f"[3a] Tests: {test_summary}")
            _log(run, f"[3b] Lint: {'PASS' if lint_ok else 'FAIL'} - {lint_summary[:120]}")
            _log(
                run,
                f"[3c] Guardrails: {'PASS' if guard.passed else 'FAIL'} "
                f"({guard.diff_lines} lines, files: {', '.join(guard.changed_files)})",
            )

            rejection_reasons: list[str] = []
            if not guard.passed:
                rejection_reasons.extend(guard.reasons)
            if not test_ok:
                rejection_reasons.append(test_summary)
            if not lint_ok:
                rejection_reasons.append(f"Linter failed: {lint_summary[:300]}")

            # Only call LLM judge if deterministic checks passed (saves tokens & time)
            judge_ok: bool | None = None
            judge_detail = "Skipped (deterministic check failed)"
            if not rejection_reasons:
                judge, tok = agents.verify_diff_with_llm(
                    issue, guard.diff_text, test_summary, lint_summary
                )
                _add_tokens(run, tok)
                judge_ok = judge.passed
                run.confidence = judge.confidence
                judge_detail = f"confidence={judge.confidence}: {judge.feedback}"
                _log(
                    run,
                    f"[3d] LLM Judge: passed={judge.passed}, confidence={judge.confidence} ({judge.feedback})",
                )
                if not judge.passed:
                    rejection_reasons.append(f"LLM Judge rejected: {judge.feedback}")
                elif judge.follow_up_issue:
                    final_followup = judge.follow_up_issue

            run.verifier_checks = [
                VerifierCheck(label="Tests", passed=test_ok, detail=test_summary),
                VerifierCheck(
                    label="Ruff Lint",
                    passed=lint_ok,
                    detail="ruff passed" if lint_ok else lint_summary[:120],
                ),
                VerifierCheck(
                    label=f"Scope ({guard.diff_lines}/{settings.MAX_DIFF_LINES}L)",
                    passed=guard.passed,
                    detail="; ".join(guard.reasons) if guard.reasons else ", ".join(guard.changed_files),
                ),
                VerifierCheck(
                    label="LLM Judge",
                    passed=bool(judge_ok),
                    detail=judge_detail,
                ),
            ]

            ver_ms = int((time.monotonic() - t_ver) * 1000)

            if not rejection_reasons:
                verified = True
                final_guardrails = guard
                final_test_summary = test_summary
                final_lint_summary = "ruff: passed" if lint_ok else lint_summary
                summary_msg = f"Passed on attempt {attempt} ({guard.diff_lines} lines changed)"
                if feedback_history:
                    summary_msg = (
                        f"Attempt 1 rejected ({feedback_history[0][:60]}...) -> "
                        f"Passed on attempt {attempt} ({guard.diff_lines} lines)"
                    )
                _set_stage(
                    run,
                    "verifier",
                    "passed",
                    summary=summary_msg,
                    duration_ms=ver_ms,
                )
                break

            # Failed this attempt
            joined_reason = "; ".join(rejection_reasons)
            feedback_history.append(joined_reason)
            _set_stage(
                run,
                "verifier",
                "failed",
                summary=f"Attempt {attempt} rejected: {joined_reason[:120]}",
                duration_ms=ver_ms,
            )
            _log(run, f"[3] VERIFIER rejected attempt {attempt}: {joined_reason}")

        if not verified or final_guardrails is None:
            return _escalate(
                run,
                gh,
                "verifier",
                f"Failed verification after {max_attempts} attempts: {feedback_history[-1]}",
                t_start,
                dry_run=dry_run,
            )

        if final_followup is not None:
            _create_followup_issue(
                run,
                gh,
                final_followup.title,
                final_followup.body,
                "verifier",
                dry_run=dry_run,
            )

        # ------------------------------------------------------------------
        # [4] PR AGENT
        # ------------------------------------------------------------------
        _set_stage(run, "pr", "running", "Pushing branch & opening pull request...")
        _log(run, "[4] PR AGENT: Drafting PR description & pushing branch...")
        t_pr = time.monotonic()

        pr_draft, tok = agents.draft_pr(
            issue,
            final_guardrails.diff_text,
            final_test_summary,
            final_lint_summary,
            run.attempts,
        )
        _add_tokens(run, tok)

        if dry_run:
            run.status = "pr_opened"
            run.duration_sec = round(time.monotonic() - t_start, 2)
            run.finished_at = _now_iso()
            _set_stage(
                run,
                "pr",
                "passed",
                summary="[dry-run] Verified & ready to open PR",
                duration_ms=int((time.monotonic() - t_pr) * 1000),
            )
            _log(run, f"[4] DRY-RUN COMPLETE in {run.duration_sec}s")
            store.save(run)
            return run

        sandbox.commit_and_push(
            sandbox_dir,
            branch_name,
            f"Fix #{issue_number}: {pr_draft.title}",
        )
        default_branch = gh.get_default_branch()
        files_list = "\n".join(f"- `{f}`" for f in final_guardrails.changed_files)
        pr_body = (
            f"Closes #{issue_number}\n\n"
            f"### Summary\n{pr_draft.summary}\n\n"
            f"### Verification Results\n"
            f"- **Tests:** {final_test_summary}\n"
            f"- **Linter:** {final_lint_summary}\n"
            f"- **Diff Size:** {final_guardrails.diff_lines} changed lines (cap: {settings.MAX_DIFF_LINES})\n"
            f"- **Attempts:** {run.attempts}/{max_attempts}\n\n"
            f"### Files Touched\n{files_list}\n\n"
            f"### How to Review in 2 Minutes\n{pr_draft.how_to_review}\n\n"
            f"### Confidence Note\n{pr_draft.confidence_note}\n"
        )
        pr_info = gh.create_pull_request(
            title=pr_draft.title,
            body=pr_body,
            head=branch_name,
            base=default_branch,
        )
        pr_ms = int((time.monotonic() - t_pr) * 1000)

        run.pr_number = pr_info["number"]
        run.pr_url = pr_info["html_url"]
        run.status = "pr_opened"
        run.duration_sec = round(time.monotonic() - t_start, 2)
        run.finished_at = _now_iso()
        _set_stage(
            run,
            "pr",
            "passed",
            summary=f"Opened PR #{run.pr_number}",
            duration_ms=pr_ms,
        )
        _log(run, f"[4] PR OPENED: {run.pr_url} in {run.duration_sec}s")
        store.save(run)
        return run

    except Exception as exc:
        run.status = "error"
        run.escalation_reason = str(exc)
        run.duration_sec = round(time.monotonic() - t_start, 2)
        run.finished_at = _now_iso()
        _set_stage(run, run.current_stage, "failed", summary=f"Error: {exc}")
        _log(run, f"ERROR: {exc}")
        store.save(run)
        return run
    finally:
        sandbox.cleanup_sandbox(sandbox_dir)
