from __future__ import annotations

import json
from typing import Any, Type, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.config import settings
from app.models import (
    ImplementerResult,
    PRDraftResult,
    TriageResult,
    VerifierJudgeResult,
)

T = TypeVar("T", bound=BaseModel)


def _get_client() -> genai.Client:
    if not settings.GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY is not configured.")
    return genai.Client(api_key=settings.GEMINI_API_KEY)


def _call_structured(
    prompt: str,
    schema: Type[T],
    model: str | None = None,
    temperature: float = 0.1,
) -> tuple[T, int]:
    client = _get_client()
    resp = client.models.generate_content(
        model=model or settings.GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            temperature=temperature,
        ),
    )
    tokens = 0
    if getattr(resp, "usage_metadata", None) is not None:
        tokens = getattr(resp.usage_metadata, "total_token_count", 0) or 0
    if not resp.text:
        raise RuntimeError("Gemini returned an empty response.")
    parsed = schema.model_validate_json(resp.text)
    return parsed, tokens


def triage_issue(
    issue: dict[str, Any],
    existing_issues: list[dict[str, Any]],
) -> tuple[TriageResult, int]:
    """[1] TRIAGE agent: classify, check duplicates, estimate scope/risk, decide AUTOMATE vs ESCALATE."""
    others = [
        {"number": i["number"], "title": i["title"], "labels": i["labels"]}
        for i in existing_issues
        if i["number"] != issue["number"]
    ]
    prompt = f"""You are the Triage Agent for an automated issue-to-PR pipeline.
Your job is to protect the repository: only approve issues that are clear, small/medium, low-risk, and safe to automate.

TARGET ISSUE:
Number: #{issue["number"]}
Title: {issue["title"]}
Labels: {issue.get("labels", [])}
Body:
{issue.get("body", "")}

OTHER OPEN ISSUES (for duplicate check):
{json.dumps(others, indent=2)}

RULES FOR DECISION:
1. ESCALATE if the issue is ambiguous, subjective, or lacks clear reproducible acceptance criteria (e.g. "make it look more modern").
2. ESCALATE if it involves authentication, user accounts, login, passwords, security, permissions, payments/billing persistence, or database setup.
3. ESCALATE if scope is L (large multi-system refactor) or risk is high.
4. ESCALATE if it is a duplicate of another open issue.
5. AUTOMATE only if it is a concrete, well-scoped bug fix or small feature (scope S or M, risk low/medium).
6. If you ESCALATE because an issue is too large or bundles multiple independent changes, you may optionally populate `suggested_sub_issue` with ONE safe, concrete, S-sized sub-issue that could be automated separately. Leave `suggested_sub_issue` null for ambiguous, security/auth, or duplicate issues.

Return your structured triage decision."""
    return _call_structured(prompt, TriageResult)


def implement_fix(
    issue: dict[str, Any],
    repo_files: dict[str, str],
    feedback_history: list[str],
) -> tuple[ImplementerResult, int]:
    """[2] IMPLEMENTER agent: read repo files and produce complete updated file contents."""
    files_block = "\n\n".join(
        f"=== FILE: {path} ===\n{content}"
        for path, content in repo_files.items()
    )
    feedback_block = ""
    if feedback_history:
        joined = "\n- ".join(feedback_history)
        feedback_block = f"\nPREVIOUS ATTEMPT WAS REJECTED BY VERIFIER. FIX THESE ISSUES:\n- {joined}\n"

    prompt = f"""You are the Implementer Agent. Write a clean, minimal code change to resolve the GitHub issue below.

ISSUE #{issue["number"]}: {issue["title"]}
{issue.get("body", "")}
{feedback_block}
STRICT GUARDRAILS:
- Only edit or create files under: {", ".join(settings.ALLOWED_PATH_PREFIXES)}
- Keep the total diff small (strictly under {settings.MAX_DIFF_LINES} changed lines).
- Do NOT delete or weaken any existing tests. Adding a focused unit test is encouraged if no test covers your change yet.
- Make sure code passes `ruff` linting (clean imports, no unused variables, standard Python formatting).
- Return the COMPLETE updated file content for each file you modify. Do not return partial snippets.

REPOSITORY FILES:
{files_block}"""
    return _call_structured(prompt, ImplementerResult)


def verify_diff_with_llm(
    issue: dict[str, Any],
    diff_text: str,
    test_summary: str,
    lint_summary: str,
) -> tuple[VerifierJudgeResult, int]:
    """[3d] VERIFIER Judge: check that the diff addresses the issue and nothing else."""
    prompt = f"""You are the independent Verifier Judge. Review this diff critically.

ISSUE #{issue["number"]}: {issue["title"]}
{issue.get("body", "")}

TEST RUN SUMMARY:
{test_summary}

LINT SUMMARY:
{lint_summary}

GIT DIFF:
```diff
{diff_text}
```

Evaluate strictly:
1. Does the diff actually solve the issue described?
2. Does it stay strictly within the scope of the issue (no unrelated edits, no leftover debug code, no weakened tests)?
3. If anything is wrong or incomplete, set passed=false and give specific actionable feedback for the implementer.
4. Optionally, if the diff passes but you noticed a separate out-of-scope bug or edge case worth tracking later, populate `follow_up_issue` (otherwise leave it null)."""
    return _call_structured(
        prompt,
        VerifierJudgeResult,
        model=settings.GEMINI_JUDGE_MODEL,
    )


def draft_pr(
    issue: dict[str, Any],
    diff_text: str,
    test_summary: str,
    lint_summary: str,
    attempts: int,
) -> tuple[PRDraftResult, int]:
    """[4] PR Agent: write a clear, trustworthy PR title, summary, 2-min review guide, and confidence note."""
    prompt = f"""You are the PR Agent. Write a concise, trustworthy pull request description for a human reviewer.

ISSUE #{issue["number"]}: {issue["title"]}
{issue.get("body", "")}

VERIFICATION CONTEXT:
- Attempts taken: {attempts}
- Tests: {test_summary}
- Linter: {lint_summary}

GIT DIFF:
```diff
{diff_text}
```

Requirements:
- `title`: concise PR title (e.g. "Fix tip calculation percentage (#1)").
- `summary`: plain-language explanation of the root cause and the fix.
- `how_to_review`: 2-3 short bullet points for reviewing this PR in under 2 minutes.
- `confidence_note`: honest statement of what was verified (tests, lint, diff scope) and what was not verified (e.g. live HTTP server manual click-through if applicable)."""
    return _call_structured(prompt, PRDraftResult)
