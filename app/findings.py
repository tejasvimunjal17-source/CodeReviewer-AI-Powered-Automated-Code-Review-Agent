"""Read the AI answer as structured, checked review findings.

The answer of the model is UNTRUSTED text. This module only reads it as
data: it never runs code or commands from it. A finding is accepted only
when every field is valid AND its file and line are really part of the
chunk that was sent. Anything else is rejected and reported, never
repaired.
"""

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from app.chunker import CONTINUE_NOTE, REPEAT_NOTE, Chunk
from app.safety import clean

# JSON list name -> categories allowed in that list
SECTIONS: Dict[str, Tuple[str, ...]] = {
    "bugs": ("logic", "runtime", "security"),
    "improvements": ("performance", "maintainability"),
    "style": ("style",),
}
SECTION_TITLES = {
    "bugs": "BUGS AND RISKS (must fix)",
    "improvements": "IMPROVEMENTS (RECOMMENDED)",
    "style": "STYLE SUGGESTIONS (optional)",
}
SEVERITIES = ("high", "medium", "low")
SIDES = ("new", "old")
# Fields that must be present. bugs also need an impact and a fix.
REQUIRED_TEXT = ("file", "category", "severity", "title", "problem")
REQUIRED_FOR_BUGS = ("impact", "fix")
TEXT_LIMITS = {
    "title": 150,
    "problem": 1500,
    "impact": 1000,
    "fix": 1000,
    "fix_code": 2500,
}
MAX_FINDINGS_PER_ANSWER = 40
MAX_LINE_RANGE = 20
MAX_LINE_NUMBER = 10_000_000
EXCERPT_CHARS = 300
SHORTENED = " [shortened]"

# One row of a chunk: old number, new number, marker, code.
ROW = re.compile(
    r"^(?P<old> {5}|\s{0,4}\d+) (?P<new> {5}|\s{0,4}\d+) (?P<kind>[+\- ])"
)
FILE_HEADING = re.compile(r"^### File: (?P<path>.+) \([^()]*\)$")
FENCE = re.compile(r"^```[A-Za-z]*\s*\n?(.*?)\n?```$", re.DOTALL)


class FindingsError(ValueError):
    """The whole answer cannot be read as structured findings."""


@dataclass(frozen=True)
class Finding:
    section: str  # bugs, improvements or style
    category: str
    severity: str
    file: str
    line: int
    end_line: int
    side: str  # "new" or "old"
    title: str
    problem: str
    impact: str = ""
    fix: str = ""
    fix_code: str = ""
    chunk_number: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Rejected:
    chunk_number: int
    section: str
    reason: str
    label: str  # short, cleaned description of the rejected item


@dataclass
class ParsedAnswer:
    chunk_number: int
    findings: List[Finding] = field(default_factory=list)
    rejected: List[Rejected] = field(default_factory=list)
    duplicates: int = 0
    warnings: List[str] = field(default_factory=list)
    error: Optional[str] = None  # set when nothing could be read
    excerpt: str = ""  # start of the unreadable answer, cleaned

    @property
    def readable(self) -> bool:
        return self.error is None


@dataclass
class AllowedLines:
    """Files and line numbers that a chunk really showed to the model."""

    files: List[str] = field(default_factory=list)
    lines: Dict[Tuple[str, str], Set[int]] = field(default_factory=dict)

    def get(self, path: str, side: str) -> Set[int]:
        return self.lines.get((path, side), set())


