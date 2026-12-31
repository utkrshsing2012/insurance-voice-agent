"""The only file that talks to an AI provider.

Every provider we use accepts the same OpenAI-style request, so changing provider
means changing three settings: AI_URL, AI_KEY and AI_MODEL. One model is active
at a time. If it can't answer, we say which one failed and why, and never switch.
"""
import json
import os
import re
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit

import openai

ROOT = Path(__file__).resolve().parent.parent
# Friendly names only. Any other address works too, and is shown as it is.
NAMES = {"generativelanguage.googleapis.com": "Google", "api.groq.com": "Groq", "api.anthropic.com": "Anthropic"}


class Problem(str, Enum):
    MINUTE = "too many requests this minute. Wait a minute, then try again"
    DAY = "daily limit reached. Wait for it to reset, or switch model"
    LIMIT = "limit reached. The provider didn't say which one"
    CREDIT = "out of credit. Add credit, or switch model"
    SETTINGS = "settings problem"
    FAULT = "temporary fault. Try again"


class ModelUnavailable(Exception):
    """The AI couldn't answer. Not the customer's fault, so not a failed try."""

    def __init__(self, message: str, problem: Problem | None = None):
        super().__init__(message)
        self.problem = problem


@dataclass(frozen=True)
class Answer:
    form: dict
    model: str
    seconds: float
    tokens_in: int = 0
    tokens_out: int = 0


def setting(name: str) -> str:
    """Read a setting from the environment, or else from the .env file."""
    if value := os.environ.get(name, "").strip():
        return value
    env = ROOT / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        key, _, value = line.partition("=")
        if key.strip() == name and value.strip():
            return value.strip()
    return ""


def form(**fields) -> dict:
    """An answer format in the strictest style all the providers accept: every field, and no others."""
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def why(status: int, text: str) -> Problem:
    """Sort a refusal into a category, using only what the provider actually said."""
    def says(pattern):
        return re.search(pattern, text, re.I)
    if status == 402 or says(r"insufficient_quota|credit balance|credits? (are|is|have been) (depleted|exhausted)"):
        return Problem.CREDIT
    if status == 429:
        if says(r"per ?day|\b[RT]PD\b|daily"):
            return Problem.DAY
        return Problem.MINUTE if says(r"per ?minute|\b[RT]PM\b") else Problem.LIMIT
    return Problem.FAULT if status >= 500 or status in (408, 409) else Problem.SETTINGS


class AI:
    """One model at one provider."""

    def __init__(self, prefix: str = "AI", timeout: float = 8, http=None):
        names = [f"{prefix}_{part}" for part in ("URL", "KEY", "MODEL")]
        url, key, self.model = values = [setting(n) for n in names]
        if missing := [n for n, value in zip(names, values) if not value]:
            raise SystemExit(f"Missing setting: {', '.join(missing)}. Add it to the .env file, or to your host's settings. "
                             "The README lists the values for each provider.")
        host = urlsplit(url).hostname
        if not host or not url.startswith(("https://", "http://")):
            raise SystemExit(f"{names[0]} must be a full web address starting with https://")
        self.provider, self.settings = NAMES.get(host, host), ", ".join(names)
        self.name = f"{self.provider} {self.model}"
        # We decide what to retry, so the library's own retries are off.
        self.client = openai.OpenAI(base_url=url, api_key=key, timeout=timeout, max_retries=0, http_client=http)

    def fill_in(self, instructions: str, prompt: str, schema: dict) -> Answer:
        """Ask the model to fill in a form. The caller must still check what it wrote."""
        started = time.monotonic()
        try:
            reply = self._send(instructions, prompt, schema)
        except ModelUnavailable as error:
            if error.problem is not Problem.FAULT:
                raise                                    # asking again can't fix a limit or a setting
            reply = self._send(instructions, prompt, schema)
        seconds = time.monotonic() - started
        if reply is None:
            return Answer({}, self.name, seconds)
        try:
            filled = json.loads(reply.choices[0].message.content)
        except (TypeError, ValueError):
            filled = {}                                  # not a form, so it will count as "unclear"
        used = reply.usage
        tokens_in = used.prompt_tokens or 0 if used else 0
        # Some providers leave hidden "thinking" out of the answer's own count, but it is still paid for.
        tokens_out = max(used.completion_tokens or 0, (used.total_tokens or 0) - tokens_in) if used else 0
        return Answer(filled if isinstance(filled, dict) else {}, self.name, seconds, tokens_in, tokens_out)

    def _send(self, instructions, prompt, schema):
        """Send one request. Returns None if the model couldn't produce the form."""
        try:
            reply = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": instructions}, {"role": "user", "content": prompt}],
                response_format={"type": "json_schema",
                                 "json_schema": {"name": "answer", "strict": True, "schema": schema}})
            if not getattr(reply, "choices", None):
                raise self._failed(Problem.FAULT, "unreadable reply")
            return reply
        except openai.APIStatusError as error:
            status, text = error.status_code, error.response.text
            if status == 400 and "json_validate_failed" in text:     # Groq: the model broke the format
                return None
            raise self._failed(why(status, text), f"HTTP {status}") from None
        except openai.APITimeoutError:
            raise self._failed(Problem.FAULT, "no answer in time") from None
        except openai.APIError:
            raise self._failed(Problem.FAULT, "connection problem") from None

    def _failed(self, problem: Problem, detail: str) -> ModelUnavailable:
        """Never includes the provider's own text, which could repeat part of the key."""
        hint = f". Check {self.settings}" if problem is Problem.SETTINGS else ""
        return ModelUnavailable(f"{self.name}: {problem.value}{hint} ({detail})", problem)
