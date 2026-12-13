"""Load and validate settings from environment variables."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from app.chunker import DEFAULT_MAX_TOKENS, MIN_MAX_TOKENS
from app.errors import CodeReviewerError
from app.llm_client import DEFAULT_MODEL, DEFAULT_TIMEOUT

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
# The name part may not be only dots ("." or ".." would change the API path).
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_-]+/(?!\.+$)[A-Za-z0-9._-]+")
# Printable ASCII without spaces. Catches copy-and-paste mistakes.
TOKEN_PATTERN = re.compile(r"[!-~]+")
PR_NUMBER_PATTERN = re.compile(r"[1-9][0-9]*")
MODEL_PATTERN = re.compile(r"[A-Za-z0-9._-]+")
DEFAULT_MAX_REVIEW_CHUNKS = 10  # protects your free quota and money


@dataclass(frozen=True)
class Config:
    """Validated application settings."""

    token: str = field(repr=False)  # never show the token in logs
    repository: str
    pr_number: int
    max_chunk_tokens: int = DEFAULT_MAX_TOKENS


def load_config(
    repository: Optional[str] = None,
    pr_number: Optional[str] = None,
    max_tokens: Optional[str] = None,
) -> Config:
    """Read .env, apply command-line overrides and validate the values."""
    load_dotenv(ENV_FILE)

    token = os.getenv("GITHUB_TOKEN", "").strip()
    if repository is None:
        repository = os.getenv("GITHUB_REPOSITORY", "")
    if pr_number is None:
        pr_number = os.getenv("PR_NUMBER", "")
    if max_tokens is None:
        max_tokens = os.getenv("MAX_CHUNK_TOKENS", "")
    max_tokens = max_tokens.strip() or str(DEFAULT_MAX_TOKENS)
    repository = repository.strip()
    pr_number = pr_number.strip()

    if not token:
        raise CodeReviewerError(
            "GITHUB_TOKEN is missing. Copy .env.example to .env and add "
            "your token there."
        )
    if not TOKEN_PATTERN.fullmatch(token):
        raise CodeReviewerError(
            "GITHUB_TOKEN contains spaces or unusual characters. Copy the "
            "token again into your .env file."
        )
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise CodeReviewerError(
            "Invalid or missing repository name. Use the form owner/repo, "
            "for example: octocat/Hello-World (not a full URL)."
        )
    if not PR_NUMBER_PATTERN.fullmatch(pr_number):
        raise CodeReviewerError(
            "Invalid or missing PR number. Use a positive whole number, "
            "for example: 1"
        )
    if (
        not PR_NUMBER_PATTERN.fullmatch(max_tokens)
        or int(max_tokens) < MIN_MAX_TOKENS
    ):
        raise CodeReviewerError(
            f"Invalid chunk size. MAX_CHUNK_TOKENS must be a whole number "
            f"of at least {MIN_MAX_TOKENS}."
        )
    return Config(token, repository, int(pr_number), int(max_tokens))


@dataclass(frozen=True)
class LLMConfig:
    """Settings used only for AI review (--review)."""

    api_key: str = field(repr=False)  # never show the key in logs
    model: str = DEFAULT_MODEL
    timeout: int = DEFAULT_TIMEOUT
    max_review_chunks: int = DEFAULT_MAX_REVIEW_CHUNKS


def _positive_number(value: Optional[str], name: str, default: int) -> int:
    if value is None:
        value = os.getenv(name, "")
    value = value.strip() or str(default)
    if not PR_NUMBER_PATTERN.fullmatch(value):
        raise CodeReviewerError(f"{name} must be a positive whole number.")
    return int(value)


def load_llm_config(max_review_chunks: Optional[str] = None) -> LLMConfig:
    """Read and check the Gemini settings."""
    load_dotenv(ENV_FILE)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    model = model.removeprefix("models/")

    if not api_key:
        raise CodeReviewerError(
            "GEMINI_API_KEY is missing. Add it to your .env file."
        )
    if not TOKEN_PATTERN.fullmatch(api_key):
        raise CodeReviewerError(
            "GEMINI_API_KEY contains spaces or unusual characters. Copy the "
            "key again into your .env file."
        )
    if not MODEL_PATTERN.fullmatch(model):
        raise CodeReviewerError("GEMINI_MODEL is not a valid model name.")
    return LLMConfig(
        api_key,
        model,
        _positive_number(None, "GEMINI_TIMEOUT", DEFAULT_TIMEOUT),
        _positive_number(
            max_review_chunks, "MAX_REVIEW_CHUNKS", DEFAULT_MAX_REVIEW_CHUNKS
        ),
    )


DEFAULT_MAX_POST_COMMENTS = 20


@dataclass(frozen=True)
class PostConfig:
    """Settings for publishing review comments (--post)."""

    write_token: str = field(repr=False)  # never show the token in logs
    separate_token: bool = False  # True when GITHUB_WRITE_TOKEN is used
    max_comments: int = DEFAULT_MAX_POST_COMMENTS


def load_post_config(
    read_token: str, max_comments: Optional[str] = None
) -> PostConfig:
    """Read and check the settings for publishing comments.

    GITHUB_WRITE_TOKEN is optional. When it is set, only the final posting
    step uses it, so the normal token can stay read-only.
    """
    load_dotenv(ENV_FILE)
    write_token = os.getenv("GITHUB_WRITE_TOKEN", "").strip()
    if write_token and not TOKEN_PATTERN.fullmatch(write_token):
        raise CodeReviewerError(
            "GITHUB_WRITE_TOKEN contains spaces or unusual characters. "
            "Copy the token again into your .env file."
        )
    return PostConfig(
        write_token or read_token,
        bool(write_token),
        _positive_number(
            max_comments, "MAX_POST_COMMENTS", DEFAULT_MAX_POST_COMMENTS
        ),
    )
