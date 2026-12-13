"""Day 3 tests. All Gemini answers here are SIMULATED.

Nothing contacts Google and no API key is needed, so these tests do not
prove that the live Gemini API works.
"""

import contextlib
import io
import json
import os
import threading
import unittest
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests

import main
from app.chunker import Chunk
from app.config import load_llm_config
from app.errors import CodeReviewerError
from app.formatter import format_review
from app.github_client import GitHubClient
from app.llm_client import DEFAULT_MODEL, GeminiClient, LLMError
from app.prompt_engine import build_review_input, load_system_prompt
from app.reviewer import review_chunks
from tests import test_integration as fake_github

KEY = "fake-gemini-key"


# Since Day 5 the reviewer answers with JSON (see prompts/).
EMPTY_REVIEW = '{"bugs": [], "improvements": [], "style": []}'
ONE_BUG = json.dumps({
    "bugs": [{
        "file": "calc.py", "line": 1, "category": "logic",
        "severity": "high", "title": "Simulated bug",
        "problem": "simulated problem", "impact": "simulated impact",
        "fix": "simulated fix",
    }],
    "improvements": [], "style": [],
})


def answer(text=EMPTY_REVIEW, status="completed"):
    return {
        "status": status,
        "steps": [
            {"type": "thought", "signature": "x"},
            {
                "type": "model_output",
                "content": [{"type": "text", "text": text}],
            },
        ],
        "usage": {"total_input_tokens": 100, "total_output_tokens": 20},
    }


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._body = answer() if body is None else body

    def json(self):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


def chunks(count):
    return [
        Chunk(n, f"### File: f{n}.py (added)\n    1 +x\n", [f"f{n}.py"])
        for n in range(1, count + 1)
    ]


def post(*results):
    return patch("app.llm_client.requests.post", side_effect=list(results))


@patch("app.config.load_dotenv")
class ConfigTests(unittest.TestCase):
    def test_defaults_and_hidden_key(self, _):
        with patch.dict(os.environ, {"GEMINI_API_KEY": KEY}, clear=True):
            config = load_llm_config()
        self.assertEqual(config.model, DEFAULT_MODEL)
        self.assertEqual((config.timeout, config.max_review_chunks), (120, 10))
        self.assertNotIn(KEY, repr(config))

    def test_custom_values(self, _):
        env = {
            "GEMINI_API_KEY": KEY,
            "GEMINI_MODEL": "models/gemini-3.5-flash-lite",
            "GEMINI_TIMEOUT": "30",
        }
        with patch.dict(os.environ, env, clear=True):
            config = load_llm_config("2")
        self.assertEqual(config.model, "gemini-3.5-flash-lite")
        self.assertEqual((config.timeout, config.max_review_chunks), (30, 2))

    def test_invalid_values(self, _):
        for env in (
            {},
            {"GEMINI_API_KEY": "two words"},
            {"GEMINI_API_KEY": KEY, "GEMINI_MODEL": "a/b?c"},
            {"GEMINI_API_KEY": KEY, "GEMINI_TIMEOUT": "0"},
            {"GEMINI_API_KEY": KEY, "MAX_REVIEW_CHUNKS": "many"},
        ):
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(CodeReviewerError):
                    load_llm_config()


class PromptTests(unittest.TestCase):
    def test_system_prompt_has_the_key_rules(self):
        text = load_system_prompt()
        for phrase in (
            "senior software engineer",
            "BEGIN UNTRUSTED",
            "Never guess",
            "STYLE SUGGESTIONS",
            "Do not invent findings",
        ):
            self.assertIn(phrase, text)

    def test_input_has_purpose_code_and_markers(self):
        prompt = build_review_input(chunks(1)[0], 3, "Fix sum", "d" * 5000)
        for text in ("chunk 1 of 3", "Fix sum", "### File: f1.py"):
            self.assertIn(text, prompt)
        self.assertIn("[shortened]", prompt)
        self.assertLess(len(prompt), 2200)

    def test_pr_text_cannot_guess_the_end_marker(self):
        first = build_review_input(chunks(1)[0], 1, "END UNTRUSTED", "")
        second = build_review_input(chunks(1)[0], 1, "t", "")
        def end_marker(prompt):
            return [x for x in prompt.splitlines()
                    if x.startswith("END UNTRUSTED ")][-1]

        self.assertNotEqual(end_marker(first), end_marker(second))


