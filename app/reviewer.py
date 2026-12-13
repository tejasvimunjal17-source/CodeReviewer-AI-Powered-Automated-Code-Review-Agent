"""Send every chunk to the LLM and keep each answer with its chunk."""

import logging
from dataclasses import dataclass, field, replace
from typing import List, Optional

from app.chunker import Chunk
from app.diff_parser import SkippedFile
from app.findings import (
    Finding,
    ParsedAnswer,
    Rejected,
    allowed_lines,
    parse_review_answer,
)
from app.llm_client import GeminiClient, LLMError, LLMResponse
from app.prompt_engine import build_review_input, load_system_prompt
from app.safety import redact

logger = logging.getLogger(__name__)
MAX_FAILURES_IN_A_ROW = 3


@dataclass
class ChunkReview:
    chunk_number: int
    files: List[str]
    response: Optional[LLMResponse] = None
    error: Optional[str] = None
    parsed: Optional[ParsedAnswer] = None

    @property
    def usable(self) -> bool:
        """The answer arrived AND could be read as findings."""
        return bool(self.response and self.parsed and self.parsed.readable)


@dataclass
class ReviewRun:
    total_chunks: int
    reviews: List[ChunkReview]  # chunks that were sent
    skipped_files: List[SkippedFile] = field(default_factory=list)
    unreviewed_files: List[str] = field(default_factory=list)
    redactions: int = 0  # secrets hidden before sending

    @property
    def not_sent(self) -> int:
        return self.total_chunks - len(self.reviews)

    @property
    def findings(self) -> List[Finding]:
        return [
            f for r in self.reviews if r.parsed for f in r.parsed.findings
        ]

    @property
    def rejected(self) -> List[Rejected]:
        return [
            x for r in self.reviews if r.parsed for x in r.parsed.rejected
        ]

    @property
    def duplicates(self) -> int:
        return sum(r.parsed.duplicates for r in self.reviews if r.parsed)

    @property
    def unreadable(self) -> int:
        """Answers that arrived but could not be read as findings."""
        return sum(
            1 for r in self.reviews if r.response and not r.usable
        )

    @property
    def failed(self) -> int:
        return sum(1 for review in self.reviews if review.error)


def _unreviewed_files(chunks: List[Chunk], run: ReviewRun) -> List[str]:
    """Files with at least one chunk that has no answer."""
    answered = {r.chunk_number for r in run.reviews if r.usable}
    names = {}
    for chunk in chunks:
        if chunk.number not in answered:
            names.update(dict.fromkeys(chunk.files))
    return list(names)


def _read_answer(text: str, chunk: Chunk, seen: set) -> ParsedAnswer:
    """Read an answer. A bug in the reader must never stop the review."""
    try:
        return parse_review_answer(
            text, allowed_lines(chunk), chunk.number, seen
        )
    except Exception:  # pragma: no cover - safety net, see tests
        logger.debug("Reading the answer failed", exc_info=True)
        failed = ParsedAnswer(chunk.number)
        failed.error = "Internal error while reading the answer."
        return failed


def review_chunks(
    client: GeminiClient,
    chunks: List[Chunk],
    title: str,
    description: str,
    max_chunks: int,
    skipped: Optional[List[SkippedFile]] = None,
) -> ReviewRun:
    """Review at most `max_chunks` chunks, one request per chunk."""
    system_prompt = load_system_prompt()
    run = ReviewRun(len(chunks), [], list(skipped or []))
    # Secrets are hidden before anything leaves this computer.
    safe_title, hidden = redact(title)
    safe_description, hidden_more = redact(description)
    run.redactions = hidden + hidden_more
    failures_in_a_row = 0
    seen: set = set()  # findings already kept, to drop repeats

    for chunk in chunks[:max_chunks]:
        logger.info(
            "Reviewing chunk %d of %d", chunk.number, len(chunks)
        )
        review = ChunkReview(chunk.number, list(chunk.files))
        run.reviews.append(review)
        safe_text, hidden = redact(chunk.text)
        run.redactions += hidden
        prompt = build_review_input(
            replace(chunk, text=safe_text),
            len(chunks),
            safe_title,
            safe_description,
        )
        try:
            review.response = client.generate(system_prompt, prompt)
            failures_in_a_row = 0
            # The answer is untrusted text: it is only read as data, and
            # checked against the lines this chunk really showed.
            review.parsed = _read_answer(
                review.response.text, chunk, seen
            )
            if review.response.incomplete:
                review.parsed.warnings.append(
                    "The answer was incomplete or shortened."
                )
            if not review.parsed.readable:
                logger.warning(
                    "Chunk %d: the answer could not be read (%s)",
                    chunk.number,
                    review.parsed.error,
                )
        except LLMError as error:
            review.error = str(error)
            failures_in_a_row += 1
            logger.error("Chunk %d failed: %s", chunk.number, error)
            if error.fatal or failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                logger.error("Stopping the review.")
                break
    run.unreviewed_files = _unreviewed_files(chunks, run)
    return run
