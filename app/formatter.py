"""Turn fetched data into readable terminal text."""

from typing import List

from app.chunker import ChunkResult
from app.findings import SECTION_TITLES, SECTIONS, Finding
from app.pr_fetcher import PullRequestData
from app.reviewer import ReviewRun
from app.safety import clean, mask, redact

LINE = "=" * 60
MAX_LISTED_CHUNKS = 30  # a huge PR must not flood the screen
MAX_LISTED_FILES = 20


def build_patch_text(data: PullRequestData) -> str:
    """Join the per-file patches (used when the full diff is unavailable)."""
    parts = []
    for item in data.files:
        patch = item.patch or "(GitHub provided no text patch for this file)"
        parts.append(f"--- File: {item.path}\n{patch}")
    return "\n\n".join(parts)


def format_report(data: PullRequestData, show_diff: bool = True) -> str:
    """Build the full report as one string."""
    repo = data.repository
    lines = [
        LINE,
        "REPOSITORY",
        LINE,
        f"Name           : {repo.full_name}",
        f"Description    : {repo.description or '-'}",
        f"Visibility     : {'Private' if repo.private else 'Public'}",
        f"Main language  : {repo.language}",
        f"Default branch : {repo.default_branch}",
        f"URL            : {repo.url}",
        "",
        LINE,
        f"PULL REQUEST #{data.number}",
        LINE,
        f"Title          : {data.title}",
        f"Author         : {data.author}",
        f"State          : {data.state}",
        f"Source branch  : {data.source_branch}",
        f"Target branch  : {data.target_branch}",
        f"URL            : {data.url}",
        "Description    :",
        data.description or "(no description)",
        "",
        LINE,
        f"CHANGED FILES ({data.total_changed_files})",
        LINE,
    ]
    for item in data.files:
        name = item.path
        if item.previous_path:
            name = f"{item.previous_path} -> {item.path}"
        note = "" if item.patch else "  [no text patch]"
        lines.append(
            f"{item.status:<9} +{item.additions} -{item.deletions}  "
            f"{name}{note}"
        )
    if len(data.files) < data.total_changed_files:
        lines.append(
            f"WARNING: GitHub returned only {len(data.files)} of "
            f"{data.total_changed_files} files."
        )

    if show_diff:
        lines += ["", LINE, "CODE DIFF", LINE]
        if data.diff is None:
            lines.append(
                "NOTE: The full diff is too large for GitHub to generate. "
                "Showing per-file patches instead."
            )
            lines.append(build_patch_text(data))
        else:
            lines.append(data.diff or "(the diff is empty)")

    return clean("\n".join(lines))


def format_chunks(result: ChunkResult, max_tokens: int) -> str:
    """Summarise how the diff was split."""
    lines = [
        "",
        LINE,
        f"CHUNKS ({len(result.chunks)}, limit {max_tokens} tokens each)",
        LINE,
    ]
    for chunk in result.chunks[:MAX_LISTED_CHUNKS]:
        lines.append(
            f"Chunk {chunk.number}: about {chunk.estimated_tokens} tokens - "
            f"{', '.join(chunk.files)}"
        )
    if len(result.chunks) > MAX_LISTED_CHUNKS:
        lines.append(
            f"... and {len(result.chunks) - MAX_LISTED_CHUNKS} more chunks"
        )
    if result.long_lines:
        lines.append(f"Very long lines shown in parts: {result.long_lines}")
    if result.skipped:
        lines.append("Files skipped or incomplete:")
        shown = result.skipped[:MAX_LISTED_FILES]
        lines += [f"  {item.path}: {item.reason}" for item in shown]
        if len(result.skipped) > len(shown):
            lines.append(f"  ... and {len(result.skipped) - len(shown)} more")
    return clean("\n".join(lines))


SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
MAX_LISTED_FINDINGS = 60  # per section, so a huge review stays readable
MAX_LISTED_REJECTED = 20


def _format_finding(number: int, item: Finding) -> List[str]:
    where = f"{item.file}:{item.line}"
    if item.end_line != item.line:
        where += f"-{item.end_line}"
    if item.side == "old":
        where += " (removed line)"
    lines = [
        f"{number}. [{item.severity.upper()}] [{item.category}] {where}"
        f" - {item.title}  (chunk {item.chunk_number})",
        f"   Problem: {item.problem}",
    ]
    if item.impact:
        lines.append(f"   Why it matters: {item.impact}")
    if item.fix:
        lines.append(f"   Suggested fix: {item.fix}")
    if item.fix_code:
        lines.append("   Suggested code:")
        lines += [f"     | {row}" for row in item.fix_code.split("\n")]
    return lines


