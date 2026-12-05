# Issue2PR — Trustworthy Gemini Issue-to-PR Pipeline

An automated GitHub issue-to-PR pipeline powered by **Gemini 2.5 Flash** with strict verification guardrails and human-in-the-loop escalation.

## Architecture

1. **[1] Triage Agent**: Classifies issue (`bug`/`feature`/`other`), checks duplicates, estimates scope/risk, and decides `AUTOMATE` vs `ESCALATE` (escalates ambiguous, auth/security/payment, or large issues).
2. **[2] Implementer Agent**: Reads the repo in an isolated temp git clone and writes minimal, scoped edits.
3. **[3] Verifier (Deterministic + LLM Judge)**:
   - Runs `unittest` suite and compares against baseline failures (zero regressions allowed).
   - Runs `ruff` linter.
   - Enforces path allowlist (`splitbill/`, `tests/`, `static/`), max diff size (`60` lines), no deleted/weakened tests, and no secrets.
   - Runs an independent Gemini Judge to confirm the diff addresses the issue and nothing else.
   - Rejects and feeds actionable errors back to the Implementer (max 2 attempts before escalating).
4. **[4] PR Agent**: Pushes the branch and opens a PR with plain-language summary, verification results, files touched, 2-minute review checklist, and confidence note.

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

## Cloud Run Deployment

```bash
gcloud run deploy issue2pr --source . --region asia-southeast1 --allow-unauthenticated \
  --no-cpu-throttling --timeout=300 \
  --set-env-vars="GEMINI_API_KEY=...,GITHUB_TOKEN=...,GITHUB_REPO=pankti0/splitbill-demo"
```
