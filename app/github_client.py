"""All direct communication with GitHub."""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

import requests
from github import Auth, Github, GithubException
from github.PullRequest import PullRequest
from github.Repository import Repository

from app.errors import CodeReviewerError, translate_github_error

API_URL = "https://api.github.com"
TIMEOUT_SECONDS = 30
API_VERSION = "2022-11-28"
MAX_COMMENT_PAGES = 20  # 100 comments per page


def is_rate_limited(status: int, headers: Mapping[str, str]) -> bool:
    """429, or 403 with rate-limit headers, means "too many requests"."""
    return status == 429 or (
        status == 403
        and (
            headers.get("X-RateLimit-Remaining") == "0"
            or "Retry-After" in headers
        )
    )


@dataclass
class ApiResult:
    """The answer of one REST call, before any error is raised."""

    status: int
    data: Any = None  # decoded JSON, or None
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass
class PullState:
    state: str  # open or closed
    merged: bool
    head_sha: str


class GitHubClient:
    """Authenticated, read-only access to GitHub."""

    def __init__(self, token: str, base_url: str = API_URL) -> None:
        # base_url is changed only by tests (to use a local fake server).
        self._token = token
        self._base_url = base_url
        # retry=None: report errors (such as rate limits) at once instead of
        # waiting silently. Smarter rate-limit handling is a later milestone.
        self._github = Github(
            auth=Auth.Token(token),
            base_url=base_url,
            timeout=TIMEOUT_SECONDS,
            retry=None,
        )

    def authenticate(self) -> str:
        """Check the token and return the login name of its owner."""
        try:
            return self._github.get_user().login
        except GithubException as error:
            raise translate_github_error(
                error, "Could not read the authenticated user."
            ) from error

    def get_repository(self, full_name: str) -> Repository:
        """Return the repository called owner/repo."""
        try:
            return self._github.get_repo(full_name)
        except GithubException as error:
            raise translate_github_error(
                error,
                f"Repository '{full_name}' was not found, or your token "
                "has no access to it.",
            ) from error

    def get_pull_request(
        self, repository: Repository, number: int
    ) -> PullRequest:
        """Return one Pull Request of the repository."""
        try:
            return repository.get_pull(number)
        except GithubException as error:
            raise translate_github_error(
                error,
                f"Pull Request #{number} was not found in "
                f"'{repository.full_name}' (or your token cannot read "
                "Pull Requests).",
            ) from error

    def get_raw_diff(self, full_name: str, number: int) -> Optional[str]:
        """Download the unified diff of a PR through the REST API.

        PyGithub has no method for this, so we ask the REST API for the
        "diff" media type. Returns None if GitHub says the diff is too
        large to generate (HTTP 406).
        """
        response = requests.get(
            f"{self._base_url}/repos/{full_name}/pulls/{number}",
            headers={
                "Accept": "application/vnd.github.diff",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            # Passing auth= stops a ~/.netrc file from replacing our token.
            auth=self._add_token,
            timeout=TIMEOUT_SECONDS,
        )
        if response.status_code == 200:
            return response.content.decode("utf-8", errors="replace")
        if response.status_code == 406:
            return None
        if response.status_code == 401:
            raise CodeReviewerError(
                "Authentication failed while downloading the diff."
            )
        if is_rate_limited(response.status_code, response.headers):
            raise CodeReviewerError(
                "GitHub API rate limit reached. Please try again later."
            )
        raise CodeReviewerError(
            f"Could not download the diff (HTTP {response.status_code})."
        )

    def api_request(
        self,
        method: str,
        path: str,
        json_body: Optional[dict] = None,
        params: Optional[dict] = None,
    ) -> ApiResult:
        """One REST call. Network errors are NOT caught here."""
        response = requests.request(
            method,
            f"{self._base_url}{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
            },
            json=json_body,
            params=params,
            auth=self._add_token,
            timeout=TIMEOUT_SECONDS,
        )
        try:
            data = response.json()
        except ValueError:
            data = None
        return ApiResult(response.status_code, data, response.headers)

    def _check(self, result: ApiResult, what: str) -> None:
        """Raise a friendly error unless the call worked (HTTP 200)."""
        if result.status == 200:
            return
        if result.status == 401:
            raise CodeReviewerError(
                "Authentication failed. The token is wrong, expired or "
                "revoked."
            )
        if is_rate_limited(result.status, result.headers):
            raise CodeReviewerError(
                "GitHub API rate limit reached. Please try again later."
            )
        if result.status in (403, 404):
            raise CodeReviewerError(
                f"Could not {what} (HTTP {result.status}). Check the "
                "repository name and the token permissions."
            )
        raise CodeReviewerError(f"Could not {what} (HTTP {result.status}).")

    def get_pull_state(self, full_name: str, number: int) -> PullState:
        """Read the current state and head commit of a Pull Request."""
        result = self.api_request(
            "GET", f"/repos/{full_name}/pulls/{number}"
        )
        self._check(result, "read the Pull Request")
        data = result.data if isinstance(result.data, dict) else {}
        head = data.get("head")
        sha = head.get("sha") if isinstance(head, dict) else None
        return PullState(
            str(data.get("state", "")),
            bool(data.get("merged", False)),
            sha if isinstance(sha, str) else "",
        )

    def list_review_comments(
        self, full_name: str, number: int
    ) -> List[Dict[str, Any]]:
        """Every inline review comment of the PR (all pages)."""
        path = f"/repos/{full_name}/pulls/{number}/comments"
        found: List[Dict[str, Any]] = []
        for page in range(1, MAX_COMMENT_PAGES + 1):
            result = self.api_request(
                "GET", path, params={"per_page": 100, "page": page}
            )
            self._check(result, "read the existing review comments")
            items = result.data if isinstance(result.data, list) else []
            found += [item for item in items if isinstance(item, dict)]
            if len(items) < 100:
                break
        return found

    def create_review_comment(
        self, full_name: str, number: int, payload: dict
    ) -> ApiResult:
        """Post ONE inline review comment. The caller checks the status."""
        return self.api_request(
            "POST", f"/repos/{full_name}/pulls/{number}/comments",
            json_body=payload,
        )

    def _add_token(
        self, request: requests.PreparedRequest
    ) -> requests.PreparedRequest:
        request.headers["Authorization"] = f"Bearer {self._token}"
        return request

    def close(self) -> None:
        """Close open network connections."""
        self._github.close()