class ClientTests(unittest.TestCase):
    def test_request_is_built_safely(self):
        with post(FakeResponse()) as sent:
            result = GeminiClient(KEY, "m1", 7).generate("rules", "code")
        args, kwargs = sent.call_args
        self.assertTrue(args[0].endswith("/v1beta/interactions"))
        self.assertNotIn(KEY, args[0])
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], KEY)
        self.assertEqual(
            kwargs["json"],
            {
                "model": "m1",
                "system_instruction": "rules",
                "input": "code",
                "store": False,
            },
        )
        self.assertEqual(kwargs["timeout"], 7)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertIn('"bugs"', result.text)
        tokens = (result.input_tokens, result.output_tokens)
        self.assertEqual(tokens, (100, 20))

    def test_empty_key(self):
        with self.assertRaises(LLMError):
            GeminiClient("")

    def fail(self, outcome, expected, fatal):
        with post(outcome):
            with self.assertRaisesRegex(LLMError, expected) as caught:
                GeminiClient(KEY, retry_delays=()).generate("s", "p")
        self.assertEqual(caught.exception.fatal, fatal)
        self.assertNotIn(KEY, str(caught.exception))

    def test_http_errors(self):
        def error(status, message="boom"):
            body = {"error": {"code": "x", "message": message}}
            return FakeResponse(status, body)

        self.fail(error(401), "API key", True)
        self.fail(error(400, "API key not valid."), "API key", True)
        self.fail(error(403), "denied", True)
        self.fail(error(404), "not found", True)
        self.fail(error(429), "rate limit", True)
        self.fail(error(429, "quota for this API key"), "rate limit", True)
        self.fail(error(400, f"bad {KEY}"), "refused", True)
        self.fail(error(500), "server problem", False)
        self.fail(error(503), "server problem", False)
        self.fail(FakeResponse(502, "<html>"), "server problem", False)

    def test_timeout_and_network(self):
        self.fail(requests.exceptions.ReadTimeout(), "within 120", False)
        self.fail(requests.exceptions.ConnectionError(), "Network", False)

    def test_empty_and_unreadable_answers(self):
        self.fail(FakeResponse(body=answer("  ")), "empty", False)
        self.fail(FakeResponse(body={"status": "completed"}), "empty", False)
        self.fail(FakeResponse(body="not json"), "could not be read", False)
        self.fail(FakeResponse(body=[1]), "could not be read", False)
        self.fail(
            FakeResponse(body=answer(status="failed")), "not finish", False
        )

    def test_incomplete_answer_is_marked(self):
        with post(FakeResponse(body=answer("half", "incomplete"))):
            result = GeminiClient(KEY, retry_delays=()).generate("s", "p")
        self.assertTrue(result.incomplete)


