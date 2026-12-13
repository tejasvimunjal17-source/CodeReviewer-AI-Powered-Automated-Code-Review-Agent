# CodeReviewer - AI-Powered Automated Code Review Agent

CODE-A-NOVA Artificial Intelligence Internship 2026, Month 3, Project 6.

CodeReviewer will read GitHub Pull Requests, review the code with an LLM and
post inline comments. It is being built over 15 days.

**Current stage: Day 6 - safe inline comments on the Pull Request.**
The tool fetches a PR, reviews it with Gemini, checks the findings and can
publish them as inline comments. Publishing is OFF by default (dry run).

## What Day 1 does

- Signs in to GitHub with a Personal Access Token
- Shows repository information
- Shows PR number, title, description, author, branches and state
- Lists changed files with added and deleted line counts
- Prints the unified code diff (and can save it to a file)
- Shows clear messages for wrong input, bad token and API errors

The tool only **reads** from GitHub. It never changes your repository.

## What Day 2 adds

- Parses each file's patch into hunks and lines
- Records the old and new line number of every line (needed later for
  inline comments)
- Splits large changes into chunks under a token limit
- Splits one very large hunk into parts and repeats 3 lines for context
- Shows a very long line in several parts (marked `~more~`), so no code is
  lost
- Lists any file that was skipped or incomplete, with the reason

**How chunking works:** whole hunks are packed together until the limit is
reached. Tokens are estimated as 1 token for every 3 bytes. This is a
cautious estimate, not the exact count of any model.

Each line in a chunk shows: old line number, new line number, marker, code.

## What Day 3 adds

- `--review` sends each chunk to Google Gemini and prints the answer under
  its chunk number and file names
- The reviewer instructions are in `prompts/code_review_prompt.txt`
- At most 10 chunks are sent per run (change `MAX_REVIEW_CHUNKS`)
- Clear messages for a wrong key, unknown model, time-out, rate limit and
  server errors

### Gemini setup

1. Open Google AI Studio (aistudio.google.com) and create an API key.
2. Put it only in your `.env` file as `GEMINI_API_KEY=`. Never share it.
3. If the default model is not available to you, set `GEMINI_MODEL` to a
   model listed in the Gemini documentation.

### Privacy warning

`--review` sends your code, PR title and description to Google. On Google's
free tier this data may be used to improve Google's products. Use a test
repository. Never review private code or code that contains passwords or
keys unless you are allowed to share it.

No extra Python package is needed: the app calls the Gemini REST API with
`requests`.

## What Day 6 adds

- **Dry run is the default.** `--review` shows a preview of the comments
  and sends NO write request to GitHub.
- **Publishing needs `--post` AND a confirmation.** You must type the PR
  number. (`--yes` skips the question, but only together with `--post`.)
- Only findings that passed the Day 5 checks become comments. Each comment
  is checked again against the full PR diff: correct file, line and side
  (`RIGHT` = new line, `LEFT` = removed line), all lines in one hunk.
- Comments are posted one by one. A hidden marker in each comment lets the
  tool find comments that already exist, so running again never posts the
  same comment twice.
- Before posting, the PR is checked: it must be open and its latest commit
  must be the one that was reviewed (otherwise line numbers could be wrong).
- Clear handling of wrong tokens, missing write permission, rate limits,
  network errors and partial failures.
- Details: `docs/day6-status.md` and `docs/security.md`

## What Day 5 adds

- Gemini now answers in JSON with three lists: `bugs` (must fix),
  `improvements` (recommended) and `style` (optional).
- `app/findings.py` reads each answer as data and checks every finding:
  required fields, correct types, allowed category and severity, and that
  the file and line number really appear in the chunk that was sent.
- Invalid findings are rejected and listed in the report with the reason.
  Nothing is repaired or guessed. Repeated findings are dropped.
- An answer that cannot be read counts as NOT reviewed (exit code 1), and
  the report says so. The program never crashes because of a bad answer.
- The report shows the three sections separately, most serious first.
- Nothing from the AI answer is ever executed.
- Details: `docs/day5-status.md`

## What Day 4 adds

- A refined review prompt: it separates real bugs (logic, runtime,
  security) from recommended improvements (performance, maintainability)
  and optional style points, and asks the model not to guess.
- Gemini errors that may pass (busy server, network problem, rate limit)
  are retried up to 2 times with a short wait. Permanent errors are not.
- Secrets in the reviewed code (GitHub tokens, Google keys, passwords in
  assignments) are replaced by `[REDACTED]` before anything goes to Gemini.
- Log lines and error messages never show your tokens or keys.
- The report lists files that were NOT fully reviewed and files that had
  no usable patch.
