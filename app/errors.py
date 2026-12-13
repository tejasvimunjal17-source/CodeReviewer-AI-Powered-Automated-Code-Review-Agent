"""Application errors with messages that are safe to show to the user."""

from github import (
    BadCredentialsException,
    GithubException,
    RateLimitExceededException,
    UnknownObjectException,
)


class CodeReviewerError(Exception):
    """Base error for every expected failure in CodeReviewer."""


def translate_github_error(
    error: GithubException, not_found_message: str
) -> CodeReviewerError:
    """Turn a PyGithub exception into a simple, understandable error."""
    if isinstance(error, BadCredentialsException) or error.status == 401:
        return CodeReviewerError(
            "Authentication failed. GITHUB_TOKEN is wrong, expired or "
            "revoked. Create a new token and update your .env file."
        )
    if isinstance(error, RateLimitExceededException) or error.status == 429:
        return CodeReviewerError(
            "GitHub API rate limit reached. Please wait and try again later."
        )
    if isinstance(error, UnknownObjectException) or error.status == 404:
        return CodeReviewerError(not_found_message)

    data = error.data
    detail = data.get("message") if isinstance(data, dict) else data
    if error.status == 403:
        return CodeReviewerError(
            f"Access denied by GitHub (403): {detail}. "
            "Check the permissions of your token."
        )
    return CodeReviewerError(f"GitHub API error ({error.status}): {detail}")
