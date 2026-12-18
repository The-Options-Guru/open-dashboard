"""Anthropic: the Claude models with a key from https://console.anthropic.com,
through the Claude API's Messages endpoint (api.anthropic.com/v1/messages).
Provides the llm capability only.

Quirks worth knowing before editing:
  - The key goes in an x-api-key header, with an anthropic-version header
    (2023-06-01, the API's only version) on every request.
  - Roles are "user" and "assistant"; system messages go in the top-level
    "system" field, not among the turns.
  - max_tokens is required. The model list gives each model's own ceiling
    (max_tokens); a reply may use up to MAX_TOKENS of it.
  - Replies stream as server-sent events: `event: name` then `data: {json}`.
    Text arrives in content_block_delta events whose delta is a text_delta;
    thinking_delta and signature_delta are the model's thinking, left out.
    `ping` events are keep-alives. A failure part way through arrives as an
    `error` event (overloaded_error at busy times) after a 200.
  - Newer models can decline a request with a 200: message_delta then
    carries stop_reason "refusal" (and stop_details saying why). That's
    raised as an error rather than passed on as a cut-off reply. Claude
    Opus 5 and later and Fable decline more often (safety classifiers), so
    they're asked to fall back server-side to the model Anthropic
    recommends ("fallbacks": "default", a beta). If the API refuses that
    setting, the question is sent again without it.
  - Refusals are JSON {"type": "error", "error": {"type", "message"}}: 401
    for a bad key, 400 for no credit, 404 for a model it doesn't have, 429
    for rate limits, 529 when Anthropic is overloaded.
  - The model list gives no prices. The picker lists the models under one
    heading, without prices; anthropic.com/pricing has them.
  - The setting may list several models, comma-separated: the first
    answers, the others are backups the AI tab tries in turn
    (modules/ai/api.py), as with OpenRouter.
"""

import json
import time

import requests

from .base import LLM, Connector, ConnectorError, Field
from .openrouter import parse_models

DEFAULT_BASE_URL = "https://api.anthropic.com/v1"
# Sonnet rather than Opus: well under half the price a question.
DEFAULT_MODEL = "claude-sonnet-5"
API_VERSION = "2023-06-01"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that may decline (safety classifiers) and can fall back server-side.
FALLBACK_MODELS = ("claude-opus-5", "claude-fable", "claude-mythos")
# The most a reply may run to, and the ceiling assumed for a model the list
# didn't give one for.
MAX_TOKENS = 32000
UNLISTED_MAX_TOKENS = 16000
CATALOG_CACHE_S = 30 * 60
CONNECT_TIMEOUT_S = 10
READ_TIMEOUT_S = 120
GROUP = "Anthropic"


