"""CodeReviewer - fetch a Pull Request, chunk its diff and review it."""

import argparse
import logging
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import Callable, List, Optional

import requests

from app.chunker import ChunkResult, build_chunks
from app.commenter import (
    CommentPlan,
    check_pull_request,
    format_outcome,
    format_preview,
    plan_comments,
    publish_comments,
)
from app.config import (
    LLMConfig,
    PostConfig,
    load_config,
    load_llm_config,
    load_post_config,
)
from app.diff_parser import parse_files
from app.errors import CodeReviewerError
from app.formatter import (
    build_patch_text,
    clean,
    format_chunks,
    format_report,
    format_review,
)
from app.github_client import GitHubClient
from app.llm_client import GeminiClient
from app.pr_fetcher import PullRequestData, fetch_pull_request
from app.reviewer import review_chunks
from app.safety import MaskingFormatter, register_secrets


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch a GitHub Pull Request and its code diff."
    )
    parser.add_argument("--repo", help="owner/repo (overrides .env)")
    parser.add_argument("--pr", help="PR number (overrides .env)")
    parser.add_argument(
        "--no-diff", action="store_true", help="do not print the diff"
    )
    parser.add_argument(
        "--save-diff", metavar="FILE", help="also save the diff to a file"
    )
    parser.add_argument(
        "--chunks", action="store_true", help="show how the diff is split"
    )
    parser.add_argument(
        "--show-chunk", type=int, metavar="N", help="print chunk number N"
    )
    parser.add_argument(
        "--max-tokens", help="token limit per chunk (overrides .env)"
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="show technical details (never shows keys or tokens)",
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="send the changed code to Google Gemini for review",
    )
    parser.add_argument(
        "--post",
        action="store_true",
        help="publish the checked findings as inline comments on the PR "
        "(needs --review). Without it you only get a preview (dry run).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="with --post: do not ask for the confirmation",
    )
    parser.add_argument(
        "--max-review-chunks", help="most chunks to send (overrides .env)"
    )
    return parser.parse_args(argv)


def chunk_pull_request(
    data: PullRequestData, max_tokens: int
) -> ChunkResult:
    """Parse every changed file, then split the result into chunks."""
    diffs, unparsed = parse_files(data.files)
    result = build_chunks(diffs, max_tokens)
    result.skipped = unparsed + result.skipped
    return result


def print_chunks(
    data: PullRequestData, max_tokens: int, number: Optional[int]
) -> None:
    result = chunk_pull_request(data, max_tokens)
    print(format_chunks(result, max_tokens))
    if number is None:
        return
    if not 1 <= number <= len(result.chunks):
        raise CodeReviewerError(
            f"There is no chunk {number}. Chunks available: "
            f"{len(result.chunks)}."
        )
    print(f"\n--- Chunk {number} ---")
    print(clean(result.chunks[number - 1].text))


@dataclass
class PostOptions:
    """How the comments are handled after the review."""

    post: bool
    yes: bool
    read_token: str
    config: PostConfig


def prepare_plan(
    client: GitHubClient,
    data: PullRequestData,
    findings: list,
    max_comments: int,
    existing: Optional[list],
) -> CommentPlan:
    """Check the findings again against the full diff of the PR."""
    diffs, unparsed = parse_files(data.files)
    unsafe = {item.path for item in unparsed}  # incomplete patches
    return plan_comments(
        findings, diffs, unsafe, max_comments, existing
    )


def confirm_posting(
    data: PullRequestData,
    count: int,
    login: str,
    yes: bool,
    ask: Optional[Callable[[str], str]] = None,
) -> bool:
    """Ask the user. Only the exact PR number means yes."""
    repository = data.repository.full_name
    print(
        f"\nYou are about to publish {count} comment(s) on "
        f"{repository} PR #{data.number} as '{login}'."
    )
    if yes:
        print("--yes was given: no question is asked.")
        return True
    ask = ask or input
    try:
        answer = ask(
            f"Type the PR number ({data.number}) to publish, or press "
            "Enter to cancel: "
        )
    except EOFError:
        return False
    return answer.strip() == str(data.number)