- `--debug` shows technical details. Without it, an unexpected bug shows
  one short message and no traceback.
- Details: `docs/day4-status.md`

## Project structure

```
CodeReviewer/
├── app/
│   ├── __init__.py
│   ├── config.py          # reads and checks .env settings
│   ├── errors.py          # friendly error messages
│   ├── github_client.py   # PyGithub and REST API calls
│   ├── pr_fetcher.py      # collects PR data
│   ├── diff_parser.py     # parses patches and line numbers
│   ├── chunker.py         # splits changes into chunks
│   ├── prompt_engine.py   # builds the prompts
│   ├── llm_client.py      # calls the Gemini API
│   ├── reviewer.py        # reviews chunk by chunk
│   ├── safety.py          # hides secrets, masks logs
│   ├── findings.py        # reads and checks AI findings
│   ├── commenter.py       # builds and publishes PR comments
│   └── formatter.py       # prints the report
├── tests/
│   ├── __init__.py
│   ├── test_day1.py
│   ├── test_day2.py
│   ├── test_day3.py
│   ├── test_day4.py
│   ├── test_day5.py
│   ├── test_day6.py
│   └── test_integration.py
├── prompts/
│   └── code_review_prompt.txt
├── docs/
│   ├── prompt_engineering.md
│   ├── day4-status.md
│   ├── day5-status.md
│   ├── day6-status.md
│   └── security.md
├── .env.example
├── .gitignore
├── main.py
├── requirements.txt
└── README.md
```

## Setup on Android (Termux)

You need Python 3.10 or newer. Use a current Termux from F-Droid or GitHub.

```bash
pkg update && pkg upgrade
pkg install python python-pip git nano python-cryptography python-pynacl clang libffi
cd ~/CodeReviewer
python -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -r requirements.txt
```

PyGithub needs `cryptography` and `PyNaCl`, so we install Termux's ready-made
packages. `clang` and `libffi` let pip build the small `cffi` package if
needed. `--system-site-packages` lets the virtual environment see them.

Each time you open Termux again:

```bash
cd ~/CodeReviewer && source .venv/bin/activate
```

On Linux or a cloud shell:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## GitHub authentication (Personal Access Token)

1. In your phone browser open GitHub, then **Settings → Developer settings →
   Personal access tokens → Fine-grained tokens → Generate new token**.
2. Give it a name and a short expiry (for example 30 days).
3. **Repository access:** choose *Only select repositories* and pick your
   test repository.
4. **Permissions:** set *Pull requests* to **Read-only** and *Contents* to
   **Read-only**.
5. Generate the token and copy it.

### A second token for publishing comments (only for `--post`)

Keep `GITHUB_TOKEN` read-only. To publish comments, make a SECOND
fine-grained token for the same test repository only, with
*Pull requests* = **Read and write** (and *Contents* = Read-only, *Metadata*
= Read-only). Put it in `.env` as `GITHUB_WRITE_TOKEN`. It is used only for
the final publishing step. If you leave it empty, `GITHUB_TOKEN` is used, so
that token then needs the write permission.

Classic tokens: `public_repo` (public repositories) or `repo` (private).
Fine-grained tokens are safer because they are limited to one repository.

Then create your settings file:

```bash
cp .env.example .env
nano .env
```

```
GITHUB_TOKEN=paste-your-token-here
GITHUB_REPOSITORY=your-username/your-test-repo
PR_NUMBER=1
GEMINI_API_KEY=paste-your-gemini-key-here
GITHUB_WRITE_TOKEN=
```

Save with `Ctrl+O`, `Enter`, then exit with `Ctrl+X`.

Never share the token or commit `.env`. If it leaks, revoke it on GitHub.

## Run

```bash
python main.py
python main.py --repo owner/repo --pr 5
python main.py --no-diff
python main.py --save-diff pr.diff
python main.py --chunks
python main.py --show-chunk 1
python main.py --chunks --max-tokens 500
python main.py --review
python main.py --review --max-review-chunks 1
python main.py --review --debug
python main.py --review --post
python main.py --review --post --yes
```

### Dry run and publishing

1. **Preview (safe, default).** Nothing is written to GitHub:

   ```bash
   python main.py --repo you/codereviewer-test --pr 1 --review
   ```

   The report ends with `COMMENT PREVIEW - DRY RUN`. It shows every comment
   with its file, line and side, and lists findings that cannot become
   comments, with the reason.

2. **Publish (explicit).** Add `--post`:

   ```bash
   python main.py --repo you/codereviewer-test --pr 1 --review --post
   ```

   You see the comments, then the question
   `Type the PR number (1) to publish, or press Enter to cancel:`.
   Anything except the exact PR number cancels. For scripts and
   GitHub Actions, `--yes` removes the question.

