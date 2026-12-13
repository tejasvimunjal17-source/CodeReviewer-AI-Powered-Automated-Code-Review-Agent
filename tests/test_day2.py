"""Tests for diff parsing and chunking. No network or token is needed."""

import difflib
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.chunker import build_chunks, estimate_tokens
from app.config import load_config
from app.diff_parser import (
    DiffParseError,
    FileDiff,
    parse_files,
    parse_patch,
)
from app.errors import CodeReviewerError
from app.pr_fetcher import ChangedFile
from main import print_chunks

PATCH = (
    "@@ -1,3 +1,3 @@ def total():\n"
    " a = 1\n"
    "-b = 2\n"
    "+b = 3\n"
    " c = 4\n"
    "@@ -10 +10,2 @@\n"
    " end\n"
    "+extra\n"
    "\\ No newline at end of file"
)


def changed(path="calc.py", patch_text=PATCH, added=2, deleted=1):
    return ChangedFile(path, None, "modified", added, deleted, patch_text)


def big_diff(path="big.py", count=300, width=20):
    rows = "".join(f"+line {n} {'x' * width}\n" for n in range(1, count + 1))
    text = f"@@ -0,0 +1,{count} @@\n{rows}"
    return FileDiff(path, None, "added", parse_patch(text))


class ParserTests(unittest.TestCase):
    def test_line_numbers(self):
        first, second = parse_patch(PATCH)
        numbers = [(x.kind, x.old_number, x.new_number) for x in first.lines]
        self.assertEqual(
            numbers,
            [(" ", 1, 1), ("-", 2, None), ("+", None, 2), (" ", 3, 3)],
        )
        self.assertEqual(first.section, "def total():")
        self.assertEqual((second.old_count, second.new_count), (1, 2))
        self.assertEqual(second.lines[-1].new_number, 11)

    def test_commentable_lines(self):
        diffs, _ = parse_files([changed()])
        self.assertEqual(
            diffs[0].commentable_lines("RIGHT"), {1, 2, 3, 10, 11}
        )
        self.assertEqual(diffs[0].commentable_lines("LEFT"), {1, 2, 3, 10})

    def test_code_that_looks_like_diff_markers(self):
        hunk = parse_patch("@@ -1 +1 @@\n--- old\n+++ new")[0]
        self.assertEqual([x.content for x in hunk.lines], ["-- old", "++ new"])

    def test_special_characters_do_not_split_lines(self):
        hunk = parse_patch("@@ -0,0 +1,2 @@\n+a\x0cb c\n+d\n")[0]
        self.assertEqual([x.new_number for x in hunk.lines], [1, 2])

    def test_damaged_patches_are_rejected(self):
        for text in ("hello", "@@ -1,3 +1,3 @@\n a", "@@ -1 +1 @@\n?x"):
            with self.assertRaises(DiffParseError):
                parse_patch(text)

    def test_skipped_files_have_reasons(self):
        diffs, skipped = parse_files(
            [
                changed("logo.png", None, 0, 0),
                changed("huge.json", None, 5, 5),
                changed("cut.py", "@@ -1,9 +1,9 @@\n a"),
                changed(),
            ]
        )
        self.assertEqual([d.path for d in diffs], ["calc.py"])
        self.assertEqual(len(skipped), 3)
        self.assertTrue(all(item.reason for item in skipped))

    def test_incomplete_and_empty_patches_are_reported(self):
        diffs, skipped = parse_files(
            [
                changed("part.py", added=9),
                changed("none.py", "\\ No newline at end of file"),
            ]
        )
        self.assertEqual([d.path for d in diffs], ["part.py"])
        self.assertIn("INCOMPLETE", skipped[0].reason)
        self.assertIn("no hunks", skipped[1].reason)

    def test_random_edits_keep_correct_line_numbers(self):
        rng = random.Random(7)
        for _ in range(200):
            old = [f"v{rng.randrange(9)}" for _ in range(rng.randrange(40))]
            new = list(old)
            for _ in range(rng.randrange(1, 8)):
                spot = rng.randrange(len(new) + 1)
                new[spot:spot + rng.randrange(3)] = ["n"] * rng.randrange(3)
            rows = list(difflib.unified_diff(old, new, lineterm=""))[2:]
            if not rows:
                continue
            for hunk in parse_patch("\n".join(rows)):
                for line in hunk.lines:
                    if line.old_number:
                        self.assertEqual(
                            old[line.old_number - 1], line.content
                        )
                    if line.new_number:
                        self.assertEqual(
                            new[line.new_number - 1], line.content
                        )


