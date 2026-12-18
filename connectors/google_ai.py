"""Google AI Studio: Google's Gemini models (and Gemma) with a key from
https://aistudio.google.com, through the Gemini API's own REST interface
(generativelanguage.googleapis.com/v1beta). Provides the llm capability only.

Quirks worth knowing before editing:
  - The key goes in an x-goog-api-key header, never in the URL, so it can't
    end up in a log line or an error message that quotes the address.
  - Roles are "user" and "model", not "assistant"; a system message goes in
    systemInstruction rather than among the turns.
  - Replies stream as server-sent events with ?alt=sse: `data: {json}`
    lines, each a GenerateContentResponse. There's no [DONE]; the stream
    just ends. A chunk's text is in candidates[0].content.parts[].text.
  - Thinking models (2.5 and later) think before answering. Their thoughts
    aren't sent unless asked for (thinkingConfig.includeThoughts, left
    unset: older models refuse a thinkingConfig), and a part marked
    "thought": true is skipped if one comes anyway.
  - Gemma models here refuse a systemInstruction ("Developer instruction is
    not enabled"), so for them the system message leads the first question.
  - A reply stopped by Google's safety filters arrives as a 200 with no
    text: promptFeedback.blockReason when the question was refused, or a
    finishReason such as SAFETY or PROHIBITED_CONTENT. That's raised as an
    error, saying why, rather than passed on as an empty reply.
  - Refusals are JSON {"error": {"code", "message", "status"}}: 400
    API_KEY_INVALID for a bad key, 429 RESOURCE_EXHAUSTED for the free
    tier's per-minute and per-day limits, 404 for a model it doesn't have.
  - The model list gives no prices, and an AI Studio key may be on the free
    tier or billed, which the API doesn't say. The picker lists the models
    under one heading, without prices.
  - On the free tier Google may use what's sent to improve its products, and
    people may read it (its terms). A billed key's aren't.
  - The setting may list several models, comma-separated: the first
    answers, the others are backups the AI tab tries in turn
    (modules/ai/api.py), as with OpenRouter.
"""

import json
import time

import requests

from .base import LLM, Connector, ConnectorError, Field
from .openrouter import parse_models

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
# Gemma 4's faster model. Google's "gemini-flash-latest" alias didn't answer
# the user's key (2026-11-05).
DEFAULT_MODEL = "gemma-4-26b-a4b-it"
CATALOG_CACHE_S = 30 * 60
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 120
GROUP = "Google AI Studio"
# finishReasons that mean the reply was stopped, not finished.
STOPPED = {"SAFETY": "Google's safety filters", "PROHIBITED_CONTENT": "Google's content rules",
           "BLOCKLIST": "Google's blocklist", "SPII": "Google's personal-information filter",
           "RECITATION": "Google's recitation filter (it repeated a source)",
           "MALFORMED_FUNCTION_CALL": "a malformed reply"}


