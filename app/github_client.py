from __future__ import annotations

from typing import Any

import httpx

from app.config import settings

GITHUB_API = "https://api.github.com"


class GitHubClient:
    """Thin GitHub REST API client scoped to a single repository."""

    def __init__(
        self,
        token: str | None = None,
        repo: str | None = None,
    ) -> None:
        self.token = token or settings.GITHUB_TOKEN
        self.repo = repo or settings.GITHUB_REPO

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _url(self, path: str) -> str:
        return f"{GITHUB_API}/repos/{self.repo}{path}"

    def list_open_issues(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return open issues (excluding pull requests)."""
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                self._url("/issues"),
                headers=self._headers(),
                params={"state": "open", "per_page": limit, "sort": "created", "direction": "asc"},
            )
            resp.raise_for_status()
            items = resp.json()
        return [
            self._normalize_issue(item)
            for item in items
            if "pull_request" not in item
        ]

    def get_issue(self, issue_number: int) -> dict[str, Any]:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(self._url(f"/issues/{issue_number}"), headers=self._headers())
            resp.raise_for_status()
            return self._normalize_issue(resp.json())

    def get_default_branch(self) -> str:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(self._url(""), headers=self._headers())
            resp.raise_for_status()
            return resp.json().get("default_branch", "main")

    def find_open_pr_for_issue(self, issue_number: int) -> dict[str, Any] | None:
        """Return an existing open PR for this issue if one already exists."""
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                self._url("/pulls"),
                headers=self._headers(),
                params={"state": "open", "per_page": 30},
            )
            resp.raise_for_status()
            pulls = resp.json()
        branch_prefix = f"fix/issue-{issue_number}-"
        closes_tag = f"Closes #{issue_number}"
        for pr in pulls:
            head_ref = (pr.get("head") or {}).get("ref", "")
            body = pr.get("body") or ""
            if head_ref.startswith(branch_prefix) or closes_tag in body:
                return {"number": pr["number"], "html_url": pr["html_url"]}
        return None

    def create_pull_request(
        self,
        title: str,
        body: str,
        head: str,
        base: str = "main",
    ) -> dict[str, Any]:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                self._url("/pulls"),
                headers=self._headers(),
                json={
                    "title": title,
                    "body": body,
                    "head": head,
                    "base": base,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return {"number": data["number"], "html_url": data["html_url"]}

    def comment_on_issue(self, issue_number: int, body: str) -> dict[str, Any]:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                self._url(f"/issues/{issue_number}/comments"),
                headers=self._headers(),
                json={"body": body},
            )
            resp.raise_for_status()
            data = resp.json()
            return {"id": data["id"], "html_url": data["html_url"]}

    def create_issue(
        self,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create a follow-up or decomposed sub-issue on GitHub."""
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                self._url("/issues"),
                headers=self._headers(),
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            return {"number": data["number"], "html_url": data["html_url"]}

    @staticmethod
    def _normalize_issue(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "number": item["number"],
            "title": item["title"],
            "body": item.get("body") or "",
            "labels": [lbl["name"] for lbl in item.get("labels", [])],
            "html_url": item["html_url"],
            "state": item["state"],
            "created_at": item.get("created_at", ""),
        }
