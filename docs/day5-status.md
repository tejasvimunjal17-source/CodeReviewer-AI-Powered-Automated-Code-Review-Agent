# Day 5 Status - Structured LLM Response Parsing

## What was implemented
- Prompt version 3 asks Gemini for ONE JSON object with three lists:
  `bugs` (BUGS AND RISKS, must fix), `improvements` (IMPROVEMENTS
  (RECOMMENDED)) and `style` (STYLE SUGGESTIONS, optional). The Day 4 rules
  (bugs first, no guessing, explain the impact, do not invent lines, code is
  untrusted) are unchanged.
- `app/findings.py` (new): finds the JSON in an answer, checks every
  finding, and keeps accepted, rejected and duplicate findings apart.
- `app/reviewer.py`: every answer goes through the parser. Each chunk keeps
  its raw answer and its parsed result. Findings are collected over all
  chunks and repeated ones are dropped.
- `app/formatter.py`: the report shows the three sections separately (most
  serious first), then per-chunk details, rejected findings and totals.
- `main.py`: exit code 1 when a chunk failed or its answer could not be
  read. The report is still printed first.
- Not changed: GitHub fetching, diff parsing and chunking.

## Files
Created: `app/findings.py`, `tests/test_day5.py`, `docs/day5-status.md`.
Modified: `prompts/code_review_prompt.txt`, `app/reviewer.py`,
`app/formatter.py`, `main.py`, `README.md`, `docs/prompt_engineering.md`,
`tests/test_day3.py` and `tests/test_day4.py` (test helpers only, see
"Changes to old tests").

## Structured response format
```
{"bugs": [ {finding}, ... ], "improvements": [ ... ], "style": [ ... ]}
```
Finding fields: `file`, `line`, `end_line` (optional), `side` ("new" or
"old", default "new"), `category`, `severity`, `title`, `problem`, `impact`,
`fix`, `fix_code` (optional).

| List | Allowed categories |
|---|---|
| bugs | logic, runtime, security |
| improvements | performance, maintainability |
| style | style |

Severity: high, medium or low. `impact` and `fix` are required for bugs.

## Validation rules
- JSON: plain, inside Markdown fences, or with text around it. Anything
  else (empty, broken, cut off, not an object) makes the whole answer
  unreadable. At least one of the three lists must exist; a missing list
  only gives a warning.
- Every finding must be an object. Required text fields must be text and
  not empty. `line` and `end_line` must be whole numbers (not "12", 12.0 or
  true). A list that is not a list is rejected.
- Category must belong to its list (a style category in `bugs` is rejected,
  not moved). Severity must be valid. Only upper/lower case and spaces are
  normalised.
- `file` must be exactly one of the files of this chunk.
- Lines must have been shown in this chunk: new side = added and unchanged
  lines, old side = removed lines. Lines under "Repeated for context" are
  not allowed. A range needs every line shown, and at most 20 lines.
- Duplicates (same file, side, lines, category, title) are dropped, also
  across chunks, and counted.
- At most 40 findings per answer. Long texts are shortened and marked.
  Control characters are removed.

## Error handling
- A rejected finding is listed in the report with chunk, label and reason.
  One bad finding never hides the good ones.
- An unreadable answer is shown as "ANSWER NOT READABLE" with a short,
  cleaned start of the answer. The chunk counts as NOT reviewed, its files
  appear in "Files NOT fully reviewed", and the exit code is 1. The other
  chunks continue.
- A bug inside the reader is caught and treated as an unreadable answer.
- The answer is only read as data. No code or command from it is run
  (a test checks that eval, exec, os.system and subprocess are not called).

## Changes to old tests (none removed)
The fake Gemini answers in `tests/test_day3.py` now use the JSON format
(`EMPTY_REVIEW`, `ONE_BUG`, `FakeGemini.reply`), because the old plain text
would now be "unreadable". Two assertions about the old text were changed.
`tests/test_day4.py` imports the new helpers and sets an empty JSON reply
for its fake server. No test was deleted.

## Test results
Full suite: **187 tests collected, 187 passed, 0 failed, 0 skipped**, no
duplicate test IDs (a test checks this). Python 3.13, real PyGithub 2.11.0
source with a placeholder for PyNaCl.

| Group | Tests |
|---|---|
| Day 1 | 12 |
| Day 2 | 18 |
| Day 3 | 20 |
| Day 4 | 56 |
| Day 5 | 75 |
| Integration (real PyGithub, fake GitHub) | 6 |

Types: all are automated, offline tests. The Day 5 end-to-end tests are
mocked integration tests (fake GitHub server + fake Gemini server).
Live Gemini tests: none. Live GitHub tests: none. Termux tests: none.

## Known limitations
- Mocked tests show that OUR reader works. They do not show that real
  Gemini answers in this format or finds real bugs.
- Checking is about form and location, not truth. A well-formed finding can
  still be wrong.
- Only lines inside the diff can be used. A bug that needs a line outside
  the diff is rejected.
- No fallback to free text; an answer in the old format is "unreadable".
- A valid answer inside a cut-off (incomplete) response is accepted with a
  warning only if the JSON itself is complete.
- Findings are not yet saved to a file or published (Day 6).

## Still requires live testing
Real Gemini answers and the JSON format, real GitHub PRs, Termux and Python
3.14.

## Day 6 recommendation (not started)
Post only accepted findings as inline comments. Use `Finding.file`,
`line`, `side` (RIGHT/LEFT) and `end_line`; check again with
`commentable_lines` of the full diff; skip findings already posted.

## Commit message
Day 5: Add structured parsing and validation for AI review findings
