"""Ollama: AI models run by Ollama (https://ollama.com), either on this
computer or in Ollama's cloud. Provides the llm capability only.

Two ways to reach a model, both the same API (/api/chat):
  - The Ollama app on this computer (the default, http://localhost:11434),
    no key. Its models are whatever `ollama pull` fetched; that includes
    cloud ones (names ending ":cloud" or "-cloud"), which it passes on to
    Ollama's cloud once the app is signed in (`ollama signin`).
  - Ollama's cloud directly: base URL https://ollama.com plus an API key
    from ollama.com/settings/keys. Cloud model names there have no
    ":cloud" suffix.
A local model keeps everything on this computer; a cloud one sends the
question and the data with it to Ollama.

Quirks worth knowing before editing:
  - Replies stream as one JSON object a line (not server-sent events):
    {"message": {"content": ...}, "done": false} ... then "done": true. A
    failure arrives as {"error": "..."}, either instead of the stream with
    a non-200 status or as a line part way through.
  - Thinking models stream their reasoning in message.thinking before the
    answer. It's ignored; only message.content is the reply. It isn't
    turned off ("think": false), since some models refuse that.
  - Ollama runs a local model with a short context unless told otherwise,
    and silently drops the start of a prompt that doesn't fit: the
    instructions and the data would go missing without a word. So each
    request asks for a context big enough for it (options.num_ctx), rounded
    up to a power of two so the model isn't reloaded for every size, and
    capped at what the model supports. A request too long for the model
    fails here instead. Cloud models take their own context; num_ctx
    doesn't matter to them.
  - Nothing is sent while a local model loads or reads a long prompt, which
    on a computer without a graphics card can take minutes, hence the long
    read timeout.
  - A cloud model through an app that isn't signed in answers 401. Cloud
    models are retired every few months (410, naming a replacement), and
    the app keeps listing a retired one it pulled; /api/show tells, so the
    connection test uses that rather than the list. The app can use a cloud
    model it never pulled.
"""

import json
import re
import time

import requests

from .base import LLM, Connector, ConnectorError, Field

DEFAULT_BASE_URL = "http://localhost:11434"
CLOUD_BASE_URL = "https://ollama.com"
# The models offered on the AI tab's picker, read again after this long:
# short, since `ollama pull` adds one at any time.
CATALOG_CACHE_S = 60
CONNECT_TIMEOUT_S = 10
# Longest silence allowed mid-reply, which includes loading a local model
# and reading the prompt before the first word.
READ_TIMEOUT_S = 300
# The AI tab picker's headings for Ollama's models.
LOCAL_GROUP = "Local models (Ollama, on this computer)"
CLOUD_GROUP = "Cloud models (Ollama)"
# The context asked of a local model: at least this, more for a long request.
MIN_CONTEXT = 8192
# Room left for the reply on top of the prompt, in tokens.
REPLY_TOKENS = 4096
# Characters per token when guessing a prompt's size; low, so the guess is high.
CHARS_PER_TOKEN = 3


