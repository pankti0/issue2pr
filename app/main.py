from __future__ import annotations

import hashlib
import hmac
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.github_client import GitHubClient
from app.pipeline import run_pipeline, store

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Issue2PR Agent Pipeline", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _launch_async(issue_number: int, trigger: str) -> str:
    run_id = uuid.uuid4().hex[:8]
    thread = threading.Thread(
        target=run_pipeline,
        args=(issue_number, trigger, run_id),
        daemon=True,
    )
    thread.start()
    return run_id


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "repo": settings.GITHUB_REPO}


@app.get("/api/issues")
def list_issues() -> dict[str, Any]:
    try:
        gh = GitHubClient()
        issues = gh.list_open_issues()
        return {"repo": settings.GITHUB_REPO, "issues": issues}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub API error: {exc}") from exc


@app.post("/api/run/{issue_number}")
def trigger_run(issue_number: int) -> dict[str, Any]:
    run_id = _launch_async(issue_number, trigger="manual")
    return {"run_id": run_id, "issue_number": issue_number, "status": "started"}


def _run_batch_sequentially(issue_numbers: list[int]) -> None:
    for num in issue_numbers:
        run_pipeline(num, trigger="manual")


@app.post("/api/run-all")
def trigger_run_all() -> dict[str, Any]:
    try:
        gh = GitHubClient()
        issues = gh.list_open_issues()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub API error: {exc}") from exc

    running_nums = {
        r.issue_number for r in store.list_runs() if r.status == "running"
    }
    queued = [
        i["number"]
        for i in issues
        if "auto-followup" not in i.get("labels", []) and i["number"] not in running_nums
    ]
    if queued:
        thread = threading.Thread(
            target=_run_batch_sequentially,
            args=(queued,),
            daemon=True,
        )
        thread.start()
    return {"queued_issues": queued, "count": len(queued)}


@app.get("/api/runs")
def list_runs() -> dict[str, Any]:
    return {
        "metrics": store.metrics(),
        "runs": [r.model_dump() for r in store.list_runs()],
    }


@app.get("/api/runs/export")
def export_runs() -> JSONResponse:
    return JSONResponse(
        content={
            "repo": settings.GITHUB_REPO,
            "metrics": store.metrics(),
            "runs": [r.model_dump() for r in store.list_runs()],
        }
    )


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return run.model_dump()


@app.delete("/api/runs")
def clear_runs() -> dict[str, str]:
    store.clear()
    return {"status": "cleared"}


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str) -> dict[str, str]:
    if not store.delete_run(run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    return {"status": "deleted", "run_id": run_id}


@app.post("/webhook")
async def github_webhook(request: Request) -> dict[str, Any]:
    body = await request.body()
    if settings.GITHUB_WEBHOOK_SECRET:
        sig = request.headers.get("X-Hub-Signature-256", "")
        expected = "sha256=" + hmac.new(
            settings.GITHUB_WEBHOOK_SECRET.encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")

    event = request.headers.get("X-GitHub-Event", "")
    payload = await request.json()
    if event == "issues" and payload.get("action") == "opened":
        issue = payload["issue"]
        labels = [lbl.get("name", "") for lbl in issue.get("labels", [])]
        if "auto-followup" in labels:
            return {"accepted": False, "ignored_reason": "auto-followup label"}
        issue_number = issue["number"]
        run_id = _launch_async(issue_number, trigger="webhook")
        return {"accepted": True, "run_id": run_id, "issue_number": issue_number}

    return {"accepted": False, "ignored_event": event}
