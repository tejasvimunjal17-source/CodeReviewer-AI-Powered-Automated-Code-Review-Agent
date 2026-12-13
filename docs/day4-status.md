# Day 4 Status - Reliability, Security and End-to-End Integration

## Objectives
A. End-to-end flow: PR -> parse -> chunk -> Gemini.
B. Reliable Gemini responses. C. Reliable diff processing.
D. Security (prompt injection, secrets, logs). E. Error handling and logging.

## Implementation
- `prompts/code_review_prompt.txt` (prompt version 2): bug detection versus
  style. Six categories; three answer sections (BUGS AND RISKS = must fix,
  IMPROVEMENTS (RECOMMENDED), STYLE SUGGESTIONS = optional); bugs first;
  no guessing; impact must be explained; no invented line numbers; code,
  comments, file names and description are untrusted.
- `app/safety.py` (new): hides secrets, masks log text.
- `app/llm_client.py`: retries (busy server, network, rate limit, one retry
  for time-out), `Retry-After` support (max 30 s), strict response checks,
  safe token counts, long answers shortened.
- `app/reviewer.py`: secrets hidden before sending; lists files not reviewed.
- `app/formatter.py`: shorter output for huge PRs, clearer review summary.
- `app/prompt_engine.py`: reminder line after the untrusted block.
- `main.py`: `--debug`, masked logging, short message for unexpected errors
  (exit code 2), Ctrl+C exit code 130.

## Files
Created: `app/safety.py`, `tests/test_day4.py`, `docs/day4-status.md`.
Modified: `app/llm_client.py`, `app/reviewer.py`, `app/formatter.py`,
`app/prompt_engine.py`, `main.py`, `tests/test_day3.py` (adapted, no test
removed), `tests/test_integration.py` (extra fake PRs), `README.md`,
`docs/prompt_engineering.md`.

## Bugs fixed
1. A token count that was not a number crashed the report.
2. No retry for temporary Gemini errors.
3. Secrets in code were sent to Google.
4. Unexpected bugs printed a full traceback.
5. A huge PR printed one line per chunk.
6. The summary did not say which files were not reviewed.
7. Log lines could show secrets.

## Technical decisions
- Still `requests`, no new dependency (Termux friendly).
- Retries: 2 waits (4 s, 12 s). Quota errors are never retried.
- Secret hiding is pattern based; it is a safety net, not a guarantee.

## Security improvements
Secret redaction before sending, masked logs (also in tracebacks), error
text cleaned of control characters and keys, random untrusted markers plus
a reminder after them, no traceback by default.

## Test results (simulated, offline)
Full suite: **112 tests, 0 failed, 0 skipped** (Python 3.13 in the workspace).
- Day 1: 12, Day 2: 18, Day 3: 20, integration: 6 (all still pass).
- Day 4: 56 new tests (10 of them check the prompt text) (no test counted twice; a test checks unique ids).

Covered: full PR-to-Gemini flow with real PyGithub against a fake GitHub
server and a fake Gemini server, several files, empty/binary files, malformed
and cut-off patches (800 random damaged patches), a ~3000-line diff chunked
with no line lost, line-number checks, Gemini time-out, rate limit, 5xx,
invalid response shapes, prompt-injection prompt layout, missing settings.

## Not tested live
- Real GitHub API and real Gemini API (Pending live verification).
- Real model behaviour against prompt injection.
- Python 3.14 and Termux (Pending live verification).
- The earlier real-git large-diff script (Day 2) was not re-run: it needs a
  local git repository that is not in this workspace.

## Limitations
- Prompt quality is checked by text tests only. A real model may still
  mix up bugs and style. A live test with real Gemini answers is pending.
- Secret patterns do not cover every secret type.
- Each chunk is reviewed alone. Answer is still free text (Day 5).
- Comments are not posted to GitHub yet (Day 6).

## Suggestions for Day 5 (not started)
Ask Gemini for JSON, validate it, check each finding's file and line against
`commentable_lines`, and drop or flag findings with invalid lines.

## Commit message
Day 4: Refine code review prompts and improve review reliability
