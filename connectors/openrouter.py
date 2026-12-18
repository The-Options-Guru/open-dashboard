"""OpenRouter: one key for many AI models (https://openrouter.ai), through
its OpenAI-style chat completions API. Provides the llm capability only.

Quirks worth knowing before editing:
  - Replies stream as server-sent events: `data: {json}` lines, `: ...`
    comment lines while the model is still working (keep-alives), and
    `data: [DONE]` at the end. A failure part way through arrives as a
    chunk carrying "error" instead of choices, after a 200.
  - The event stream is UTF-8 but says no charset, so requests would decode
    it as Latin-1; lines are decoded here instead.
  - Reasoning models stream their reasoning in `delta.reasoning` before the
    answer. It's asked to be left out ("reasoning": {"exclude": true}), and
    ignored if it comes anyway; only `delta.content` is the reply.
  - `:free` models cost nothing but are rate-limited per minute and per day
    (HTTP 429), and their providers may keep what is sent to them. A free
    model's shared pool also runs dry upstream at busy times: the message
    is then just "Provider returned error", and the real reason is in
    error.metadata.raw.
  - The connection's model setting may list several, comma-separated: the
    first answers, the others are backups the AI tab tries in turn
    (modules/ai/api.py). OpenRouter's own "models" fallback isn't used: it
    can't see a model that goes quiet after a 200, nor one whose error comes
    mid-stream, and those are how free models usually fail.
  - For a model with a small context (8k tokens or less) OpenRouter by
    default cuts the middle out of a request that's too long, without
    saying so. "transforms": [] turns that off: such a request fails, with
    OpenRouter's message, rather than reaching the model with part of the
    data or the chat missing.
"""

import json
import re
import time

import requests

from .base import LLM, Connector, ConnectorError, Field

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
# The models offered on the AI tab's picker, read again after this long.
CATALOG_CACHE_S = 30 * 60
CONNECT_TIMEOUT_S = 10
# Longest silence allowed mid-reply. Keep-alive comments count as activity,
# so this only trips when the provider has really gone quiet.
READ_TIMEOUT_S = 120


