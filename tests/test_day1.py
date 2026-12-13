"""Offline tests. They use fake GitHub objects and need no token.

They check our own logic only. The live run in the README is still needed
to prove that the real GitHub connection works.
"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests
from github import (
    BadCredentialsException,
    GithubException,
    RateLimitExceededException,
    UnknownObjectException,
)

import main
from app.config import load_config
from app.errors import CodeReviewerError, translate_github_error
from app.formatter import format_report
from app.github_client import GitHubClient
from app.pr_fetcher import fetch_pull_request


def fake_client(diff="diff --git a/app.py b/app.py\n+print('hi')\n"):
    repo = SimpleNamespace(
        full_name="me/demo",
        description=None,
        default_branch="main",
        language="Python",
        private=False,
        html_url="https://github.com/me/demo",
    )
    changed = SimpleNamespace(
        filename="app.py",
        previous_filename=None,
        status="modified",
        additions=1,
        deletions=0,
        patch="@@ -0,0 +1 @@\n+print('hi')",
    )
    pr = SimpleNamespace(
        number=1,
        title="Add greeting",
        body=None,
        user=SimpleNamespace(login="me"),
        head=SimpleNamespace(label="me:feature", ref="feature"),
        base=SimpleNamespace(ref="main"),
        state="open",
        merged=False,
        html_url="https://github.com/me/demo/pull/1",
        changed_files=1,
        get_files=lambda: [changed],
    )
    client = MagicMock()
    client.get_repository.return_value = repo
    client.get_pull_request.return_value = pr
    client.get_raw_diff.return_value = diff
    return client


@patch("app.config.load_dotenv")
class ConfigTests(unittest.TestCase):
    ENV = {
        "GITHUB_TOKEN": "dummy-value",
        "GITHUB_REPOSITORY": "me/demo",
        "PR_NUMBER": "1",
    }

    def test_valid_settings(self, _):
        with patch.dict(os.environ, self.ENV, clear=True):
            config = load_config()
        self.assertEqual((config.repository, config.pr_number), ("me/demo", 1))
        self.assertNotIn("dummy-value", repr(config))

    def test_missing_token(self, _):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(CodeReviewerError, "GITHUB_TOKEN"):
                load_config("me/demo", "1")

    def test_bad_repository(self, _):
        with patch.dict(os.environ, self.ENV, clear=True):
            for value in ("demo", "https://github.com/me/demo", "", "a/b/c"):
                with self.assertRaisesRegex(CodeReviewerError, "repository"):
                    load_config(repository=value)

    def test_dot_names_and_bad_token(self, _):
        with patch.dict(os.environ, self.ENV, clear=True):
            for value in ("me/.", "me/.."):
                with self.assertRaisesRegex(CodeReviewerError, "repository"):
                    load_config(repository=value)
        for token in ("two words", "\u201cquoted\u201d"):
            env = dict(self.ENV, GITHUB_TOKEN=token)
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(CodeReviewerError, "unusual"):
                    load_config()

    def test_bad_pr_number(self, _):
        with patch.dict(os.environ, self.ENV, clear=True):
            for value in ("abc", "0", "-3", "1.5", ""):
                with self.assertRaisesRegex(CodeReviewerError, "PR number"):
                    load_config(pr_number=value)


class ErrorTests(unittest.TestCase):
    def check(self, error, expected):
        message = str(translate_github_error(error, "Thing was not found."))
        self.assertIn(expected, message)

    def test_messages(self):
        data = {"message": "boom"}
        self.check(BadCredentialsException(401, data), "Authentication")
        self.check(UnknownObjectException(404, data), "not found")
        self.check(RateLimitExceededException(403, data), "rate limit")
        self.check(GithubException(403, data), "Access denied")
        self.check(GithubException(500, data), "GitHub API error (500)")


class FetchTests(unittest.TestCase):
    def test_fetch_and_report(self):
        data = fetch_pull_request(fake_client(), "me/demo", 1)
        report = format_report(data)
        for text in ("Add greeting", "me:feature", "app.py", "+print('hi')"):
            self.assertIn(text, report)

    def test_large_diff_falls_back_to_patches(self):
        data = fetch_pull_request(fake_client(diff=None), "me/demo", 1)
        report = format_report(data)
        self.assertIn("too large", report)
        self.assertIn("@@ -0,0 +1 @@", report)

    def test_control_characters_are_removed(self):
        data = fetch_pull_request(fake_client(), "me/demo", 1)
        data.title = "bad\x1b[2Jtitle"
        self.assertNotIn("\x1b", format_report(data))


@patch("app.github_client.Github")
class RawDiffTests(unittest.TestCase):
    def get(self, status, content=b"", headers=None):
        response = SimpleNamespace(
            status_code=status, content=content, headers=headers or {}
        )
        with patch("app.github_client.requests.get", return_value=response):
            return GitHubClient("dummy-value").get_raw_diff("me/demo", 1)

    def test_success_and_too_large(self, _):
        self.assertEqual(self.get(200, b"diff"), "diff")
        self.assertIsNone(self.get(406))

    def test_failures(self, _):
        for status in (401, 404, 500):
            with self.assertRaises(CodeReviewerError):
                self.get(status)
        with self.assertRaisesRegex(CodeReviewerError, "rate limit"):
            self.get(403, headers={"X-RateLimit-Remaining": "0"})
        with self.assertRaisesRegex(CodeReviewerError, "rate limit"):
            self.get(403, headers={"Retry-After": "60"})


class MainTests(unittest.TestCase):
    def test_network_error_returns_exit_code_1(self):
        failure = requests.exceptions.ConnectionError()
        with patch("main.run", side_effect=failure):
            with self.assertLogs(level="ERROR"):
                self.assertEqual(main.main([]), 1)


if __name__ == "__main__":
    unittest.main()
