from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


class Settings:
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "")
    GITHUB_REPO: str = os.getenv("GITHUB_REPO", "pankti0/splitbill-demo")
    GITHUB_WEBHOOK_SECRET: str = os.getenv("GITHUB_WEBHOOK_SECRET", "")

    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    GEMINI_JUDGE_MODEL: str = os.getenv("GEMINI_JUDGE_MODEL", "gemini-3.5-flash-lite")

    # Guardrails
    ALLOWED_PATH_PREFIXES: tuple[str, ...] = tuple(
        p.strip()
        for p in os.getenv("ALLOWED_PATH_PREFIXES", "splitbill/,tests/,static/").split(",")
        if p.strip()
    )
    MAX_DIFF_LINES: int = int(os.getenv("MAX_DIFF_LINES", "60"))
    MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "2"))
    MAX_TOKEN_BUDGET: int = int(os.getenv("MAX_TOKEN_BUDGET", "120000"))
    SUBPROCESS_TIMEOUT_SEC: int = int(os.getenv("SUBPROCESS_TIMEOUT_SEC", "30"))

    # Persistence (ephemeral-safe JSON log in /tmp or local data dir)
    RUN_LOG_PATH: Path = Path(os.getenv("RUN_LOG_PATH", "/tmp/issue2pr_runs.json"))


settings = Settings()