def allowed_lines(chunk: Chunk) -> AllowedLines:
    """Read the rows of a chunk. Only lines the model may comment on count.

    New side: added and unchanged lines. Old side: removed lines.
    Lines after "Repeated for context" belong to an earlier chunk and are
    not allowed here (the prompt also tells the model to skip them).
    """
    result = AllowedLines(files=list(chunk.files))
    path: Optional[str] = None
    repeated = False
    for row in chunk.text.split("\n"):
        heading = FILE_HEADING.match(row)
        if heading:
            path, repeated = heading.group("path"), False
            continue
        if row.startswith("@@"):
            repeated = False
            continue
        if row + "\n" == REPEAT_NOTE:
            repeated = True
            continue
        if row + "\n" == CONTINUE_NOTE:
            repeated = False
            continue
        match = ROW.match(row)
        if not match or path is None or repeated:
            continue
        kind = match.group("kind")
        old, new = match.group("old").strip(), match.group("new").strip()
        if kind in ("+", " ") and new:
            result.lines.setdefault((path, "new"), set()).add(int(new))
        elif kind == "-" and old:
            result.lines.setdefault((path, "old"), set()).add(int(old))
    return result


def extract_json(text: str) -> dict:
    """Find the JSON object in an answer. Raises FindingsError."""
    stripped = (text or "").strip()
    if not stripped:
        raise FindingsError("The answer is empty.")
    candidates = [stripped]
    fenced = FENCE.match(stripped)
    if fenced:
        candidates.append(fenced.group(1).strip())
    first, last = stripped.find("{"), stripped.rfind("}")
    if 0 <= first < last:
        candidates.append(stripped[first:last + 1])
    last_error = "The answer is not JSON."
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (ValueError, RecursionError) as error:
            last_error = f"The answer is not valid JSON ({_short(error)})."
            continue
        if not isinstance(data, dict):
            raise FindingsError("The JSON answer is not an object.")
        return data
    raise FindingsError(last_error)


def _short(error: Exception) -> str:
    return clean(str(error))[:80]


def _label(value: object, limit: int = 60) -> str:
    text = clean(" ".join(str(value).split()))
    return text if len(text) <= limit else text[:limit] + "..."


class _Reject(Exception):
    """One finding is invalid. The text says why."""


def _need_text(item: dict, name: str, limit: int, counter: List[int]) -> str:
    value = item.get(name)
    if not isinstance(value, str):
        raise _Reject(f"'{name}' is missing or not text")
    return _text(value, name, limit, counter)


def _maybe_text(item: dict, name: str, limit: int, counter: List[int]) -> str:
    value = item.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _Reject(f"'{name}' is not text")
    if not value.strip():
        return ""  # an empty optional field means "nothing to say"
    return _text(value, name, limit, counter)


def _text(value: str, name: str, limit: int, counter: List[int]) -> str:
    value = clean(value).strip()
    if name == "title":
        value = " ".join(value.split())
    if not value:
        raise _Reject(f"'{name}' is empty")
    if len(value) > limit:
        value = value[:limit - len(SHORTENED)] + SHORTENED
        counter[0] += 1
    return value


def _number(item: dict, name: str, optional: bool = False) -> Optional[int]:
    value = item.get(name)
    if value is None and optional:
        return None
    # bool is a kind of int in Python, and "12" or 12.0 are not integers
    if not isinstance(value, int) or isinstance(value, bool):
        raise _Reject(f"'{name}' is missing or not a whole number")
    if not 1 <= value <= MAX_LINE_NUMBER:
        raise _Reject(f"'{name}' ({value}) is out of range")
    return value


