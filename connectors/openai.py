"""OpenAI: the GPT models (the ones behind ChatGPT) with a key from
https://platform.openai.com, through the Responses API
(api.openai.com/v1/responses), the one every current model is on.
Provides the llm capability only.

Quirks worth knowing before editing:
  - A ChatGPT subscription doesn't include the API: the key is billed
    separately, by the token, from platform.openai.com.
  - System messages go in "instructions"; the turns in "input" as
    {"role": "user"|"assistant", "content": text}.
  - "store": false, so OpenAI doesn't keep the reply for later retrieval.
  - Replies stream as server-sent events: `event: name` then `data: {json}`,
    each with a "type". Text comes in response.output_text.delta events.
    The stream ends after response.completed (or response.incomplete or
    response.failed); there may be no [DONE].
  - A model that declines streams response.refusal.delta instead of text;
    that's raised as an error, with its words. response.incomplete with
    reason max_output_tokens is a reply cut short, still passed on; with
    content_filter it's raised.
  - Refusals are JSON {"error": {"message", "type", "code"}}: 401 for a
    bad key, 429 for rate limits or no credit (insufficient_quota), 404 for
    a model the key can't use.
  - The model list is just ids: no names, no prices, and it includes
    speech, image, embedding and moderation models, left out here. The
    picker lists the text ones under one heading; dated snapshots
    (gpt-...-2026-03-05) are left out of it too, though they work when
    typed in the Models setting.
  - The setting may list several models, comma-separated: the first
    answers, the others are backups the AI tab tries in turn
    (modules/ai/api.py), as with OpenRouter.
"""

import json
import re
import time

import requests

from .base import LLM, Connector, ConnectorError, Field
from .openrouter import parse_models

DEFAULT_BASE_URL = "https://api.openai.com/v1"
# "Near-Astra performance at a lower cost" (OpenAI's model page, 2026-11).
DEFAULT_MODEL = "gpt-6.1-sol"
CATALOG_CACHE_S = 30 * 60
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 120
GROUP = "OpenAI"
TEXT_FAMILIES = ("gpt-", "chatgpt-", "o1", "o3", "o4")
NOT_TEXT = ("audio", "realtime", "tts", "transcribe", "image", "search", "embedding", "moderation",
            "instruct", "computer-use", "dall-e", "whisper", "sora")
SNAPSHOT = re.compile(r"-\d{4}-\d{2}-\d{2}$")