3. **Run it again.** Comments already on the PR are found and skipped
   (`Already on the PR, will not be posted again`).

### Settings (`.env`)

| Setting | Needed for | Meaning |
|---|---|---|
| `GITHUB_TOKEN` | always | token to read the PR (read-only is enough) |
| `GEMINI_API_KEY` | `--review` | Google Gemini key |
| `GITHUB_WRITE_TOKEN` | `--post` (optional) | token with *Pull requests: Read and write*; if empty, `GITHUB_TOKEN` is used |
| `MAX_POST_COMMENTS` | `--post` | most comments per run (default 20); bugs come first |
| `MAX_REVIEW_CHUNKS`, `GEMINI_MODEL`, `GEMINI_TIMEOUT`, `MAX_CHUNK_TOKENS` | review | see `.env.example` |

## Testing

### 1. Offline tests (no token needed)

```bash
python -m unittest -v
```

- `tests/test_day1.py` uses fake objects to test our own logic.
- `tests/test_integration.py` uses the real PyGithub library with a small
  fake GitHub server on your device.
- `tests/test_day6.py` uses a fake GitHub server that also accepts comments,
  so publishing is tested without any real repository.

Neither one contacts GitHub. Only the live checks below do that.

### 2. Make a test Pull Request

1. Create a new repository on GitHub, for example `codereviewer-test`, and
   tick **Add a README**.
2. Add a file `calc.py` with any small function and commit it.
3. Edit `calc.py`, change one line, and choose **Create a new branch for this
   commit and start a pull request**.
4. Create the Pull Request and note its number.

### 3. Live checks

| Check | Command | Expected result |
|---|---|---|
| Sign-in, repository, PR | `python main.py` | `Authenticated as <you>`, then the report |
| Changed files | same | `calc.py` listed with line counts |
| Real diff | same | `diff --git` and `+` / `-` lines |
| Wrong repository | `python main.py --repo you/no-such-repo` | "Repository ... was not found" |
| Wrong PR number | `python main.py --pr 99999` | "Pull Request #99999 was not found" |
| Bad format | `python main.py --pr abc` | "Invalid or missing PR number" |
| Bad token | `GITHUB_TOKEN=wrong python main.py` | "Authentication failed" |

Compare the output with the **Files changed** tab of your Pull Request.

### 4. Day 2 live check

Run `python main.py --show-chunk 1`. The new line numbers must match the
line numbers in the **Files changed** tab of your Pull Request.

### 5. Day 6 live check (use ONLY a throw-away test repository)

1. `python main.py --review` and read the preview. Nothing is posted.
2. `python main.py --review --post`, type the PR number.
3. Open the **Files changed** tab. Each comment must sit on the right line.
   Comments on removed lines appear on the left side.
4. Run step 2 again: no new comments must appear.

### 5b. Day 3 live check

Use a test Pull Request with an obvious mistake, for example a function that
divides by `len(items)` without checking for an empty list. Then run:

```bash
python main.py --review --max-review-chunks 1
```

Expected: an answer under `Chunk 1`, with file names and line numbers that
exist in your Pull Request. Check every point yourself.

## Troubleshooting

- **Authentication failed, but `.env` looks right:** a `GITHUB_TOKEN`
  already set in your shell wins over `.env`. Run `unset GITHUB_TOKEN`.
- **Repository not found:** check the spelling and that your token includes
  this repository.
- **`No module named github`:** run `source .venv/bin/activate` first.

## Known limitations

- For very large PRs GitHub may refuse the full diff; per-file patches are
  shown instead. GitHub may omit patches for binary or large files.
- GitHub lists at most 3000 changed files per PR.
- Rate limits are retried only briefly (2 short waits). Full rate-limit
  handling is planned for Day 7.
- Secret hiding uses patterns. It cannot find every kind of secret, so
  still use a test repository without real secrets.
- The AI may still be wrong. Day 5 only checks that a finding is well formed
  and points to a line that was shown to the model. It cannot check that the
  problem is real. Real Gemini answers have not been tested yet.
- If Gemini does not answer in the JSON format, that chunk is reported as
  not reviewed (there is no fallback to free text).
- Each chunk is reviewed alone, so problems across chunks can be missed.
- Publishing has only been tested against a simulated GitHub server. A live
  test on a throw-away repository is still pending.
- If a network or server error happens while posting, that comment is NOT
  retried (it may already exist). Run the command again: existing comments
  are detected and skipped.
- Comments are not grouped into one GitHub "review". Each is a separate
  inline comment, so one invalid comment cannot block the others.
- Only lines inside the diff can be commented (GitHub rule).