class OpenRouterConnector(Connector, LLM):
    name = "openrouter"
    title = "OpenRouter (AI)"
    notes = ("Free models are limited per minute and per day; paid ones bill your OpenRouter account "
             "by the token. Full detail on the AI tab sends several times as many tokens a question.",)
    website = "https://openrouter.ai"
    fields = (
        Field("api_key", "API key", secret=True, env="OPENROUTER_API_KEY"),
        Field("model", "Models (comma-separated; the ones after the first are backups)",
              default=DEFAULT_MODEL),
        Field("base_url", "API base URL", default=DEFAULT_BASE_URL),
    )

    def __init__(self, settings: dict):
        key = settings.get("api_key")
        if not key:
            raise ValueError("OpenRouter API key is empty: enter your key")
        self.models = tuple(dict.fromkeys(parse_models(settings.get("model") or ""))) or (DEFAULT_MODEL,)
        self.model = self.models[0]
        self._base = (settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self._http = requests.Session()
        self._http.headers.update({"Authorization": f"Bearer {key}"})
        self._catalog: tuple[float, list[dict]] | None = None

    def check(self) -> str:
        key = self._get("/key").get("data") or {}
        models = {m.get("id") for m in self._get("/models").get("data") or []}
        missing = [m for m in self.models if m not in models]
        if missing:
            raise ConnectorError("the key works, but OpenRouter has no model called "
                                 + ", ".join(repr(m) for m in missing))
        limit = key.get("limit")
        return (f"key works; model{'s' if len(self.models) > 1 else ''} {', '.join(self.models)}"
                + (f"; ${key.get('usage', 0):.2f} of ${limit:.2f} used" if limit else ""))

    def model_catalog(self) -> list[dict]:
        """OpenRouter's text models by name, for the AI tab's picker. Prices
        come per token; they're given here per million. Routers priced -1
        (it depends on the model they pick) are left out: there's no price
        to show. Read again every half hour."""
        if self._catalog and time.time() - self._catalog[0] < CATALOG_CACHE_S:
            return self._catalog[1]
        found = []
        for m in self._get("/models").get("data") or []:
            mid, price = m.get("id"), m.get("pricing") or {}
            # Text out only: music and image models are listed too.
            if not isinstance(mid, str) or \
                    (m.get("architecture") or {}).get("output_modalities", ["text"]) != ["text"]:
                continue
            try:
                prompt, completion = float(price.get("prompt")), float(price.get("completion"))
            except (TypeError, ValueError):
                continue
            if prompt < 0 or completion < 0:
                continue
            free = mid.endswith(":free") or (prompt == 0 and completion == 0)
            found.append({"id": mid, "name": str(m.get("name") or mid), "free": free,
                          "prompt": 0.0 if free else round(prompt * 1e6, 4),
                          "completion": 0.0 if free else round(completion * 1e6, 4)})
        found.sort(key=lambda m: m["name"].lower())
        self._catalog = (time.time(), found)
        return found

    def chat(self, messages: list[dict], model: str | None = None):
        body = {"model": model or self.model, "messages": messages, "stream": True,
                "reasoning": {"exclude": True}, "transforms": []}
        try:
            res = self._http.post(self._base + "/chat/completions", json=body, stream=True,
                                  timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
        except requests.RequestException as e:
            raise ConnectorError(f"OpenRouter unreachable: {e}") from None
        with res:
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text))
            try:
                for raw in res.iter_lines():
                    line = raw.decode("utf-8", "replace")
                    if not line.startswith("data:"):
                        continue          # blank separators and keep-alive comments
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    piece = _content(data)
                    if piece:
                        yield piece
            except requests.RequestException as e:
                raise ConnectorError(f"OpenRouter stopped answering: {e}") from None

    # -- plumbing -----------------------------------------------------------

    def _get(self, path: str) -> dict:
        try:
            res = self._http.get(self._base + path, timeout=(CONNECT_TIMEOUT_S, 30))
        except requests.RequestException as e:
            raise ConnectorError(f"OpenRouter unreachable: {e}") from None
        if res.status_code != 200:
            raise ConnectorError(_error_text(res.status_code, res.text))
        try:
            return res.json()
        except ValueError:
            raise ConnectorError(f"OpenRouter {path}: not JSON") from None


def parse_models(text: str) -> list[str]:
    """The model ids in a setting: separated by commas, spaces or new lines."""
    return [m for m in re.split(r"[\s,]+", text) if m]


def _content(data: str) -> str:
    """The reply text in one streamed chunk; raises on an error chunk."""
    try:
        chunk = json.loads(data)
    except ValueError:
        raise ConnectorError("OpenRouter sent something that isn't JSON") from None
    if chunk.get("error"):
        raise ConnectorError(f"OpenRouter: {_reason(chunk['error'])}")
    choices = chunk.get("choices") or [{}]
    return (choices[0].get("delta") or {}).get("content") or ""


def _error_text(status: int, text: str) -> str:
    """OpenRouter's own explanation of a refusal, e.g. a bad key (401), no
    credit (402) or a free model's rate limit (429)."""
    try:
        message = _reason(json.loads(text).get("error") or {})
    except (ValueError, AttributeError):
        message = text.strip()[:200]
    return f"OpenRouter refused ({status}): {message or 'no reason given'}"


def _reason(err) -> str:
    """The most useful line of an OpenRouter error: the upstream provider's
    own words when OpenRouter only says the provider failed."""
    if not isinstance(err, dict):
        return str(err)
    raw = (err.get("metadata") or {}).get("raw") if isinstance(err.get("metadata"), dict) else None
    if isinstance(raw, str) and raw.strip():
        return raw.strip()[:300]
    return err.get("message") or ""
