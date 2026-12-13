"""Talk to Google Gemini through its official REST API.

This module knows nothing about GitHub. We use REST with `requests` instead
of the google-genai SDK, because the SDK needs packages that are difficult
to install on Android (Termux).
"""

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence, Tuple

import requests

from app.errors import CodeReviewerError
from app.safety import clean

logger = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
API_REVISION = "2026-05-20"
DEFAULT_MODEL = "gemini-3.8-flash"
DEFAULT_TIMEOUT = 120  # seconds
RETRY_DELAYS = (4.0, 12.0)  # seconds to wait before retry 1 and retry 2
MAX_RETRY_AFTER = 30.0  # we never wait longer than this
MAX_ANSWER_CHARS = 20000
SHORTENED_NOTE = "\n[Answer shortened by CodeReviewer]"
QUOTA_CODE = "quota_exceeded"  # a quota will not come back within seconds


class LLMError(CodeReviewerError):
    """A Gemini request failed.

    fatal:       the next request would fail too (wrong key, unknown model,
                 quota), so the whole review should stop.
    retry:       the same request may work a few seconds later.
    timeout:     the failure was a time-out (these are retried only once).
    retry_after: seconds that Gemini asked us to wait, if it said so.
    """

    def __init__(
        self,
        message: str,
        fatal: bool = False,
        retry: bool = False,
        timeout: bool = False,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.fatal = fatal
        self.retry = retry
        self.timeout = timeout
        self.retry_after = retry_after


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    incomplete: bool  # True when Gemini stopped before finishing


def _unreadable() -> LLMError:
    return LLMError("Gemini sent an answer that could not be read.")


def _count(value: Any) -> int:
    """A token count, or 0 when Gemini sent something that is not a count."""
    ok = isinstance(value, int) and not isinstance(value, bool)
    return value if ok and value >= 0 else 0


def _extract(data: Any) -> Tuple[Any, str, int, int]:
    """Check the shape of an answer and pull out status, text and tokens."""
    if not isinstance(data, dict):
        raise _unreadable()
    steps = data.get("steps") or []
    if not isinstance(steps, list):
        raise _unreadable()

    parts = []
    for step in steps:
        if not isinstance(step, dict):
            raise _unreadable()
        if step.get("type") != "model_output":
            continue
        content = step.get("content") or []
        if not isinstance(content, list):
            raise _unreadable()
        for item in content:
            if not isinstance(item, dict):
                raise _unreadable()
            if item.get("type") == "text":
                if not isinstance(item.get("text"), str):
                    raise _unreadable()
                parts.append(item["text"])

    usage = data.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    return (
        data.get("status"),
        "".join(parts).strip(),
        _count(usage.get("total_input_tokens")),
        _count(usage.get("total_output_tokens")),
    )


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        timeout: int = DEFAULT_TIMEOUT,
        base_url: str = BASE_URL,
        retry_delays: Sequence[float] = RETRY_DELAYS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise LLMError("The Gemini API key is empty.", fatal=True)
        self._api_key = api_key
        self.model = model
        self.timeout = timeout
        self._url = f"{base_url}/interactions"
        self._retry_delays = tuple(retry_delays)
        self._sleep = sleep

    def generate(self, system_instruction: str, prompt: str) -> LLMResponse:
        """Send one prompt and return the answer text.

        Temporary problems (busy server, rate limit, time-out) are tried
        again after a short wait. Other problems are reported at once.
        """
        attempt = 0
        while True:
            attempt += 1
            try:
                return self._send(system_instruction, prompt)
            except LLMError as error:
                allowed = 1 + len(self._retry_delays)
                if error.timeout:
                    allowed = min(allowed, 2)
                if not error.retry or attempt >= allowed:
                    raise
                delay = error.retry_after
                if delay is None:
                    delay = self._retry_delays[attempt - 1]
                delay = min(delay, MAX_RETRY_AFTER)
                logger.warning(
                    "%s Trying again in %.0f s (attempt %d of %d).",
                    error,
                    delay,
                    attempt + 1,
                    allowed,
                )
                self._sleep(delay)

    def _send(self, system_instruction: str, prompt: str) -> LLMResponse:
        try:
            response = requests.post(
                self._url,
                # The key goes in a header, never in the URL.
                headers={
                    "x-goog-api-key": self._api_key,
                    "Api-Revision": API_REVISION,
                },
                json={
                    "model": self.model,
                    "system_instruction": system_instruction,
                    "input": prompt,
                    # Ask Google not to keep the code for later retrieval.
                    "store": False,
                },
                timeout=self.timeout,
                # A redirect must not carry the key to another server.
                allow_redirects=False,
            )
        except requests.exceptions.Timeout as error:
            raise LLMError(
                f"Gemini did not answer within {self.timeout} seconds.",
                retry=True,
                timeout=True,
            ) from error
        except requests.exceptions.RequestException as error:
            raise LLMError(
                "Network problem while contacting Gemini "
                f"({type(error).__name__}).",
                retry=True,
            ) from error

        if response.status_code != 200:
            raise self._http_error(response)
        return self._read_answer(response)

    @staticmethod
    def _retry_after(response: requests.Response) -> Optional[float]:
        headers = getattr(response, "headers", None) or {}
        try:
            seconds = float(headers.get("Retry-After"))
        except (TypeError, ValueError):
            return None
        return seconds if seconds >= 0 else None

    def _http_error(self, response: requests.Response) -> LLMError:
        status = response.status_code
        code, detail = "", ""
        try:
            error = response.json()["error"]
            code = str(error.get("code") or error.get("status") or "")
            detail = str(error.get("message") or "")
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        detail = clean(detail.replace(self._api_key, "***"))[:300]
        wait = self._retry_after(response)

        key_problem = status in (400, 403) and "api key" in detail.lower()
        if status == 401 or key_problem:
            return LLMError(
                "Gemini rejected the API key. Check GEMINI_API_KEY in your "
                ".env file.",
                fatal=True,
            )
        if status == 403:
            return LLMError(
                f"Gemini denied access (403): {detail}", fatal=True
            )
        if status == 404:
            return LLMError(
                f"Gemini model '{self.model}' was not found or is not "
                "available to you. Check GEMINI_MODEL.",
                fatal=True,
            )
        if status == 429:
            # Fatal after the retries: the next chunk would hit it too.
            return LLMError(
                "Gemini rate limit or quota reached. Wait and try again. "
                f"{detail}".strip(),
                fatal=True,
                retry=code != QUOTA_CODE,
                retry_after=wait,
            )
        if status >= 500:
            return LLMError(
                f"Gemini server problem ({status}).",
                retry=True,
                retry_after=wait,
            )
        # 400, 402 and others: the same request would fail again.
        return LLMError(
            f"Gemini refused the request ({status} {clean(code)}): {detail}",
            fatal=True,
        )

    def _read_answer(self, response: requests.Response) -> LLMResponse:
        try:
            data = response.json()
        except ValueError as error:
            raise _unreadable() from error
        status, text, input_tokens, output_tokens = _extract(data)

        if status not in ("completed", "incomplete"):
            shown = clean(str(status))[:40]
            raise LLMError(f"Gemini did not finish (status: {shown}).")
        if not text:
            raise LLMError(f"Gemini returned an empty answer ({status}).")
        incomplete = status == "incomplete"
        if len(text) > MAX_ANSWER_CHARS:
            text = text[:MAX_ANSWER_CHARS] + SHORTENED_NOTE
            incomplete = True
        return LLMResponse(text, input_tokens, output_tokens, incomplete)