def handle_comments(
    data: PullRequestData, outcome, options: PostOptions
) -> None:
    """Dry run by default. Publishes only with --post and a confirmation."""
    repository = data.repository.full_name
    findings = outcome.findings
    max_comments = options.config.max_comments

    if not options.post:
        client = GitHubClient(options.read_token)
        try:
            try:
                existing = client.list_review_comments(
                    repository, data.number
                )
            except (CodeReviewerError, requests.RequestException) as error:
                logging.warning(
                    "Could not check the comments that already exist (%s). "
                    "Duplicates are NOT checked in this preview.",
                    type(error).__name__,
                )
                existing = None
            plan = prepare_plan(
                client, data, findings, max_comments, existing
            )
        finally:
            client.close()
        print(format_preview(plan, posting=False))
        return

    client = GitHubClient(options.config.write_token)
    try:
        existing = client.list_review_comments(repository, data.number)
        plan = prepare_plan(client, data, findings, max_comments, existing)
        print(format_preview(plan, posting=True))
        if not plan.comments:
            print("\nNothing to publish.")
            return
        try:
            login = client.authenticate()
        except (CodeReviewerError, requests.RequestException):
            login = "unknown user"
        if outcome.failed or outcome.unreadable:
            print("NOTE: the review is incomplete (see the report above).")
        if not confirm_posting(
            data, len(plan.comments), login, options.yes
        ):
            print("Cancelled. Nothing was published.")
            return
        # The PR may have changed while the user was thinking.
        check_pull_request(client, repository, data)
        existing = client.list_review_comments(repository, data.number)
        plan = prepare_plan(client, data, findings, max_comments, existing)
        result = publish_comments(client, repository, data, plan)
        print(format_outcome(result))
        if not result.complete:
            raise CodeReviewerError(
                "Publishing is incomplete. See the result above."
            )
    finally:
        client.close()


def review_pull_request(
    data: PullRequestData,
    max_tokens: int,
    llm: LLMConfig,
    options: PostOptions,
) -> None:
    result = chunk_pull_request(data, max_tokens)
    logging.info(
        "Sending up to %d chunk(s) of code to Google Gemini (%s)",
        min(len(result.chunks), llm.max_review_chunks),
        llm.model,
    )
    client = GeminiClient(llm.api_key, llm.model, llm.timeout)
    outcome = review_chunks(
        client,
        result.chunks,
        data.title,
        data.description,
        llm.max_review_chunks,
        result.skipped,
    )
    print(format_review(outcome))
    handle_comments(data, outcome, options)
    if outcome.failed or outcome.unreadable:
        raise CodeReviewerError(
            f"The review is incomplete: {outcome.failed} chunk(s) failed, "
            f"{outcome.unreadable} answer(s) could not be read."
        )


def run(args: argparse.Namespace) -> None:
    if args.post and not args.review:
        raise CodeReviewerError(
            "--post needs --review: comments come from the AI review."
        )
    if args.yes and not args.post:
        raise CodeReviewerError("--yes can only be used together with --post.")
    config = load_config(args.repo, args.pr, args.max_tokens)
    register_secrets(config.token)
    post_config = load_post_config(config.token)
    register_secrets(post_config.write_token)
    # Check the Gemini settings before doing any network work.
    llm = load_llm_config(args.max_review_chunks) if args.review else None
    if llm:
        register_secrets(llm.api_key)
    client = GitHubClient(config.token)
    try:
        login = client.authenticate()
        logging.info("Authenticated as %s", login)
        data = fetch_pull_request(
            client, config.repository, config.pr_number
        )
    finally:
        client.close()

    wants_chunks = args.chunks or args.show_chunk is not None
    show_diff = not (args.no_diff or wants_chunks or args.review)
    print(format_report(data, show_diff=show_diff))
    if wants_chunks or llm:
        print_chunks(data, config.max_chunk_tokens, args.show_chunk)

    if args.save_diff:
        text = data.diff if data.diff is not None else build_patch_text(data)
        Path(args.save_diff).write_text(text, encoding="utf-8")
        logging.info("Diff saved to %s", args.save_diff)

    if llm:
        options = PostOptions(
            args.post, args.yes, config.token, post_config
        )
        review_pull_request(data, config.max_chunk_tokens, llm, options)


def setup_logging(debug: bool) -> None:
    """Log to the screen. Known secrets are hidden in every line."""
    handler = logging.StreamHandler()
    handler.setFormatter(MaskingFormatter("[%(levelname)s] %(message)s"))
    handler.codereviewer = True  # lets us replace it on the next call
    root = logging.getLogger()
    for old in [h for h in root.handlers if hasattr(h, "codereviewer")]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    setup_logging(args.debug)
    try:
        run(args)
    except CodeReviewerError as error:
        logging.error("%s", error)
        return 1
    except requests.exceptions.RequestException as error:
        logging.error(
            "Network problem while contacting GitHub (%s). Check your "
            "internet connection and try again.",
            type(error).__name__,
        )
        return 1
    except OSError as error:
        logging.error("File error: %s", error)
        return 1
    except KeyboardInterrupt:
        logging.error("Stopped by the user.")
        return 130
    except Exception as error:  # a bug in CodeReviewer itself
        logging.error(
            "Unexpected error (%s). Run again with --debug for details.",
            type(error).__name__,
        )
        logging.debug("Details:", exc_info=True)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