class ChunkerTests(unittest.TestCase):
    def test_small_diff_is_one_chunk(self):
        diffs, _ = parse_files([changed("a.py"), changed("b.py")])
        result = build_chunks(diffs)
        self.assertEqual(len(result.chunks), 1)
        self.assertEqual(result.chunks[0].files, ["a.py", "b.py"])

    def test_large_hunk_is_split_without_losing_lines(self):
        result = build_chunks([big_diff()], max_tokens=300)
        self.assertGreater(len(result.chunks), 1)
        for chunk in result.chunks:
            self.assertLessEqual(chunk.estimated_tokens, 300)
            self.assertTrue(chunk.text.startswith("### File: big.py"))
        joined = "".join(chunk.text for chunk in result.chunks)
        for number in range(1, 301):
            self.assertIn(f"+line {number} x", joined)
        self.assertIn("# Repeated for context:", result.chunks[1].text)

    def test_very_long_lines_are_kept_completely(self):
        for long_text in ("abcdefg" * 3000, "\u0928\U0001f600" * 2000):
            patch_text = f"@@ -0,0 +1 @@\n+{long_text}"
            diff = FileDiff("l.txt", None, "added", parse_patch(patch_text))
            result = build_chunks([diff], max_tokens=200)
            self.assertEqual(result.long_lines, 1)
            rebuilt = ""
            for chunk in result.chunks:
                self.assertLessEqual(chunk.estimated_tokens, 200)
                repeated = False
                for row in chunk.text.split("\n"):
                    if row.startswith("#"):
                        repeated = row == "# Repeated for context:"
                    elif row[:13] == "          1 +" and not repeated:
                        rebuilt += row[13:].replace("~more~ ", "", 1)
            self.assertEqual(rebuilt, long_text)

    def test_file_name_cannot_add_lines(self):
        diffs, _ = parse_files([changed("a\n    1     1  fake")])
        text = build_chunks(diffs).chunks[0].text
        self.assertTrue(text.split("\n")[1].startswith("@@"))

    def test_nothing_to_chunk(self):
        self.assertEqual(build_chunks([]).chunks, [])

    def test_wrong_chunk_number(self):
        data = type("Data", (), {"files": [changed()]})()
        with patch("builtins.print"):
            with self.assertRaisesRegex(CodeReviewerError, "no chunk 5"):
                print_chunks(data, 4000, 5)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class RealGitDiffTests(unittest.TestCase):
    """Make real commits and check every parsed line against the files."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")

    def git(self, *args):
        command = [
            "git", "-C", str(self.root),
            "-c", "user.name=t", "-c", "user.email=t@example.com",
            "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
        ]
        done = subprocess.run(
            command + list(args), capture_output=True, check=True
        )
        return done.stdout.decode("utf-8")

    def commit(self, files):
        for name, text in files.items():
            if text is None:
                (self.root / name).unlink()
            else:
                (self.root / name).write_bytes(text.encode("utf-8"))
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")

    def test_modified_added_and_deleted_files(self):
        base = "".join(f"line {n}\n" for n in range(1, 41))
        edited = base.replace("line 3\n", "three\nextra\n")
        edited = edited.replace("line 30\n", "")
        old = {"mod.py": base, "gone.py": "a\nb\n", "end.txt": "x\r\ny"}
        new = {
            "mod.py": edited,
            "gone.py": None,
            "new.py": "first\n\nthird\n",
            "end.txt": "x\r\nz",
        }
        self.commit(old)
        self.commit(new)

        files = []
        for name in new:
            text = self.git("diff", "HEAD~1", "HEAD", "--", name)
            counts = self.git(
                "diff", "--numstat", "HEAD~1", "HEAD", "--", name
            ).split()
            files.append(
                ChangedFile(
                    name, None, "modified", int(counts[0]), int(counts[1]),
                    text[text.index("\n@@") + 1:],
                )
            )
        diffs, skipped = parse_files(files)
        self.assertEqual(skipped, [])
        by_name = {diff.path: diff for diff in diffs}
        self.assertEqual(len(by_name["mod.py"].hunks), 2)
        self.assertEqual(by_name["new.py"].commentable_lines(), {1, 2, 3})
        self.assertEqual(by_name["new.py"].commentable_lines("LEFT"), set())
        self.assertEqual(by_name["gone.py"].commentable_lines(), set())
        self.assertEqual(
            by_name["gone.py"].commentable_lines("LEFT"), {1, 2}
        )

        for diff in diffs:
            before = (old.get(diff.path) or "").split("\n")
            after = (new.get(diff.path) or "").split("\n")
            for hunk in diff.hunks:
                for line in hunk.lines:
                    if line.old_number:
                        self.assertEqual(
                            before[line.old_number - 1], line.content
                        )
                    if line.new_number:
                        self.assertEqual(
                            after[line.new_number - 1], line.content
                        )


    def test_renamed_file_with_a_change(self):
        text = "".join(f"line {n}\n" for n in range(1, 21))
        self.commit({"old.py": text})
        self.commit(
            {"old.py": None, "new.py": text.replace("line 9\n", "nine\n")}
        )
        diff_text = self.git("diff", "-M", "HEAD~1", "HEAD")
        self.assertIn("rename from old.py", diff_text)
        item = ChangedFile(
            "new.py", "old.py", "renamed", 1, 1,
            diff_text[diff_text.index("\n@@") + 1:],
        )
        diffs, skipped = parse_files([item])
        self.assertEqual(skipped, [])
        self.assertIn(9, diffs[0].commentable_lines("RIGHT"))
        self.assertIn(
            "renamed from old.py", build_chunks(diffs).chunks[0].text
        )


@patch("app.config.load_dotenv")
class ChunkSettingTests(unittest.TestCase):
    ENV = {
        "GITHUB_TOKEN": "dummy-value",
        "GITHUB_REPOSITORY": "me/demo",
        "PR_NUMBER": "1",
    }

    def test_default_and_override(self, _):
        with patch.dict(os.environ, self.ENV, clear=True):
            self.assertEqual(load_config().max_chunk_tokens, 4000)
            self.assertEqual(
                load_config(max_tokens="800").max_chunk_tokens, 800
            )

    def test_invalid_values(self, _):
        with patch.dict(os.environ, self.ENV, clear=True):
            for value in ("abc", "10", "-1"):
                with self.assertRaisesRegex(CodeReviewerError, "chunk size"):
                    load_config(max_tokens=value)


if __name__ == "__main__":
    unittest.main()