class OpenAIConnector(Connector, LLM):
    name = "openai"
    title = "OpenAI (ChatGPT models)"
    notes = ("Billed by the token to your OpenAI API account (platform.openai.com), separately from any "
             "ChatGPT subscription. OpenAI doesn't train on what you send through the API.",)
    website = "https://platform.openai.com"
    fields = (
        Field("api_key", "API key", secret=True, env="OPENAI_API_KEY"),
        Field("model", "Models (comma-separated; the ones after the first are backups)",
              default=DEFAULT_MODEL),
        Field("base_url", "API base URL", default=DEFAULT_BASE_URL),
    )

    def __init__(self, settings: dict):
        key = settings.get("api_key")
        if not key:
            raise ValueError("OpenAI API key is empty: enter your key")
        self.models = tuple(dict.fromkeys(parse_models(settings.get("model") or ""))) or (DEFAULT_MODEL,)
        self.model = self.models[0]
        self._base = (settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self._http = requests.Session()
        self._http.headers.update({"Authorization": f"Bearer {key}"})
        self._catalog: tuple[float, list[str]] | None = None

    def check(self) -> str:
        have = set(self._ids())
        missing = [m for m in self.models if m not in have]
        if missing:
            raise ConnectorError("the key works, but OpenAI has no model called "
                                 + ", ".join(repr(m) for m in missing))
        return f"key works; model{'s' if len(self.models) > 1 else ''} {', '.join(self.models)}"

    def model_catalog(self) -> list[dict]:
        """OpenAI's text models for the AI tab's picker, under one heading,
        by id (the list has no names or prices). Read again every half hour."""
        return [{"id": mid, "name": mid, "free": False, "group": GROUP}
                for mid in sorted(self._ids()) if _is_text(mid) and not SNAPSHOT.search(mid)]

    def chat(self, messages: list[dict], model: str | None = None):
        body = _request(messages, model or self.model)
        try:
            res = self._http.post(self._base + "/responses", json=body, stream=True,
                                  timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
        except requests.RequestException as e:
            raise ConnectorError(f"OpenAI unreachable: {e}") from None
        with res:
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text))
            said, refusal = False, []
            try:
                for raw in res.iter_lines():
                    line = raw.decode("utf-8", "replace")
                    if not line.startswith("data:"):
                        continue          # event names and blank separators
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    kind, text = _event(data)
                    if kind == "refusal":
                        refusal.append(text)
                    elif text:
                        said = True
                        yield text
            except requests.RequestException as e:
                raise ConnectorError(f"OpenAI stopped answering: {e}") from None
            if refusal:
                words = "".join(refusal).strip()
                raise ConnectorError("OpenAI's model declined to answer" + (f": {words[:300]}" if words else ""))
            if not said:
                raise ConnectorError("OpenAI sent an empty reply")

    # -- plumbing -----------------------------------------------------------

    def _ids(self) -> list[str]:
        """Every model id the key can use, kept for half an hour."""
        if self._catalog and time.time() - self._catalog[0] < CATALOG_CACHE_S:
            return self._catalog[1]
        try:
            res = self._http.get(self._base + "/models", timeout=(CONNECT_TIMEOUT_S, 30))
        except requests.RequestException as e:
            raise ConnectorError(f"OpenAI unreachable: {e}") from None
        if res.status_code != 200:
            raise ConnectorError(_error_text(res.status_code, res.text))
        try:
            data = res.json().get("data") or []
        except (ValueError, AttributeError):
            raise ConnectorError("OpenAI's model list isn't JSON") from None
        ids = [m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]]
        self._catalog = (time.time(), ids)
        return ids


def _is_text(mid: str) -> bool:
    """A model that writes text replies, not speech, images or embeddings."""
    return mid.startswith(TEXT_FAMILIES) and not any(w in mid for w in NOT_TEXT)


def _request(messages: list[dict], model: str) -> dict:
    """The conversation as the Responses API takes it: system messages
    joined into "instructions", the rest as user and assistant turns."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [{"role": "assistant" if m["role"] == "assistant" else "user", "content": m["content"]}
             for m in messages if m["role"] != "system" and m["content"]]
    body = {"model": model, "input": turns, "stream": True, "store": False}
    if system:
        body["instructions"] = system
    return body


def _event(data: str) -> tuple[str, str]:
    """("text"|"refusal", its text) from one streamed event; ("", "") for
    the rest. Raises when the reply failed or was filtered."""
    try:
        event = json.loads(data)
    except ValueError:
        raise ConnectorError("OpenAI sent something that isn't JSON") from None
    kind = event.get("type")
    if kind == "response.output_text.delta":
        return "text", event.get("delta") or ""
    if kind == "response.refusal.delta":
        return "refusal", event.get("delta") or ""
    if kind == "response.failed":
        err = (event.get("response") or {}).get("error") or {}
        raise ConnectorError(f"OpenAI: {err.get('message') or err.get('code') or 'the reply failed'}")
    if kind == "response.incomplete":
        reason = ((event.get("response") or {}).get("incomplete_details") or {}).get("reason")
        if reason and reason != "max_output_tokens":
            raise ConnectorError(f"OpenAI stopped the reply ({reason})")
    if kind == "error":
        err = event.get("error") if isinstance(event.get("error"), dict) else event
        raise ConnectorError(f"OpenAI: {err.get('message') or err.get('code') or 'an error'}")
    return "", ""


def _error_text(status: int, text: str) -> str:
    """OpenAI's own explanation of a refusal: a bad key (401), rate limits or
    no credit (429), a model the key can't use (404)."""
    try:
        err = json.loads(text).get("error") or {}
        message = err.get("message") or err.get("code") or ""
    except (ValueError, AttributeError):
        message = text.strip()[:200]
    return f"OpenAI refused ({status}): {message[:300] or 'no reason given'}"
