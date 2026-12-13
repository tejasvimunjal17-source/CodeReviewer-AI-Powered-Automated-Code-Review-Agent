# Security and Permissions

## What can write to GitHub
Only `--post`, after a confirmation. Without `--post` the program only
sends read requests (a test checks the fake server log for any write).

## Token permissions (least privilege)
| Token | Permission | Used for |
|---|---|---|
| `GITHUB_TOKEN` | Pull requests: Read-only, Contents: Read-only | reading the PR and the existing comments |
| `GITHUB_WRITE_TOKEN` (optional) | Pull requests: Read and write | only the publishing step |

Limit tokens to ONE test repository and give them a short expiry. If
`GITHUB_WRITE_TOKEN` is empty, `GITHUB_TOKEN` is used for posting and needs
the write permission. Never paste tokens or keys into a chat.

## Safety checks before a comment is posted
1. The finding passed the Day 5 checks (file and line were shown to the AI).
2. It is checked again against the full parsed PR diff: same hunk, correct
   side (RIGHT new line, LEFT removed line). Files with incomplete patches
   are never commented.
3. The PR must be open and its head commit must equal the reviewed commit.
4. Comments that already exist (hidden marker) are skipped.
5. At most `MAX_POST_COMMENTS` per run; bugs first.
6. The user types the PR number (or gives `--yes`).

## Handling of AI text
The AI answer is untrusted. It is never executed. Before it is posted:
HTML `<` is escaped, `@mentions` are broken, images and code fences are
neutralised, control characters are removed, known secret formats become
`[REDACTED]`, registered tokens and keys are masked.

## Secrets
Secrets in reviewed code are hidden before they go to Gemini (Day 4).
Tokens and keys are masked in logs, error messages, the report and the
comment preview. `.env` is in `.gitignore` and is not in the ZIP.

## Failure behaviour
Wrong token or missing permission: stop, nothing else is sent. Rate limit:
one short retry, otherwise stop with a clear message. Network or server
error: the comment is not retried (it may exist); the run continues and
stops after 3 such problems in a row. Run again later: duplicates are
prevented by the hidden marker.

## Limits
Pattern-based secret hiding is not complete. Live GitHub behaviour has not
been tested (only simulated servers).
