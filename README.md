# Issue2PR — Trustworthy Gemini Issue-to-PR Pipeline

An autonomous GitHub issue-to-PR pipeline powered by **Gemini 3.5 Flash Lite** on **Google Cloud Run**, built around strict **harness engineering** and human-in-the-loop escalation.

> **Core Principle:** *Trust is the product.* An LLM can write patches quickly, so the deterministic verifier, safety guardrails, and escalation path matter more than the implementer.

---

## System Architecture

```mermaid
flowchart TD
    T1["GitHub Webhook (issues: opened)"] --> API["FastAPI Service on Cloud Run (app/main.py)"]
    T2["Dashboard UI (Run / Run All)"] --> API
    T3["Zero-Interaction CLI (app/cli.py)"] --> ORCH["Pipeline Orchestrator (app/pipeline.py)"]
    API --> ORCH

    ORCH --> S1["1. Triage Agent (Gemini 3.5 Flash Lite)"]
    S1 -- "ESCALATE (ambiguous, auth/security, large, duplicate)" --> ESC["Post Escalation Comment on GitHub"]
    S1 -- "Compound issue?" --> SUB["Auto-file S-sized Sub-Issue (label: auto-followup)"]
    S1 -- "AUTOMATE (S/M scope, low/medium risk)" --> SBX["Isolated Sandbox (git clone in /tmp)"]

    SBX --> BASE["Record Baseline Failing Tests on main"]
    BASE --> S2["2. Implementer Agent (Full-File Edits)"]
    S2 --> S3["3. Verifier Harness (Tests + Lint + Guardrails + Judge)"]
    S3 -- "Fail (Attempt 1) -> Feed Exact Errors Back" --> S2
    S3 -- "Fail (Attempt 2)" --> ESC
    S3 -- "Pass" --> S4["4. PR Agent (Push Branch + Open PR)"]
    S4 --> GH["GitHub PR (Summary + Verification + 2-Min Review Guide)"]
    S3 -- "Out-of-scope bug spotted" --> SUB

    ORCH --> LOG["Run Store + JSON Export (/tmp/issue2pr_runs.json)"]
    LOG --> UI["Live Dashboard (Metrics + 4-Stage Stepper + Check Strip)"]
```

---

## Harness Engineering & Guardrails

```mermaid
flowchart LR
    PATCH["Implementer File Edits"] --> G1["Path Allowlist (splitbill/, tests/, static/)"]
    G1 --> G2["Max Diff Size (<= 60 lines)"]
    G2 --> G3["No Deleted/Weakened Tests"]
    G3 --> G4["Secret Regex Scanner"]
    G4 --> G5["Feature Rule (Must Add Unit Test)"]
    G5 --> T["Baseline-Aware Test Delta (unittest)"]
    T --> L["Ruff Linter"]
    L -- "Deterministic Check Fails" --> RETRY["Retry with Exact Error Feedback (Max 2 Attempts)"]
    L -- "All Deterministic Checks Pass" --> J["Independent Gemini Verifier Judge"]
    J -- "Rejected" --> RETRY
    J -- "Approved" --> PR["Open PR"]
```

- **Structured JSON Outputs:** Every agent (`triage_issue`, `implement_fix`, `verify_diff_with_llm`, `draft_pr`) uses Gemini `response_schema` with Pydantic validation.
- **Pre-Action Safety Gate:** Triage escalates ambiguous, duplicate, large (`L`), or auth/security/payment issues before any code is touched. `find_open_pr_for_issue()` blocks duplicate PRs, and the `auto-followup` label prevents infinite webhook/batch loops.
- **Deterministic Checks First:** Path allowlist (`splitbill/`, `tests/`, `static/`), `60`-line diff cap, secret pattern scan, no deleted `def test_` or `assert` lines, `ruff` lint, and mandatory unit tests for `feature` issues all run before invoking the LLM Judge.
- **Baseline-Aware Test Delta:** Captures failing tests on `main` before the patch and rejects any **new** regression without falsely rejecting unrelated pre-existing failures.
- **Bounded Self-Healing:** Feeds exact failure reasons back to the Implementer (max `2` attempts, `120,000` token budget) before escalating to a human on GitHub.

---

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill in GEMINI_API_KEY, GITHUB_TOKEN, GITHUB_REPO in .env
uvicorn app.main:app --reload --port 8080
```

Open `http://localhost:8080`.

---

## CLI Mode (Zero-Interaction)

```bash
.venv/bin/python -m app.cli list
.venv/bin/python -m app.cli run 1 --dry-run
.venv/bin/python -m app.cli run-all
```

---

## Testing & Offline Eval Harness

```bash
# Run deterministic guardrail unit tests + linter
.venv/bin/python -m unittest discover -s tests -t .
.venv/bin/python -m ruff check app tests scripts

# Run dry-run benchmark across open issues (no PRs or comments posted)
.venv/bin/python -m scripts.eval_harness
```

---

## Cloud Run Deployment

```bash
gcloud run deploy issue2pr --source . --region asia-southeast1 --allow-unauthenticated \
  --no-cpu-throttling --timeout=300 --memory=1Gi \
  --set-env-vars="GEMINI_API_KEY=...,GITHUB_TOKEN=...,GITHUB_REPO=pankti0/splitbill-demo"
```