class AnthropicConnector(Connector, LLM):
    name = "anthropic"
    title = "Anthropic (Claude)"
    notes = ("Billed by the token to your Anthropic account (console.anthropic.com); there's no free tier. "
             "Anthropic doesn't train on what you send through the API.",)
    website = "https://console.anthropic.com"
    fields = (
        Field("api_key", "API key", secret=True, env="ANTHROPIC_API_KEY"),
        Field("model", "Models (comma-separated; the ones after the first are backups)",
              default=DEFAULT_MODEL),
        Field("base_url", "API base URL", default=DEFAULT_BASE_URL),
    )

    def __init__(self, settings: dict):
        key = settings.get("api_key")
        if not key:
            raise ValueError("Anthropic API key is empty: enter your key")
        self.models = tuple(dict.fromkeys(parse_models(settings.get("model") or ""))) or (DEFAULT_MODEL,)
        self.model = self.models[0]
        self._base = (settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self._http = requests.Session()
        self._http.headers.update({"x-api-key": key, "anthropic-version": API_VERSION})
        self._catalog: tuple[float, list[dict]] | None = None

    def check(self) -> str:
        have = {m["id"] for m in self._models()}
        missing = [m for m in self.models if m not in have]
        if missing:
            raise ConnectorError("the key works, but Anthropic has no model called "
                                 + ", ".join(repr(m) for m in missing))
        return f"key works; model{'s' if len(self.models) > 1 else ''} {', '.join(self.models)}"

    def model_catalog(self) -> list[dict]:
        """Anthropic's models for the AI tab's picker, under one heading (no
        prices: the API gives none). Read again every half hour."""
        return [{"id": m["id"], "name": m["name"], "free": False, "group": GROUP}
                for m in sorted(self._models(), key=lambda m: m["name"].lower())]

    def chat(self, messages: list[dict], model: str | None = None):
        model = model or self.model
        body = _request(messages, model, self._ceiling(model))
        fallback = model.startswith(FALLBACK_MODELS)
        res = self._post(body, fallback)
        if fallback and res.status_code == 400 and "fallback" in res.text.lower():
            res.close()   # this model or account can't fall back: ask without it
            res = self._post(body, False)
        with res:
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text))
            said = False
            try:
                for raw in res.iter_lines():
                    line = raw.decode("utf-8", "replace")
                    if not line.startswith("data:"):
                        continue          # event names and blank separators
                    piece = _event(line[5:].strip())
                    if piece:
                        said = True
                        yield piece
            except requests.RequestException as e:
                raise ConnectorError(f"Anthropic stopped answering: {e}") from None
            if not said:
                raise ConnectorError("Anthropic sent an empty reply")

    # -- plumbing -----------------------------------------------------------

    def _post(self, body: dict, fallback: bool):
        headers = {"anthropic-beta": FALLBACK_BETA} if fallback else {}
        body = {**body, "fallbacks": "default"} if fallback else body
        try:
            return self._http.post(self._base + "/messages", json=body, headers=headers, stream=True,
                                   timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
        except requests.RequestException as e:
            raise ConnectorError(f"Anthropic unreachable: {e}") from None

    def _ceiling(self, model: str) -> int:
        """How long a reply from `model` may be: its own ceiling, up to
        MAX_TOKENS. A guess when the model list can't be read."""
        try:
            listed = next((m["max_tokens"] for m in self._models() if m["id"] == model), None)
        except ConnectorError:
            listed = None
        return min(MAX_TOKENS, listed or UNLISTED_MAX_TOKENS)

    def _models(self) -> list[dict]:
        """[{id, name, max_tokens}] for every model, kept for half an hour."""
        if self._catalog and time.time() - self._catalog[0] < CATALOG_CACHE_S:
            return self._catalog[1]
        out, after = [], None
        for _ in range(10):   # pages of up to 1000; one in practice
            params = {"limit": 1000, **({"after_id": after} if after else {})}
            try:
                res = self._http.get(self._base + "/models", params=params, timeout=(CONNECT_TIMEOUT_S, 30))
            except requests.RequestException as e:
                raise ConnectorError(f"Anthropic unreachable: {e}") from None
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text))
            try:
                body = res.json()
            except ValueError:
                raise ConnectorError("Anthropic's model list isn't JSON") from None
            for m in body.get("data") or []:
                mid = m.get("id")
                if isinstance(mid, str) and mid:
                    ceiling = m.get("max_tokens")
                    out.append({"id": mid, "name": str(m.get("display_name") or mid),
                                "max_tokens": ceiling if isinstance(ceiling, int) and ceiling > 0 else None})
            after = body.get("last_id")
            if not body.get("has_more") or not after:
                break
        self._catalog = (time.time(), out)
        return out


def _request(messages: list[dict], model: str, max_tokens: int) -> dict:
    """The conversation as the Messages API takes it: system messages joined
    into "system", the rest as user and assistant turns."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [{"role": "assistant" if m["role"] == "assistant" else "user", "content": m["content"]}
             for m in messages if m["role"] != "system" and m["content"]]
    body = {"model": model, "max_tokens": max_tokens, "messages": turns, "stream": True}
    if system:
        body["system"] = system
    return body


def _event(data: str) -> str:
    """The reply text in one streamed event; raises on an error or a refusal."""
    try:
        event = json.loads(data)
    except ValueError:
        raise ConnectorError("Anthropic sent something that isn't JSON") from None
    kind = event.get("type")
    if kind == "content_block_delta":
        delta = event.get("delta") or {}
        return (delta.get("text") or "") if delta.get("type") == "text_delta" else ""
    if kind == "message_delta" and (event.get("delta") or {}).get("stop_reason") == "refusal":
        details = (event.get("delta") or {}).get("stop_details") or event.get("stop_details") or {}
        why = details.get("explanation") or details.get("category")
        raise ConnectorError("Anthropic's model declined to answer" + (f" ({why})" if why else ""))
    if kind == "error":
        err = event.get("error") or {}
        raise ConnectorError(f"Anthropic: {err.get('message') or err.get('type') or 'an error'}")
    return ""


def _error_text(status: int, text: str) -> str:
    """Anthropic's own explanation of a refusal: a bad key (401), no credit
    (400), an unknown model (404), rate limits (429), overloaded (529)."""
    try:
        err = json.loads(text).get("error") or {}
        message = err.get("message") or err.get("type") or ""
    except (ValueError, AttributeError):
        message = text.strip()[:200]
    return f"Anthropic refused ({status}): {message[:300] or 'no reason given'}"
