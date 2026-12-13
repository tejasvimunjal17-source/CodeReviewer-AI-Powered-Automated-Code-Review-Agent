# Day 6 Status - Posting Automated Comments to GitHub PRs

## What was implemented
- `app/commenter.py` (new): builds comments from accepted findings, checks
  them again against the full PR diff, finds comments that already exist,
  publishes them one by one, and prints the preview and the result.
- `app/github_client.py`: new methods `get_pull_state`,
  `list_review_comments` (all pages) and `create_review_comment`; shared
  rate-limit check. Uses `requests`, no new dependency.
- `app/config.py`: `GITHUB_WRITE_TOKEN` (optional) and `MAX_POST_COMMENTS`.
- `app/pr_fetcher.py`: the PR head commit (`head_sha`) is now read.
- `app/formatter.py`: secrets in AI text are hidden in the report too.
- `main.py`: `--post`, `--yes`, dry run by default, confirmation, checks.

## Files
Created: `app/commenter.py`, `tests/test_day6.py`, `docs/day6-status.md`,
`docs/security.md`.
Modified: `app/github_client.py`, `app/config.py`, `app/pr_fetcher.py`,
`app/formatter.py`, `main.py`, `.env.example`, `README.md`.
No old test was changed or removed.

## How it works
1. `--review` runs the review (Days 1-5).
2. Accepted findings only are planned as comments. Side: new line = RIGHT,
   removed line = LEFT. A line range needs all lines in one hunk
   (`start_line`/`start_side` are sent). Files with incomplete patches are
   skipped.
3. Dry run (default): existing comments are read, a preview is printed, no
   write request is sent.
4. `--post`: preview, then the question (type the PR number), or `--yes`.
5. Before writing: the PR must be open and the head commit must be the one
   that was reviewed. Existing comments are read again.
6. Comments are posted one by one with a pause of 1 second.

## Why individual comments (not one GitHub "review")
GitHub's review API refuses the WHOLE review if one comment position is
wrong, and a failed network call cannot tell us if the review was created.
Single comments let us skip one bad comment, report partial failures
exactly, and run again safely. Each comment carries a hidden marker
(`<!-- codereviewer:<id> -->`), so a repeated run never posts it twice.
Retries: only after a rate-limit answer (the comment was not created) and
only once, after at most 30 seconds. Network and server errors are NOT
retried because the comment may exist.

## Error handling
| Situation | Behaviour |
|---|---|
| 401 wrong token | stop, nothing else sent |
| 403 no write permission | stop, tells which permission is needed |
| 404 PR or access | stop |
| 422 position refused | this comment failed, others continue |
| Rate limit | short wait once if <= 30 s, else stop with the wait time |
| Network or 5xx | comment marked uncertain, not retried, stop after 3 in a row |
| PR changed or closed | nothing is posted (exit code 1) |
| Any failure | exit code 1, report lists posted / failed / not attempted |

## Test results (all simulated)
Full suite: **266 tests collected, 266 passed, 0 failed, 0 skipped**, 0
duplicate test IDs. Day 1: 12, Day 2: 18, Day 3: 20, Day 4: 56, Day 5: 75,
Day 6: 79, integration: 6.
Day 6 tests cover: valid comments, new and removed lines, ranges, invalid
positions, rejected findings, duplicates, dry run without writes,
confirmation, missing permission, bad credentials, rate limits, network
errors, partial failures, stale head commit, existing comments (many
pages), secret masking, hostile AI text, and the full workflow (fake
GitHub -> parse -> chunk -> fake Gemini -> check -> comments).

Test types: automated and mocked only. Live GitHub: none. Live Gemini:
none. Termux: none.

## Known limitations
- Never tested against the real GitHub API; comment placement on the real
  "Files changed" tab is unverified.
- Only lines inside the diff can be commented.
- Comments are not a grouped GitHub review, and a comment lost to an
  uncertain network error is only found on the next run.
- Rate-limit handling is basic; full handling is planned for Day 7.
- AI findings may still be wrong. Always read the preview.

## Termux commands
```bash
pkg update && pkg upgrade
pkg install python python-pip git nano python-cryptography python-pynacl clang libffi
cd ~/CodeReviewer
python -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && nano .env
python -m unittest
python main.py --repo you/codereviewer-test --pr 1 --review
python main.py --repo you/codereviewer-test --pr 1 --review --post
```

## Commit message
Day 6: Implement safe automated GitHub PR review comments
