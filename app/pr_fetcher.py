"""Collect repository details, PR metadata, changed files and diffs."""

import logging
from dataclasses import dataclass
from typing import List, Optional

from github import GithubException

from app.errors import translate_github_error
from app.github_client import GitHubClient

logger = logging.getLogger(__name__)


@dataclass
class RepositoryInfo:
    full_name: str
    description: str
    default_branch: str
    language: str
    private: bool
    url: str


@dataclass
class ChangedFile:
    path: str
    previous_path: Optional[str]  # set only for renamed files
    status: str
    additions: int
    deletions: int
    patch: Optional[str]  # None for binary, very large or unchanged files


@dataclass
class PullRequestData:
    repository: RepositoryInfo
    number: int
    title: str
    description: str
    author: str
    source_branch: str
    target_branch: str
    state: str
    url: str
    total_changed_files: int
    files: List[ChangedFile]
    diff: Optional[str]  # None when GitHub cannot generate the full diff
    head_sha: str = ""  # commit the diff belongs to (needed for comments)


def fetch_pull_request(
    client: GitHubClient, repository_name: str, number: int
) -> PullRequestData:
    """Fetch everything Day 1 needs about one Pull Request."""
    logger.info("Connecting to repository %s", repository_name)
    repo = client.get_repository(repository_name)

    logger.info("Fetching Pull Request #%d", number)
    pr = client.get_pull_request(repo, number)

    try:
        info = RepositoryInfo(
            full_name=repo.full_name,
            description=repo.description or "",
            default_branch=repo.default_branch,
            language=repo.language or "Not detected",
            private=repo.private,
            url=repo.html_url,
        )
        # get_files() is paginated; list() reads every page.
        files = [
            ChangedFile(
                path=item.filename,
                previous_path=item.previous_filename,
                status=item.status,
                additions=item.additions,
                deletions=item.deletions,
                patch=item.patch,
            )
            for item in pr.get_files()
        ]
        data = PullRequestData(
            repository=info,
            number=pr.number,
            title=pr.title,
            description=pr.body or "",
            # label is "owner:branch", which also identifies forks
            source_branch=pr.head.label or pr.head.ref,
            target_branch=pr.base.ref,
            author=pr.user.login,
            state="merged" if pr.merged else pr.state,
            url=pr.html_url,
            total_changed_files=pr.changed_files,
            files=files,
            diff=None,
            head_sha=getattr(pr.head, "sha", None) or "",
        )
    except GithubException as error:
        raise translate_github_error(
            error, "Pull Request data could not be read."
        ) from error

    logger.info("Downloading the code diff")
    data.diff = client.get_raw_diff(info.full_name, number)
    return data