def _check_item(
    section: str, item: object, allowed: AllowedLines, number: int,
    counter: List[int],
) -> Finding:
    if not isinstance(item, dict):
        raise _Reject("the finding is not an object")
    limits = TEXT_LIMITS
    path = item.get("file")
    if not isinstance(path, str) or not path:
        raise _Reject("'file' is missing or not text")
    if path not in allowed.files:
        raise _Reject("file is not part of this chunk")
    category = _need_text(item, "category", 30, counter).lower()
    if category not in SECTIONS[section]:
        raise _Reject(
            f"category '{_label(category, 30)}' is not allowed in "
            f"'{section}' (allowed: {', '.join(SECTIONS[section])})"
        )
    severity = _need_text(item, "severity", 10, counter).lower()
    if severity not in SEVERITIES:
        raise _Reject(f"severity '{_label(severity, 10)}' is not valid")
    title = _need_text(item, "title", limits["title"], counter)
    problem = _need_text(item, "problem", limits["problem"], counter)
    impact = _maybe_text(item, "impact", limits["impact"], counter)
    fix = _maybe_text(item, "fix", limits["fix"], counter)
    fix_code = _maybe_text(item, "fix_code", limits["fix_code"], counter)
    if section == "bugs":
        for name, value in (("impact", impact), ("fix", fix)):
            if not value:
                raise _Reject(f"a bug needs '{name}'")

    side = item.get("side")
    if side is None:
        side = "new"
    if side not in SIDES:
        raise _Reject("'side' must be 'new' or 'old'")
    line = _number(item, "line")
    end_line = _number(item, "end_line", optional=True) or line
    if end_line < line:
        raise _Reject("'end_line' is before 'line'")
    if end_line - line + 1 > MAX_LINE_RANGE:
        raise _Reject(f"the line range is longer than {MAX_LINE_RANGE}")
    shown = allowed.get(path, side)
    missing = [n for n in range(line, end_line + 1) if n not in shown]
    if missing:
        raise _Reject(
            f"line {missing[0]} ({side} file) is not a line shown in this "
            "chunk"
        )
    return Finding(
        section, category, severity, path, line, end_line, side, title,
        problem, impact, fix, fix_code, number,
    )


def finding_key(finding: Finding) -> tuple:
    """Two findings with the same key are the same finding."""
    return (
        finding.file, finding.side, finding.line, finding.end_line,
        finding.category, " ".join(finding.title.lower().split()),
    )


def parse_review_answer(
    text: str,
    allowed: AllowedLines,
    chunk_number: int = 0,
    seen: Optional[Set[tuple]] = None,
) -> ParsedAnswer:
    """Read one answer. Never raises: problems are stored in the result.

    `seen` holds the keys of earlier findings, so a finding repeated in
    another chunk (for example in overlapping context) counts only once.
    """
    parsed = ParsedAnswer(chunk_number)
    seen = set() if seen is None else seen
    try:
        data = extract_json(text)
    except FindingsError as error:
        parsed.error = str(error)
        parsed.excerpt = clean((text or "")[:EXCERPT_CHARS]).strip()
        return parsed

    present = [name for name in SECTIONS if name in data]
    if not present:
        parsed.error = (
            "The JSON has none of the lists 'bugs', 'improvements', 'style'."
        )
        parsed.excerpt = clean(json.dumps(data)[:EXCERPT_CHARS])
        return parsed
    for name in SECTIONS:
        if name not in data:
            parsed.warnings.append(f"The list '{name}' is missing.")
    extra = [_label(k, 30) for k in data if k not in SECTIONS]
    if extra:
        parsed.warnings.append(f"Unknown keys ignored: {', '.join(extra[:5])}")

    shortened = [0]
    accepted = 0
    for name in present:
        items = data[name]
        if not isinstance(items, list):
            parsed.rejected.append(
                Rejected(chunk_number, name, "the list is not a list", name)
            )
            continue
        for item in items:
            if accepted + len(parsed.rejected) >= MAX_FINDINGS_PER_ANSWER:
                parsed.rejected.append(Rejected(
                    chunk_number, name,
                    f"more than {MAX_FINDINGS_PER_ANSWER} findings; the "
                    "rest are ignored", "-",
                ))
                break
            try:
                found = _check_item(
                    name, item, allowed, chunk_number, shortened
                )
            except _Reject as why:
                label = "-"
                if isinstance(item, dict):
                    label = _label(
                        f"{item.get('file')}:{item.get('line')} "
                        f"{item.get('title', '')}"
                    )
                parsed.rejected.append(
                    Rejected(chunk_number, name, str(why), label)
                )
                continue
            key = finding_key(found)
            if key in seen:
                parsed.duplicates += 1
                continue
            seen.add(key)
            parsed.findings.append(found)
            accepted += 1
    if shortened[0]:
        parsed.warnings.append(f"{shortened[0]} long text(s) were shortened.")
    return parsed
