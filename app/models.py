from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Gemini Structured Output Schemas
# ---------------------------------------------------------------------------


class SuggestedIssue(BaseModel):
    title: str = Field(description="Concise title for the scoped follow-up or sub-issue.")
    body: str = Field(description="Clear description and acceptance criteria.")


class TriageResult(BaseModel):
    classification: Literal["bug", "feature", "other"]
    scope: Literal["S", "M", "L"]
    risk: Literal["low", "medium", "high"]
    is_duplicate: bool
    duplicate_of: Optional[int] = None
    decision: Literal["AUTOMATE", "ESCALATE"]
    reason: str = Field(description="Clear, concise explanation for the decision.")
    expected_files: list[str] = Field(
        default_factory=list,
        description="Relative paths likely needing edits, e.g. splitbill/core.py",
    )
    suggested_sub_issue: Optional[SuggestedIssue] = Field(
        default=None,
        description="If ESCALATE due to large/compound scope, optionally propose one safe S-sized sub-issue.",
    )


class FileEdit(BaseModel):
    path: str = Field(description="Relative path in the repository, e.g. splitbill/core.py")
    content: str = Field(description="Complete updated file content.")


class ImplementerResult(BaseModel):
    plan: str = Field(description="Brief explanation of the fix being applied.")
    edits: list[FileEdit] = Field(description="List of files to create or update.")


class VerifierJudgeResult(BaseModel):
    addresses_issue: bool
    in_scope_only: bool
    confidence: Literal["high", "medium", "low"]
    passed: bool
    feedback: str = Field(
        description="Specific actionable feedback if rejected, or brief approval note."
    )
    follow_up_issue: Optional[SuggestedIssue] = Field(
        default=None,
        description="Optional out-of-scope bug or follow-up noticed during review (do not block PR for it).",
    )


class PRDraftResult(BaseModel):
    title: str
    summary: str = Field(description="Plain-language summary of what changed and why.")
    how_to_review: str = Field(description="2-minute review checklist for a human reviewer.")
    confidence_note: str = Field(
        description="Honest note on confidence level, what was verified, and any caveats."
    )


# ---------------------------------------------------------------------------
# Pipeline Run & Dashboard State
# ---------------------------------------------------------------------------


class VerifierCheck(BaseModel):
    label: str
    passed: bool
    detail: str = ""


class StageInfo(BaseModel):
    name: Literal["triage", "implementer", "verifier", "pr"]
    status: Literal["pending", "running", "passed", "failed", "skipped"] = "pending"
    summary: str = ""
    duration_ms: int = 0


class PipelineRun(BaseModel):
    run_id: str
    issue_number: int
    issue_title: str
    issue_url: str = ""
    trigger: Literal["manual", "webhook"] = "manual"
    status: Literal["running", "pr_opened", "escalated", "error"] = "running"
    current_stage: str = "triage"
    stages: list[StageInfo] = Field(
        default_factory=lambda: [
            StageInfo(name="triage"),
            StageInfo(name="implementer"),
            StageInfo(name="verifier"),
            StageInfo(name="pr"),
        ]
    )
    attempts: int = 0
    retries: int = 0
    tokens_used: int = 0
    estimated_cost_usd: float = 0.0
    confidence: Optional[str] = None
    duration_sec: float = 0.0
    pr_url: Optional[str] = None
    pr_number: Optional[int] = None
    followup_issue_url: Optional[str] = None
    followup_issue_number: Optional[int] = None
    branch_name: Optional[str] = None
    escalation_reason: Optional[str] = None
    diff_preview: str = ""
    test_summary: str = ""
    lint_summary: str = ""
    verifier_checks: list[VerifierCheck] = Field(default_factory=list)
    logs: list[str] = Field(default_factory=list)
    started_at: str = ""
    finished_at: Optional[str] = None
