from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.config import settings
from app.models import FileEdit

SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"github_pat_[0-9A-Za-z_]{20,}"),
    re.compile(r"ghp_[0-9A-Za-z]{20,}"),
    re.compile(r"sk-[0-9A-Za-z]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]

UNITTEST_FAIL_RE = re.compile(r"^(?:FAIL|ERROR): (\S+ \([^)]+\))", re.MULTILINE)


@dataclass
class TestRunResult:
    passed: bool
    failing_tests: set[str]
    output: str


@dataclass
class GuardrailCheckResult:
    passed: bool
    reasons: list[str]
    changed_files: list[str]
    diff_lines: int
    diff_text: str


def _redact(text: str, token: str) -> str:
    if token:
        return text.replace(token, "***")
    return text


def _run_cmd(
    cmd: list[str],
    cwd: Path,
    timeout: int | None = None,
    token_to_redact: str = "",
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout or settings.SUBPROCESS_TIMEOUT_SEC,
        env=env,
    )
    proc.stdout = _redact(proc.stdout, token_to_redact)
    proc.stderr = _redact(proc.stderr, token_to_redact)
    return proc


def clone_sandbox(run_id: str, branch_name: str) -> Path:
    """Clone the target repo into a fresh temporary directory and checkout a new branch."""
    token = settings.GITHUB_TOKEN
    repo = settings.GITHUB_REPO
    if not token or not repo:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPO must be configured.")

    clone_url = f"https://x-access-token:{token}@github.com/{repo}.git"
    sandbox_dir = Path(tempfile.mkdtemp(prefix=f"issue2pr_{run_id}_"))

    proc = _run_cmd(
        ["git", "clone", "--depth", "1", clone_url, str(sandbox_dir)],
        cwd=sandbox_dir.parent,
        timeout=45,
        token_to_redact=token,
    )
    if proc.returncode != 0:
        shutil.rmtree(sandbox_dir, ignore_errors=True)
        raise RuntimeError(f"git clone failed: {proc.stderr.strip()}")

    _run_cmd(["git", "config", "user.name", "issue2pr-bot"], cwd=sandbox_dir)
    _run_cmd(["git", "config", "user.email", "issue2pr-bot@users.noreply.github.com"], cwd=sandbox_dir)
    proc_br = _run_cmd(["git", "checkout", "-b", branch_name], cwd=sandbox_dir)
    if proc_br.returncode != 0:
        shutil.rmtree(sandbox_dir, ignore_errors=True)
        raise RuntimeError(f"git checkout -b failed: {proc_br.stderr.strip()}")

    return sandbox_dir


def read_repo_context(repo_dir: Path, max_file_bytes: int = 40_000) -> dict[str, str]:
    """Read editable and reference text files from the repo for the Implementer agent."""
    files: dict[str, str] = {}
    for path in sorted(repo_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(repo_dir).as_posix()
        if rel.startswith(".git/") or "__pycache__" in rel or rel.endswith(".pyc"):
            continue
        if path.stat().st_size > max_file_bytes:
            continue
        try:
            files[rel] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return files


def apply_edits(repo_dir: Path, edits: Iterable[FileEdit]) -> list[str]:
    """Write FileEdit entries safely inside repo_dir. Returns list of touched relative paths."""
    touched: list[str] = []
    root = repo_dir.resolve()
    for edit in edits:
        rel_path = edit.path.lstrip("/")
        target = (root / rel_path).resolve()
        if not str(target).startswith(str(root) + os.sep):
            raise ValueError(f"Unsafe path outside repository: {edit.path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit.content, encoding="utf-8")
        touched.append(rel_path)
    return touched


def reset_working_tree(repo_dir: Path) -> None:
    """Reset any uncommitted changes before a retry."""
    _run_cmd(["git", "reset", "--hard", "HEAD"], cwd=repo_dir)
    _run_cmd(["git", "clean", "-fd"], cwd=repo_dir)


def run_tests(repo_dir: Path) -> TestRunResult:
    """Run Python unittest suite with a hard timeout."""
    proc = _run_cmd(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        cwd=repo_dir,
    )
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    failing = set(UNITTEST_FAIL_RE.findall(combined))
    return TestRunResult(
        passed=(proc.returncode == 0 and len(failing) == 0),
        failing_tests=failing,
        output=combined,
    )


def run_linter(repo_dir: Path) -> tuple[bool, str]:
    """Run ruff linter on the repo. Returns (passed, output)."""
    targets = [d for d in ("splitbill", "tests") if (repo_dir / d).exists()]
    if not targets:
        targets = ["."]
    proc = _run_cmd([sys.executable, "-m", "ruff", "check", *targets], cwd=repo_dir)
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return (proc.returncode == 0, output or "All checks passed!")


def check_deterministic_guardrails(
    repo_dir: Path,
    allowed_prefixes: tuple[str, ...] | None = None,
    max_diff_lines: int | None = None,
    require_test_addition: bool = False,
) -> GuardrailCheckResult:
    """Enforce allowlist, max diff size, no test deletions, and no secrets."""
    prefixes = allowed_prefixes or settings.ALLOWED_PATH_PREFIXES
    limit = max_diff_lines if max_diff_lines is not None else settings.MAX_DIFF_LINES

    # Stage untracked files with intent-to-add so git diff includes them cleanly
    _run_cmd(["git", "add", "-N", "."], cwd=repo_dir)

    names_proc = _run_cmd(["git", "diff", "--name-only"], cwd=repo_dir)
    changed_files = [f.strip() for f in names_proc.stdout.splitlines() if f.strip()]

    numstat_proc = _run_cmd(["git", "diff", "--numstat"], cwd=repo_dir)
    diff_lines = 0
    for line in numstat_proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            added = int(parts[0]) if parts[0].isdigit() else 0
            deleted = int(parts[1]) if parts[1].isdigit() else 0
            diff_lines += added + deleted

    diff_proc = _run_cmd(["git", "diff", "-U3"], cwd=repo_dir)
    diff_text = diff_proc.stdout

    reasons: list[str] = []

    if not changed_files:
        reasons.append("No files were modified.")

    disallowed = [f for f in changed_files if not any(f.startswith(p) for p in prefixes)]
    if disallowed:
        reasons.append(f"Disallowed file paths touched: {', '.join(disallowed)}")

    if diff_lines > limit:
        reasons.append(f"Diff size {diff_lines} lines exceeds limit of {limit} lines.")

    # Check for deleted or weakened tests in tests/
    test_diff_proc = _run_cmd(["git", "diff", "-U0", "--", "tests/"], cwd=repo_dir)
    added_test_line = False
    for line in test_diff_proc.stdout.splitlines():
        if line.startswith("-") and not line.startswith("---"):
            stripped = line[1:].strip()
            if stripped.startswith("def test_") or "assert" in stripped:
                reasons.append(f"Existing test code removed or weakened: {stripped}")
                break
        elif line.startswith("+") and not line.startswith("+++"):
            stripped = line[1:].strip()
            if stripped.startswith("def test_") or "assert" in stripped:
                added_test_line = True

    if require_test_addition and not added_test_line:
        reasons.append("Feature changes must add at least one unit test in tests/.")

    # Check added lines for secrets
    for line in diff_text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            for pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    reasons.append("Potential secret or credential detected in diff.")
                    break

    return GuardrailCheckResult(
        passed=len(reasons) == 0,
        reasons=reasons,
        changed_files=changed_files,
        diff_lines=diff_lines,
        diff_text=diff_text,
    )


def commit_and_push(repo_dir: Path, branch_name: str, commit_message: str) -> None:
    """Commit all changes and push the branch to origin."""
    token = settings.GITHUB_TOKEN
    _run_cmd(["git", "add", "-A"], cwd=repo_dir)
    commit_proc = _run_cmd(["git", "commit", "-m", commit_message], cwd=repo_dir)
    if commit_proc.returncode != 0:
        raise RuntimeError(f"git commit failed: {commit_proc.stderr.strip()}")

    push_proc = _run_cmd(
        ["git", "push", "-u", "origin", branch_name],
        cwd=repo_dir,
        timeout=45,
        token_to_redact=token,
    )
    if push_proc.returncode != 0:
        raise RuntimeError(f"git push failed: {push_proc.stderr.strip()}")


def cleanup_sandbox(repo_dir: Path | None) -> None:
    if repo_dir and repo_dir.exists():
        shutil.rmtree(repo_dir, ignore_errors=True)