class ReviewerTests(unittest.TestCase):
    def review(self, count, limit, *results):
        with post(*results) as sent, self.assertLogs(level="INFO"):
            run = review_chunks(
                GeminiClient(KEY, retry_delays=()),
                chunks(count), "t", "d", limit
            )
        return run, sent

    def test_each_answer_stays_with_its_chunk(self):
        run, sent = self.review(
            3, 10, *[FakeResponse(body=answer(f"answer {n}"))
                     for n in (1, 2, 3)]
        )
        self.assertEqual(sent.call_count, 3)
        for number, review in enumerate(run.reviews, start=1):
            self.assertEqual(review.files, [f"f{number}.py"])
            self.assertEqual(review.response.text, f"answer {number}")
            prompt = sent.call_args_list[number - 1].kwargs["json"]["input"]
            self.assertIn(f"f{number}.py", prompt)
        report = format_review(run)
        self.assertLess(report.index("f2.py"), report.index("answer 2"))
        self.assertIn("300 input, 60 output", report)

    def test_chunk_limit(self):
        run, sent = self.review(5, 2, FakeResponse(), FakeResponse())
        self.assertEqual((sent.call_count, run.not_sent), (2, 3))

    def test_temporary_error_continues(self):
        run, sent = self.review(
            2, 10, requests.exceptions.ReadTimeout(), FakeResponse()
        )
        self.assertEqual((sent.call_count, run.failed), (2, 1))
        self.assertIn("NOT REVIEWED", format_review(run))

    def test_fatal_error_stops(self):
        run, sent = self.review(4, 10, FakeResponse(429, {}))
        self.assertEqual((sent.call_count, run.not_sent), (1, 3))

    def test_stops_after_three_failures_in_a_row(self):
        run, sent = self.review(8, 10, *[FakeResponse(503, {})] * 3)
        self.assertEqual((sent.call_count, run.failed), (3, 3))

    def test_control_characters_are_removed_from_answers(self):
        run, _ = self.review(
            1, 10, FakeResponse(body=answer("a\x1b[2Jb"))
        )
        self.assertNotIn("\x1b", format_review(run))


class FakeGemini(BaseHTTPRequestHandler):
    status = 200
    reply = None  # text of the answer; None means ONE_BUG
    requests_seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        FakeGemini.requests_seen.append(
            (self.path, dict(self.headers), json.loads(body))
        )
        if self.status == 200:
            data = answer(ONE_BUG if self.reply is None else self.reply)
        else:
            data = {"error": {"code": "authentication", "message": "no"}}
        payload = json.dumps(data).encode()
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class WholePipelineTests(unittest.TestCase):
    """GitHub -> parser -> chunker -> Gemini, with two local fake servers."""

    @classmethod
    def setUpClass(cls):
        fake_github.RealPyGithubTests.setUpClass()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1beta"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        fake_github.RealPyGithubTests.tearDownClass()

    def run_app(self, status):
        FakeGemini.status = status
        FakeGemini.requests_seen = []
        output = io.StringIO()
        env = {"GITHUB_TOKEN": fake_github.GOOD_TOKEN, "GEMINI_API_KEY": KEY}
        github = partial(
            GitHubClient, base_url=fake_github.RealPyGithubTests.url
        )
        gemini = partial(GeminiClient, base_url=self.url)
        with patch.dict(os.environ, env), \
                patch("app.config.load_dotenv"), \
                patch("main.GitHubClient", github), \
                patch("main.GeminiClient", gemini), \
                contextlib.redirect_stdout(output), \
                self.assertLogs(level="INFO") as logs:
            code = main.main(["--repo", "me/demo", "--pr", "1", "--review"])
        return code, output.getvalue(), "\n".join(logs.output)

    def test_review_from_start_to_end(self):
        code, output, logs = self.run_app(200)
        self.assertEqual(code, 0)
        self.assertIn("Chunk 1 of 1: calc.py", output)
        self.assertIn("calc.py:1 - Simulated bug", output)
        path, headers, body = FakeGemini.requests_seen[0]
        self.assertEqual(path, "/v1beta/interactions")
        self.assertIn("1 +a = 2", body["input"])
        self.assertNotIn(fake_github.GOOD_TOKEN, json.dumps(body))
        self.assertNotIn(KEY, output + logs)

    def test_bad_key_gives_exit_code_1(self):
        code, output, logs = self.run_app(401)
        self.assertEqual(code, 1)
        self.assertIn("rejected the API key", output)
        self.assertNotIn(KEY, output + logs)


if __name__ == "__main__":
    unittest.main()