class GoogleAIConnector(Connector, LLM):
    name = "google_ai"
    title = "Google AI Studio (Gemini)"
    notes = ("A free key is limited per minute and per day; on the free tier Google may use what you send "
             "to improve its products. With billing turned on in AI Studio, you pay Google by the token "
             "and it doesn't.",)
    website = "https://aistudio.google.com"
    fields = (
        Field("api_key", "API key", secret=True, env="GEMINI_API_KEY"),
        Field("model", "Models (comma-separated; the ones after the first are backups)",
              default=DEFAULT_MODEL),
        Field("base_url", "API base URL", default=DEFAULT_BASE_URL),
    )

    def __init__(self, settings: dict):
        key = settings.get("api_key")
        if not key:
            raise ValueError("Google AI Studio API key is empty: enter your key")
        self.models = tuple(dict.fromkeys(_bare(m) for m in parse_models(settings.get("model") or ""))) \
            or (DEFAULT_MODEL,)
        self.model = self.models[0]
        self._base = (settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self._http = requests.Session()
        self._http.headers.update({"x-goog-api-key": key})
        self._catalog: tuple[float, list[dict]] | None = None

    def check(self) -> str:
        have = {m["id"] for m in self._list()}
        # A "-latest" alias (gemini-pro-latest) may answer without being listed.
        missing = [m for m in self.models if m not in have and not m.endswith("-latest")]
        if missing:
            raise ConnectorError("the key works, but Google AI Studio has no model called "
                                 + ", ".join(repr(m) for m in missing))
        return f"key works; model{'s' if len(self.models) > 1 else ''} {', '.join(self.models)}"

    def model_catalog(self) -> list[dict]:
        """The models that write text, for the AI tab's picker, under one
        heading (no prices: the API gives none). Read again every half hour."""
        if self._catalog and time.time() - self._catalog[0] < CATALOG_CACHE_S:
            return self._catalog[1]
        found = sorted(({**m, "free": False, "group": GROUP} for m in self._list()),
                       key=lambda m: m["name"].lower())
        self._catalog = (time.time(), found)
        return found

    def chat(self, messages: list[dict], model: str | None = None):
        model = _bare(model or self.model)
        body = _request(messages, system_allowed=not model.startswith("gemma"))
        url = f"{self._base}/models/{model}:streamGenerateContent?alt=sse"
        try:
            res = self._http.post(url, json=body, stream=True, timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
        except requests.RequestException as e:
            raise ConnectorError(f"Google AI Studio unreachable: {e}") from None
        with res:
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text))
            said = False
            stopped = None
            try:
                for raw in res.iter_lines():
                    line = raw.decode("utf-8", "replace")
                    if not line.startswith("data:"):
                        continue
                    pieces, why = _chunk(line[5:].strip())
                    for piece in pieces:
                        said = True
                        yield piece
                    stopped = why or stopped
            except requests.RequestException as e:
                raise ConnectorError(f"Google AI Studio stopped answering: {e}") from None
            if stopped:
                raise ConnectorError(f"Google AI Studio stopped the reply: {stopped}")
            if not said:
                raise ConnectorError("Google AI Studio sent an empty reply")

    # -- plumbing -----------------------------------------------------------

    def _list(self) -> list[dict]:
        """[{id, name}] for every model that can write a reply."""
        out, token = [], ""
        for _ in range(10):   # pages of up to 1000; a handful in practice
            try:
                res = self._http.get(f"{self._base}/models", params={"pageSize": 1000, "pageToken": token},
                                     timeout=(CONNECT_TIMEOUT_S, 30))
            except requests.RequestException as e:
                raise ConnectorError(f"Google AI Studio unreachable: {e}") from None
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text))
            try:
                body = res.json()
            except ValueError:
                raise ConnectorError("Google AI Studio's model list isn't JSON") from None
            for m in body.get("models") or []:
                mid = _bare(str(m.get("name") or ""))
                if mid and "generateContent" in (m.get("supportedGenerationMethods") or []) \
                        and not _not_text(mid):
                    out.append({"id": mid, "name": str(m.get("displayName") or mid)})
            token = body.get("nextPageToken") or ""
            if not token:
                break
        return out


def _bare(model: str) -> str:
    """A model id without the API's "models/" prefix."""
    return model.strip().removeprefix("models/")


def _not_text(mid: str) -> bool:
    """Models listed for generateContent that don't write text replies:
    image and speech output, embeddings, live audio."""
    return any(w in mid for w in ("-image", "-tts", "embedding", "-live", "native-audio", "aqa"))


def _request(messages: list[dict], system_allowed: bool = True) -> dict:
    """The conversation as the Gemini API takes it: system messages joined
    into systemInstruction, the rest as user and model turns. Without
    `system_allowed` (Gemma) the system text leads the first user turn."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in messages if m["role"] != "system"]
    body = {"contents": contents}
    if system and system_allowed:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    elif system:
        first = next((c for c in contents if c["role"] == "user"), None)
        if first:
            first["parts"][0]["text"] = system + "\n\n" + first["parts"][0]["text"]
        else:
            contents.insert(0, {"role": "user", "parts": [{"text": system}]})
    return body


def _chunk(data: str) -> tuple[list[str], str | None]:
    """(text pieces, why it was stopped or None) from one streamed chunk."""
    try:
        chunk = json.loads(data)
    except ValueError:
        raise ConnectorError("Google AI Studio sent something that isn't JSON") from None
    if chunk.get("error"):
        err = chunk["error"]
        raise ConnectorError(f"Google AI Studio: {err.get('message') if isinstance(err, dict) else err}")
    blocked = (chunk.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        return [], f"the question was refused ({blocked})"
    candidates = chunk.get("candidates") or [{}]
    first = candidates[0]
    pieces = [p["text"] for p in (first.get("content") or {}).get("parts") or []
              if isinstance(p.get("text"), str) and p["text"] and not p.get("thought")]
    reason = first.get("finishReason")
    return pieces, (f"{STOPPED[reason]} ({reason})" if reason in STOPPED else None)


def _error_text(status: int, text: str) -> str:
    """Google's own explanation of a refusal: a bad key (400), the free
    tier's limits (429), an unknown model (404)."""
    try:
        err = json.loads(text)
        err = err[0] if isinstance(err, list) and err else err
        message = (err.get("error") or {}).get("message") or ""
    except (ValueError, AttributeError, TypeError):
        message = text.strip()[:200]
    return f"Google AI Studio refused ({status}): {message[:300] or 'no reason given'}"

