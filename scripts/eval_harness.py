"""Dry-run evaluation harness for Issue2PR.

Runs the full Triage -> Implementer -> Verifier pipeline in dry-run mode
(no branches pushed, no PRs or comments posted on GitHub) across open issues
and prints a scorecard for harness tuning.

Usage:
    .venv/bin/python -m scripts.eval_harness
    .venv/bin/python -m scripts.eval_harness --issues 1 2 5
"""

from __future__ import annotations

import argparse

from app.github_client import GitHubClient
from app.pipeline import run_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Issue2PR dry-run eval harness.")
    parser.add_argument(
        "--issues",
        type=int,
        nargs="*",
        help="Optional list of issue numbers. Defaults to all open non-followup issues.",
    )
    args = parser.parse_args()

    gh = GitHubClient()
    if args.issues:
        issue_numbers = args.issues
    else:
        issues = gh.list_open_issues()
        issue_numbers = [
            i["number"]
            for i in issues
            if "auto-followup" not in i.get("labels", [])
        ]

    if not issue_numbers:
        print("No issues found to evaluate.")
        return

    print(f"Evaluating {len(issue_numbers)} issue(s) in DRY-RUN mode...\n")
    results = []
    for num in issue_numbers:
        run = run_pipeline(num, trigger="manual", dry_run=True)
        results.append(run)
        print(
            f"#{run.issue_number:<3} | {run.status:<10} | "
            f"attempts={run.attempts} retries={run.retries} | "
            f"{run.duration_sec:>5.1f}s | {run.tokens_used:>6} tok | "
            f"{run.issue_title[:42]}"
        )
        if run.escalation_reason:
            print(f"     -> Escalation: {run.escalation_reason[:90]}")

    total = len(results)
    passed = sum(1 for r in results if r.status == "pr_opened")
    escalated = sum(1 for r in results if r.status == "escalated")
    errors = sum(1 for r in results if r.status == "error")
    recovered = sum(1 for r in results if r.status == "pr_opened" and r.retries > 0)
    avg_sec = round(sum(r.duration_sec for r in results) / total, 1)
    total_tok = sum(r.tokens_used for r in results)

    print("\n--- HARNESS SCORECARD ---")
    print(f"Total Evaluated : {total}")
    print(f"Verified (PR)   : {passed}")
    print(f"Escalated       : {escalated}")
    print(f"Errors          : {errors}")
    print(f"Retry Recoveries: {recovered}")
    print(f"Avg Duration    : {avg_sec}s")
    print(f"Total Tokens    : {total_tok}")


if __name__ == "__main__":
    main()