class OllamaConnector(Connector, LLM):
    name = "ollama"
    title = "Ollama (AI)"
    website = "https://ollama.com"
    notes = ("A model on this computer keeps your questions and data on it; a cloud model "
             "(name ending in cloud) sends them to Ollama.",
             "Cloud models count against your Ollama plan's usage limits, and Full detail on the "
             "AI tab sends several times as many tokens a question.")
    fields = (
        Field("model", "Models (comma-separated; the ones after the first are backups)"),
        Field("base_url", "Ollama address (https://ollama.com for the cloud without the app)",
              default=DEFAULT_BASE_URL),
        Field("api_key", "API key (only for https://ollama.com)", secret=True, env="OLLAMA_API_KEY"),
    )

    def __init__(self, settings: dict):
        self.models = tuple(dict.fromkeys(parse_models(settings.get("model") or "")))
        if not self.models:
            raise ValueError("enter a model: one listed by `ollama list`, e.g. qwen3:8b")
        self.model = self.models[0]
        self._base = (settings.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
        if self._base.endswith("/api"):
            self._base = self._base[:-4]
        if not re.match(r"^https?://", self._base):
            raise ValueError(f"the Ollama address must start with http:// or https:// (got {self._base!r})")
        key = (settings.get("api_key") or "").strip()
        if not key and self._base.startswith(CLOUD_BASE_URL):
            raise ValueError("Ollama's cloud needs an API key (ollama.com/settings/keys)")
        self._http = requests.Session()
        if key:
            self._http.headers.update({"Authorization": f"Bearer {key}"})
        self._tags: tuple[float, list[dict]] | None = None

    def check(self) -> str:
        """Asks Ollama about each model (/api/show), which knows cloud ones
        the app never pulled, and says when one is missing or retired."""
        problems = []
        for m in self.models:
            try:
                res = self._http.post(self._base + "/api/show", json={"model": m},
                                      timeout=(CONNECT_TIMEOUT_S, 30))
            except requests.RequestException as e:
                raise ConnectorError(f"Ollama unreachable at {self._base}: {_why(e)}") from None
            if res.status_code == 401:
                raise ConnectorError(_error_text(res.status_code, res.text, m))
            if res.status_code != 200:
                problems.append(f"{m}: {_error_text(res.status_code, res.text, m)}")
        if problems:
            raise ConnectorError("Ollama answers, but " + "; ".join(problems))
        where = "Ollama's cloud answers" if self._cloud else "Ollama answers"
        return f"{where}; model{'s' if len(self.models) > 1 else ''} {', '.join(self.models)}"

    def model_catalog(self) -> list[dict]:
        """The models Ollama has, for the AI tab's picker, under "Local" and
        "Cloud" rather than free and paid: a local model costs nothing, and
        the cloud is paid by plan, not per token."""
        rows = [{"id": m["id"], "name": m["id"], "free": True, "prompt": 0.0, "completion": 0.0,
                 "group": CLOUD_GROUP if m["cloud"] else LOCAL_GROUP} for m in self._installed()]
        return sorted(rows, key=lambda m: m["group"] != LOCAL_GROUP)   # local first

    def chat(self, messages: list[dict], model: str | None = None):
        model = model or self.model
        body = {"model": model, "messages": messages, "stream": True}
        if not self._cloud:
            ctx = self._context_for(model, messages)
            if ctx:
                body["options"] = {"num_ctx": ctx}
        try:
            res = self._http.post(self._base + "/api/chat", json=body, stream=True,
                                  timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
        except requests.RequestException as e:
            raise ConnectorError(f"Ollama unreachable at {self._base}: {_why(e)}") from None
        with res:
            if res.status_code != 200:
                raise ConnectorError(_error_text(res.status_code, res.text, model))
            try:
                for raw in res.iter_lines():
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    piece, done = _content(line, model)
                    if piece:
                        yield piece
                    if done:
                        return
            except requests.RequestException as e:
                raise ConnectorError("Ollama stopped answering: "
                                     + ("no answer in time" if isinstance(e, requests.Timeout) else str(e))) from None

    # -- plumbing -----------------------------------------------------------

    @property
    def _cloud(self) -> bool:
        """True when talking to Ollama's cloud directly, not the app."""
        return self._base.startswith(CLOUD_BASE_URL)

    def _installed(self, fresh: bool = False) -> list[dict]:
        """[{"id", "context", "cloud"}] for each chat model Ollama has, by name.
        `context` is the model's longest context in tokens, 0 if unknown."""
        if not fresh and self._tags and time.time() - self._tags[0] < CATALOG_CACHE_S:
            return self._tags[1]
        found = []
        for m in self._get("/api/tags").get("models") or []:
            mid = m.get("model") or m.get("name")
            caps = m.get("capabilities")
            # Embedding models can't chat. Older Ollamas don't list capabilities.
            if not isinstance(mid, str) or (isinstance(caps, list) and "completion" not in caps):
                continue
            try:
                ctx = int((m.get("details") or {}).get("context_length") or 0)
            except (TypeError, ValueError):
                ctx = 0
            # The app marks a cloud model with the host it passes it to.
            cloud = self._cloud or bool(m.get("remote_host")) or _is_cloud_name(mid)
            found.append({"id": mid, "context": ctx, "cloud": cloud})
        found.sort(key=lambda m: m["id"].lower())
        self._tags = (time.time(), found)
        return found

    def _context_for(self, model: str, messages: list[dict]) -> int | None:
        """num_ctx for this request: the prompt's guessed size plus room to
        reply, rounded up to a power of two, at most the model's own limit.
        None when the model's limit isn't known (Ollama's default then).
        Raises ConnectorError when the prompt can't fit at all."""
        try:
            known = {m["id"]: m["context"] for m in self._installed()}
        except ConnectorError:
            known = {}
        limit = known.get(model) or known.get(_tagged(model)) or 0
        chars = sum(len(str(m.get("content") or "")) for m in messages)
        need = chars // CHARS_PER_TOKEN + REPLY_TOKENS
        ctx = MIN_CONTEXT
        while ctx < need:
            ctx *= 2
        if not limit:
            return ctx
        # The guess is on the high side, so only refuse when even a fair
        # count (4 characters a token) can't fit.
        if chars // 4 + 512 > limit:
            raise ConnectorError(f"{model} reads at most {limit:,} tokens and this question with its "
                                 f"data is about {chars // 4:,}: untick some data or pick a model "
                                 "with a longer context")
        return min(ctx, limit)

    def _get(self, path: str) -> dict:
        try:
            res = self._http.get(self._base + path, timeout=(CONNECT_TIMEOUT_S, 30))
        except requests.RequestException as e:
            raise ConnectorError(f"Ollama unreachable at {self._base}: {_why(e)}") from None
        if res.status_code != 200:
            raise ConnectorError(_error_text(res.status_code, res.text))
        try:
            return res.json()
        except ValueError:
            raise ConnectorError(f"Ollama {path}: not JSON (is {self._base} really Ollama?)") from None


def parse_models(text: str) -> list[str]:
    """The model ids in a setting: separated by commas, spaces or new lines."""
    return [m for m in re.split(r"[\s,]+", text) if m]


def _tagged(model: str) -> str:
    """The name Ollama lists a model under: with ":latest" when no tag is given."""
    return model if ":" in model.rsplit("/", 1)[-1] else model + ":latest"


def _is_cloud_name(model: str) -> bool:
    """True for a model the app passes on to Ollama's cloud."""
    return model.endswith(":cloud") or model.endswith("-cloud")


def _content(line: str, model: str) -> tuple[str, bool]:
    """(reply text, finished) from one streamed line; raises on an error line."""
    try:
        chunk = json.loads(line)
    except ValueError:
        raise ConnectorError("Ollama sent something that isn't JSON") from None
    if not isinstance(chunk, dict):
        raise ConnectorError("Ollama sent something that isn't a JSON object")
    if chunk.get("error"):
        raise ConnectorError(f"Ollama ({model}): {chunk['error']}")
    return (chunk.get("message") or {}).get("content") or "", bool(chunk.get("done"))


def _error_text(status: int, text: str, model: str = "") -> str:
    """Ollama's own explanation of a refusal, with what to do for the usual ones."""
    try:
        message = str(json.loads(text).get("error") or "")
    except (ValueError, AttributeError):
        message = text.strip()[:200]
    if status == 404 and model and not _is_cloud_name(model):
        message += f": fetch it with `ollama pull {model}`"
    elif status == 401:
        message = (message or "unauthorized") + (": sign the Ollama app in (`ollama signin`) for "
                                                 "cloud models, or check the API key")
    return f"Ollama refused ({status}): {message or 'no reason given'}"


def _why(e: requests.RequestException) -> str:
    """A connection failure in a few words: is the Ollama app running?"""
    if isinstance(e, requests.ConnectionError) and not isinstance(e, requests.ReadTimeout):
        return "nothing answers there; is the Ollama app running?"
    if isinstance(e, requests.Timeout):
        return "no answer in time"
    return str(e)