def _format_section(name: str, findings: List[Finding]) -> List[str]:
    chosen = [f for f in findings if f.section == name]
    chosen.sort(
        key=lambda f: (SEVERITY_ORDER[f.severity], f.file, f.line, f.title)
    )
    lines = ["", f"{SECTION_TITLES[name]} - {len(chosen)}"]
    if not chosen:
        lines.append("None found.")
    for number, item in enumerate(chosen[:MAX_LISTED_FINDINGS], start=1):
        lines += _format_finding(number, item)
    if len(chosen) > MAX_LISTED_FINDINGS:
        lines.append(
            f"... and {len(chosen) - MAX_LISTED_FINDINGS} more findings"
        )
    return lines


def format_review(run: ReviewRun) -> str:
    """Show checked findings in three sections, then everything that went
    wrong, so a reader never mistakes a failed review for a clean one."""
    lines = ["", LINE, "AI CODE REVIEW (checked findings - still verify "
             "every point)", LINE]
    if not run.total_chunks:
        lines.append("There is no code to review.")
    findings = run.findings
    counts = {n: sum(f.section == n for f in findings) for n in SECTIONS}
    if run.reviews:
        lines.append(
            f"Accepted findings: {len(findings)} (bugs {counts['bugs']}, "
            f"improvements {counts['improvements']}, "
            f"style {counts['style']})"
        )
        lines.append(
            f"Rejected findings: {len(run.rejected)}, "
            f"duplicates dropped: {run.duplicates}"
        )
    for name in SECTIONS:
        if run.reviews:
            lines += _format_section(name, findings)

    lines += ["", "REVIEW DETAILS"]
    for review in run.reviews:
        head = (
            f"--- Chunk {review.chunk_number} of {run.total_chunks}: "
            f"{', '.join(review.files)}"
        )
        if review.error:
            lines += [head, f"NOT REVIEWED: {review.error}"]
            continue
        parsed = review.parsed
        if not parsed.readable:
            lines += [
                head,
                f"ANSWER NOT READABLE: {parsed.error}",
                "This chunk counts as NOT reviewed. Start of the answer "
                "(untrusted text):",
                f"  {parsed.excerpt or '(empty)'}",
            ]
            continue
        lines.append(
            f"{head} -> {len(parsed.findings)} accepted, "
            f"{len(parsed.rejected)} rejected"
        )
        lines += [f"WARNING: {text}" for text in parsed.warnings]

    rejected = run.rejected
    if rejected:
        lines += ["", f"REJECTED FINDINGS ({len(rejected)}) - not shown "
                  "above because they failed the checks:"]
        for item in rejected[:MAX_LISTED_REJECTED]:
            lines.append(
                f"  chunk {item.chunk_number}, {item.section}: "
                f"{item.label} - {item.reason}"
            )
        if len(rejected) > MAX_LISTED_REJECTED:
            lines.append(
                f"  ... and {len(rejected) - MAX_LISTED_REJECTED} more"
            )

    answered = [r.response for r in run.reviews if r.response]
    usable = sum(1 for r in run.reviews if r.usable)
    lines += [
        "",
        f"Chunks reviewed: {usable} of {run.total_chunks} "
        f"(failed: {run.failed}, unreadable: {run.unreadable}, "
        f"not sent: {run.not_sent})",
        f"Tokens used: {sum(r.input_tokens for r in answered)} input, "
        f"{sum(r.output_tokens for r in answered)} output",
    ]
    if run.redactions:
        lines.append(f"Secrets hidden before sending: {run.redactions}")
    if run.unreviewed_files:
        names = run.unreviewed_files[:MAX_LISTED_FILES]
        extra = len(run.unreviewed_files) - len(names)
        lines.append(
            f"Files NOT fully reviewed ({len(run.unreviewed_files)}): "
            + ", ".join(names)
            + (f" ... and {extra} more" if extra else "")
        )
    if run.skipped_files:
        lines.append(
            f"Files with no usable patch ({len(run.skipped_files)}), "
            "never sent:"
        )
        shown = run.skipped_files[:MAX_LISTED_FILES]
        lines += [f"  {item.path}: {item.reason}" for item in shown]
        if len(run.skipped_files) > len(shown):
            more = len(run.skipped_files) - len(shown)
            lines.append(f"  ... and {more} more")
    # AI text may repeat a secret: hide it in the report too.
    return mask(redact(clean("\n".join(lines)))[0])
