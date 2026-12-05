"""Zero-interaction CLI for Issue2PR.

Usage:
    python -m app.cli list
    python -m app.cli run 1 [--dry-run]
    python -m app.cli run-all [--dry-run]
"""

from __future__ import annotations

import argparse

from app.config import settings
from app.github_client import GitHubClient
from app.models import PipelineRun
from app.pipeline import run_pipeline


def _print_run_result(run: PipelineRun) -> None:
    print(f"\n=== Issue #{run.issue_number}: {run.issue_title} ===")
    for st in run.stages:
        icon = {"passed": "✓", "failed": "✕", "skipped": "–"}.get(st.status, "○")
        print(f"  [{icon}] {st.name.upper():<12} {st.summary or st.status}")
    if run.verifier_checks:
        checks = " | ".join(
            f"{'✓' if c.passed else '✕'} {c.label}" for c in run.verifier_checks
        )
        print(f"  Checks : {checks}")
    if run.pr_url:
        print(f"  PR     : {run.pr_url}")
    if run.escalation_reason:
        print(f"  Escalate: {run.escalation_reason}")
    if run.followup_issue_url:
        print(f"  FollowUp: {run.followup_issue_url}")
    print(
        f"  Stats  : status={run.status} | attempts={run.attempts} | "
        f"time={run.duration_sec}s | tokens={run.tokens_used}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="issue2pr",
        description="Issue2PR CLI — clear routine GitHub issues with Gemini + verification harness.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List open issues in the target repository.")

    p_run = sub.add_parser("run", help="Run the pipeline on a single issue.")
    p_run.add_argument("issue_number", type=int, help="GitHub issue number.")
    p_run.add_argument("--dry-run", action="store_true", help="Verify without pushing PRs.")

    p_all = sub.add_parser("run-all", help="Run the pipeline sequentially on all open issues.")
    p_all.add_argument("--dry-run", action="store_true", help="Verify without pushing PRs.")

    args = parser.parse_args()
    gh = GitHubClient()

    if args.command == "list":
        issues = gh.list_open_issues()
        print(f"Open issues in {settings.GITHUB_REPO} ({len(issues)}):")
        for i in issues:
            labels = ", ".join(i.get("labels", []))
            print(f"  #{i['number']:<3} {i['title']} [{labels}]")
        return

    if args.command == "run":
        run = run_pipeline(args.issue_number, trigger="manual", dry_run=args.dry_run)
        _print_run_result(run)
        return

    if args.command == "run-all":
        issues = gh.list_open_issues()
        targets = [
            i["number"] for i in issues if "auto-followup" not in i.get("labels", [])
        ]
        if not targets:
            print("No eligible open issues found.")
            return
        print(f"Running {len(targets)} issue(s) sequentially (dry_run={args.dry_run})...")
        runs = [run_pipeline(num, trigger="manual", dry_run=args.dry_run) for num in targets]
        for r in runs:
            _print_run_result(r)
        prs = sum(1 for r in runs if r.status == "pr_opened")
        esc = sum(1 for r in runs if r.status == "escalated")
        print(f"\nDone: {prs} PRs opened/verified, {esc} escalated, {len(runs)} total.")


if __name__ == "__main__":
    main()
