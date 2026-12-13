"""Group parsed diffs into chunks that fit an LLM token budget."""

from dataclasses import dataclass, replace
from typing import List, Tuple

from app.diff_parser import DiffLine, FileDiff, Hunk, SkippedFile

DEFAULT_MAX_TOKENS = 4000
MIN_MAX_TOKENS = 200
OVERLAP_LINES = 3  # repeated when one hunk is split, to keep context
BYTES_PER_TOKEN = 3  # deliberately cautious estimate for source code
REPEAT_NOTE = "# Repeated for context:\n"
CONTINUE_NOTE = "# Continued:\n"
MORE_MARK = "~more~ "  # starts the next part of one very long line


@dataclass
class Chunk:
    number: int
    text: str
    files: List[str]

    @property
    def estimated_tokens(self) -> int:
        return estimate_tokens(self.text)


@dataclass
class ChunkResult:
    chunks: List[Chunk]
    skipped: List[SkippedFile]
    long_lines: int  # very long lines shown in several parts


def estimate_tokens(text: str) -> int:
    """Estimate tokens without a tokenizer (rounded up)."""
    size = len(text.encode("utf-8", errors="replace"))
    return -(-size // BYTES_PER_TOKEN)


def render_line(line: DiffLine) -> str:
    """Show one line as: old number, new number, marker, code."""
    old = "" if line.old_number is None else line.old_number
    new = "" if line.new_number is None else line.new_number
    content = line.content.rstrip("\r")
    return f"{old:>5} {new:>5} {line.kind}{content}\n"


def _file_header(diff: FileDiff) -> str:
    renamed = ""
    if diff.previous_path:
        renamed = f", renamed from {diff.previous_path}"
    header = f"### File: {diff.path} ({diff.status}{renamed})"
    return " ".join(header.splitlines()) + "\n"


def _wrap_line(line: DiffLine, limit: int) -> List[str]:
    """Show a very long line in parts, without losing any of its text.

    Every part repeats the same line numbers, so the mapping stays correct.
    """
    empty = render_line(replace(line, content=""))
    prefix, rest = empty[:-1], line.content.rstrip("\r")
    room = limit * BYTES_PER_TOKEN - len(prefix) - len(MORE_MARK) - 1
    rows: List[str] = []
    mark = ""
    while rest:
        # A character is at least 1 byte, so look at `room` characters,
        # then drop any that do not fit (never cutting one in half).
        data = rest[:room].encode("utf-8", errors="surrogatepass")[:room]
        part = data.decode("utf-8", errors="ignore") or rest[0]
        rows.append(f"{prefix}{mark}{part}\n")
        rest = rest[len(part):]
        mark = MORE_MARK
    return rows


def _split_hunk(hunk: Hunk, limit: int) -> Tuple[List[str], int]:
    """Return the hunk as text pieces of at most `limit` tokens each."""
    header = (
        f"@@ -{hunk.old_start},{hunk.old_count} "
        f"+{hunk.new_start},{hunk.new_count} @@ {hunk.section[:80]}"
    ).rstrip() + "\n"
    rows = [render_line(line) for line in hunk.lines]
    whole = header + "".join(rows)
    if estimate_tokens(whole) <= limit:
        return [whole], 0

    long_lines = 0
    room = limit - estimate_tokens(header)
    wrapped: List[str] = []
    for line, row in zip(hunk.lines, rows):
        if estimate_tokens(header + row) > limit:
            wrapped += _wrap_line(line, room)
            long_lines += 1
        else:
            wrapped.append(row)
    rows = wrapped

    pieces: List[str] = []
    current = header
    first = 0  # index of the first new row in the current piece
    for index, row in enumerate(rows):
        if index > first and estimate_tokens(current + row) > limit:
            pieces.append(current)
            overlap = "".join(rows[max(0, index - OVERLAP_LINES):index])
            current = header + REPEAT_NOTE + overlap + CONTINUE_NOTE
            if estimate_tokens(current + row) > limit:
                current = header  # no room for the repeated lines
            first = index
        current += row
    pieces.append(current)
    return pieces, long_lines


def build_chunks(
    diffs: List[FileDiff], max_tokens: int = DEFAULT_MAX_TOKENS
) -> ChunkResult:
    """Pack hunks into chunks, keeping each file's hunks together in order."""
    if max_tokens < MIN_MAX_TOKENS:
        raise ValueError(f"max_tokens must be at least {MIN_MAX_TOKENS}")

    chunks: List[Chunk] = []
    skipped: List[SkippedFile] = []
    long_lines = 0
    text, paths = "", []

    for diff in diffs:
        file_header = _file_header(diff)
        limit = max_tokens - estimate_tokens(file_header)
        if limit < MIN_MAX_TOKENS // 2:
            skipped.append(
                SkippedFile(diff.path, "file name too long for the limit")
            )
            continue
        for hunk in diff.hunks:
            pieces, count = _split_hunk(hunk, limit)
            long_lines += count
            for piece in pieces:
                addition = piece
                if diff.path not in paths:
                    addition = file_header + piece
                if text and estimate_tokens(text + addition) > max_tokens:
                    chunks.append(Chunk(len(chunks) + 1, text, paths))
                    text, paths = "", []
                    addition = file_header + piece
                text += addition
                if diff.path not in paths:
                    paths.append(diff.path)

    if text:
        chunks.append(Chunk(len(chunks) + 1, text, paths))
    return ChunkResult(chunks, skipped, long_lines)
