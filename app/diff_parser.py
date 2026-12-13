"""Parse unified diff patches and track old and new line numbers."""

import re
from dataclasses import dataclass, field
from typing import List, Optional, Set, Tuple

from app.pr_fetcher import ChangedFile

HUNK_HEADER = re.compile(
    r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)"
)
ADDED, DELETED, CONTEXT = "+", "-", " "


class DiffParseError(ValueError):
    """The patch is damaged or cut off, so line numbers cannot be trusted."""


@dataclass(frozen=True)
class DiffLine:
    kind: str  # ADDED, DELETED or CONTEXT
    old_number: Optional[int]  # None for added lines
    new_number: Optional[int]  # None for deleted lines
    content: str  # the line without its +, - or space marker


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    section: str  # text after the second @@, often a function name
    lines: List[DiffLine] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str
    previous_path: Optional[str]
    status: str
    hunks: List[Hunk]

    def commentable_lines(self, side: str = "RIGHT") -> Set[int]:
        """Line numbers that appear in the diff on one side.

        GitHub accepts an inline comment only on such a line. RIGHT is the
        new file (added and unchanged lines), LEFT is the old file
        (deleted and unchanged lines).
        """
        if side not in ("LEFT", "RIGHT"):
            raise ValueError("side must be LEFT or RIGHT")
        numbers = (
            line.new_number if side == "RIGHT" else line.old_number
            for hunk in self.hunks
            for line in hunk.lines
        )
        return {number for number in numbers if number is not None}


@dataclass(frozen=True)
class SkippedFile:
    path: str
    reason: str


def parse_patch(patch: str) -> List[Hunk]:
    """Parse the patch of one file (one or more @@ hunks)."""
    # split("\n"), not splitlines(): splitlines() also breaks on form feed
    # and other characters, which would shift every following line number.
    rows = patch.split("\n")
    if rows and rows[-1] == "":
        rows.pop()

    hunks: List[Hunk] = []
    old_number = new_number = old_left = new_left = 0
    for row in rows:
        if row.startswith("\\"):  # "\ No newline at end of file"
            continue

        if old_left == 0 and new_left == 0:
            match = HUNK_HEADER.match(row)
            if not match:
                raise DiffParseError("Expected a @@ hunk header.")
            old_start, old_count, new_start, new_count, section = (
                match.groups()
            )
            hunk = Hunk(
                int(old_start),
                int(old_count or 1),  # a missing count means 1
                int(new_start),
                int(new_count or 1),
                section.rstrip("\r"),
            )
            hunks.append(hunk)
            old_number, new_number = hunk.old_start, hunk.new_start
            old_left, new_left = hunk.old_count, hunk.new_count
            continue

        kind, content = row[:1], row[1:]
        if kind == ADDED and new_left:
            line = DiffLine(ADDED, None, new_number, content)
        elif kind == DELETED and old_left:
            line = DiffLine(DELETED, old_number, None, content)
        elif kind == CONTEXT and old_left and new_left:
            line = DiffLine(CONTEXT, old_number, new_number, content)
        else:
            raise DiffParseError("Hunk lines do not match the header.")

        hunks[-1].lines.append(line)
        if line.old_number is not None:
            old_number += 1
            old_left -= 1
        if line.new_number is not None:
            new_number += 1
            new_left -= 1

    if old_left or new_left:
        raise DiffParseError("The patch ends in the middle of a hunk.")
    return hunks


def parse_files(
    files: List[ChangedFile],
) -> Tuple[List[FileDiff], List[SkippedFile]]:
    """Parse every changed file; explain why any file was left out."""
    parsed: List[FileDiff] = []
    skipped: List[SkippedFile] = []
    for item in files:
        if not item.patch:
            if item.additions or item.deletions:
                reason = "GitHub sent no patch (probably too large)"
            else:
                reason = "no text changes (rename, binary or empty file)"
            skipped.append(SkippedFile(item.path, reason))
            continue
        try:
            hunks = parse_patch(item.patch)
        except DiffParseError as error:
            skipped.append(SkippedFile(item.path, str(error)))
            continue
        if not hunks:
            skipped.append(SkippedFile(item.path, "the patch has no hunks"))
            continue
        # A patch cut off between two hunks still parses, so compare its
        # line counts with the totals reported by GitHub.
        kinds = [line.kind for hunk in hunks for line in hunk.lines]
        found = (kinds.count(ADDED), kinds.count(DELETED))
        if found != (item.additions, item.deletions):
            skipped.append(
                SkippedFile(
                    item.path,
                    f"INCOMPLETE patch: has +{found[0]} -{found[1]}, "
                    f"GitHub reports +{item.additions} -{item.deletions}",
                )
            )
        parsed.append(
            FileDiff(item.path, item.previous_path, item.status, hunks)
        )
    return parsed, skipped
