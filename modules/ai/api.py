"""The AI tab's routes, at /api/m/ai/.

    context  GET ?symbol=&root=&expiration=&include=gex,flow,chain,insiders&plans=&detail=: the
             data that would go to the AI provider with a question, exactly
             as it would be sent, and `tokens`, roughly how many tokens the
             instructions (with the ticked parts' rules) and it come to; `reading` while a part's data is
             still being read (the whole market's filings; the page asks
             again until they're done)
    models   GET: the connection's models in order ({"models"}), and the
             provider's others for the picker: {"free"}, and {"paid"} with
             prices in USD per million tokens (both empty when it can't
             list them; {"catalog_error"} says why)
    chat     POST {messages, symbol, root, expiration, include, plans, detail, model}: the
             model's reply, streamed as lines of JSON:
                 {"skipped": {"model", "error"}}  that model failed before saying
                                  anything; the next one is asked
                 {"model": "..."}  the model the reply comes from, before its text
                 {"text": "..."}   a piece of the reply
                 {"error": "..."}  the provider failed or refused; the end
                 {"done": true}    the end

The models are tried in turn: `model` (the AI tab's picker) when given, then
the connection's list, its first model first. One that fails or sends
nothing before its first word is skipped; one that fails part way through
ends the reply there, since the text already shown can't be taken back.

    parts    GET: what the tabs offer to send, in the order the text goes:
             [{name, label, title, default, module, ask, starters}]; `ask`: the
             part is also asked about on its own tab (web/ask.js), where
             `include` is that tab's `ask` parts and nothing else, and
             `starters` ([{label, ask}]) are the questions offered there

`include` names the parts the user ticked. This tab has none of its own:
each tab offers the parts it can send and reads their data the way the tab
itself does (its api.py, make_ai_parts; core/ai/parts.py), and this tab
lists them, shows their text and sends it. Left out of a request,
`include` is every part ticked by default. The text opens with the
selection and when the question is asked: the Eastern time, where the
trading day stands and how far off the expiration is (core/ai/common.py
now_line).
`plans` false (0) leaves 10b5-1 plan trades out of both insider parts, as
the Insiders tab's "Leave out 10b5-1 plan trades" box does; the default
keeps them. `detail` is "standard" (the default: the nearest strikes, the
latest headlines, sized for any model) or "full" (every strike with open
interest or volume, more of everything else; core/ai/common.py FULL).
Market data only: nothing from settings, keys or files goes in.

Nothing here is stored: the conversation lives in the page. POSTs come only
from the app's own page (server/guard.py), so another website can't spend
the user's AI credit.
"""

import json
import logging
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from connectors import ConnectorError
from core import ai
from core.snapshot import ALL_EXPIRATIONS
from server import params
from server.remote import RemoteError

log = logging.getLogger("open-dashboard")

# A model id as providers write them: vendor/name:variant, e.g.
# nvidia/nemotron-3.5-super-vl:free.
MODEL_RE = re.compile(r"^[A-Za-z0-9][\w.\-/:@]{0,199}$")


def make_router(ctx):
    router = APIRouter()
    connections = ctx.connections
    default_symbol = str(ctx.dashboard.get("default_symbol", "SPX")).upper()
    default_root = str(ctx.dashboard.get(
        "default_root", "SPXW" if default_symbol == "SPX" else default_symbol)).upper()
    # What the tabs offer (their make_ai_parts), in the order the text goes.
    # Read when asked, not now: the list fills as the tabs load.
    parts = ctx.ai_parts
    remote = ctx.remote

    def included(raw) -> list[str]:
        """The parts asked for, known ones only."""
        asked = {str(x).strip() for x in raw} if isinstance(raw, list) else set()
        return [part.name for part in parts if part.name in asked]

    def remote_text(part: ai.Part, ask: ai.Ask) -> tuple[str, bool]:
        """A recorded part's text from the computer whose recordings this
        copy shows (server/remote.py), built there by its /part."""
        try:
            got = remote.get_json("/api/m/ai/part", {
                "name": part.name, "symbol": ask.symbol, "root": ask.root, "expiration": ask.expiration,
                "plans": "1" if ask.plans else "0", "detail": "full" if ask.detail is ai.FULL else "standard"})
        except RemoteError as e:
            log.warning("ai part %s from the other computer: %s", part.name, e)
            return f"{part.label}: couldn't be read from the computer that records ({e}).", False
        return str(got.get("text") or ""), bool(got.get("reading"))

    def text_of(part: ai.Part, ask: ai.Ask, here: bool = False) -> tuple[str, bool]:
        """The part's text, and whether its data is still being read. A
        part that breaks says so in its place: one tab's fault never costs
        a question the others. `here`: built on this copy even while it
        reads another computer's recordings (that computer asking)."""
        if part.recorded and not here and remote is not None and remote.active:
            return remote_text(part, ask)
        try:
            got = part.build(ask)
        except Exception:
            log.exception("ai part %s (the %s tab's)", part.name, part.module)
            return f"{part.label}: couldn't be read (the reason is in the app's log).", False
        if isinstance(got, tuple):
            return str(got[0]), bool(got[1])
        return str(got), False

    def rules_for(include: list[str]) -> list[str]:
        """How to read the parts a question carries (each Part.rules)."""
        return [part.rules for part in parts if part.name in include and part.rules]

    def context_for(p: dict, include: list[str], plans: bool = True,
                    reading: list | None = None, detail: ai.Detail = ai.STANDARD) -> str | None:
        """The text sent with a question, or None when nothing is ticked.
        `reading` gets True when a part is still being read."""
        if not include:
            return None
        ask = ai.Ask(p["symbol"], p["root"], p["expiration"], plans, detail)
        texts = []
        for part in parts:
            if part.name in include:
                text, still = text_of(part, ask)
                texts.append(text)
                if reading is not None and still:
                    reading.append(True)
        head = (ai.selected(p["symbol"], p["root"], p["expiration"]) + "\n"
                + ai.now_line(p["symbol"], p["expiration"]))
        return ai.combine(head, texts)

    @router.get("/part")
    def one_part(request: Request):
        """One part's text, built on this copy: what another computer reading
        this one's recordings asks for (remote_text above)."""
        name = request.query_params.get("name", "")
        part = next((x for x in parts if x.name == name), None)
        if part is None:
            return JSONResponse({"error": "no such part"}, 404)
        p = params.combo(request, default_symbol, default_root)
        ask = ai.Ask(p["symbol"], p["root"], p["expiration"], request.query_params.get("plans", "1") != "0",
                     ai.detail(request.query_params.get("detail")))
        text, reading = text_of(part, ask, here=True)
        return {"text": text, "reading": reading}

    @router.get("/parts")
    def listed():
        return {"parts": [{"name": part.name, "label": part.label, "title": part.title,
                           "default": part.default, "module": part.module, "ask": part.ask,
                           "starters": [{"label": label, "ask": q} for label, q in part.starters]}
                          for part in parts]}

    def provider() -> dict:
        llm = connections.get("llm")   # NotConnected: the app answers 503, naming it
        return {"provider": llm.title, "model": llm.model, "models": list(models_of(llm)),
                "connection": connections.serving("llm")}

    @router.get("/models")
    def models():
        llm = connections.get("llm")
        body = {"models": list(models_of(llm)), "free": [], "paid": []}
        groups: dict[str, list] = {}
        try:
            for m in llm.model_catalog():
                if m.get("group"):
                    groups.setdefault(m["group"], []).append({"id": m["id"], "name": m["name"]})
                elif m["free"]:
                    body["free"].append({"id": m["id"], "name": m["name"]})
                else:
                    body["paid"].append({k: m[k] for k in ("id", "name", "prompt", "completion")})
        except ConnectorError as e:
            log.warning("ai models: %s", e)
            body["catalog_error"] = str(e)
        if groups:   # in the order the provider listed them
            body["groups"] = [{"label": k, "models": v} for k, v in groups.items()]
        return body

    @router.get("/context")
    def context(request: Request):
        p = params.combo(request, default_symbol, default_root)
        asked = request.query_params.get("include")
        include = (included(asked.split(",")) if asked is not None
                   else [part.name for part in parts if part.default])
        reading: list[bool] = []
        plans = request.query_params.get("plans", "1") != "0"
        detail = ai.detail(request.query_params.get("detail"))
        text = context_for(p, include, plans, reading, detail) or ""
        return {**p, **provider(), "include": include, "context": text, "reading": any(reading),
                "detail": "full" if detail is ai.FULL else "standard",
                "tokens": ai.estimate_tokens(ai.system_prompt(rules_for(include)) + "\n\n" + text)}

    @router.post("/chat")
    async def chat(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "expected JSON"}, 400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "expected a JSON object"}, 400)
        llm = connections.get("llm")
        p = _combo(body, default_symbol, default_root)
        include = included(body.get("include"))
        plans = body.get("plans") is not False
        detail = ai.detail(body.get("detail"))
        picked = body.get("model")
        if picked is not None and not (isinstance(picked, str) and MODEL_RE.match(picked)):
            return JSONResponse({"error": "not a model id"}, 400)
        order = list(dict.fromkeys(([picked] if picked else []) + list(models_of(llm))))
        try:
            ai.build_messages(body.get("messages"), None)   # refuse a bad chat before any fetch
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)

        def lines():
            # Built here, in the worker thread: the chain may need a fetch.
            messages = ai.build_messages(body.get("messages"), context_for(p, include, plans, detail=detail),
                                         rules_for(include))
            failed = []
            for model in order:
                said = False
                try:
                    for piece in llm.chat(messages, model=model):
                        if not said:
                            said = True
                            yield json.dumps({"model": model}) + "\n"
                        yield json.dumps({"text": piece}) + "\n"
                except ConnectorError as e:
                    log.warning("ai chat %s: %s", model, e)
                    if said:
                        yield json.dumps({"error": str(e)}) + "\n"
                        return
                    failed.append((model, str(e)))
                else:
                    if said:
                        yield json.dumps({"done": True}) + "\n"
                        return
                    failed.append((model, "the model sent an empty reply"))
                if model != order[-1]:
                    yield json.dumps({"skipped": {"model": model, "error": failed[-1][1]}}) + "\n"
            yield json.dumps({"error": failed[0][1] if len(failed) == 1 else
                              "every model failed: " + "; ".join(f"{m}: {e}" for m, e in failed)}) + "\n"

        # A sync generator: Starlette runs it in a worker thread.
        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store"})

    return router


def models_of(llm) -> tuple[str, ...]:
    """The connection's models in the order to try them."""
    return tuple(llm.models) or (llm.model,)


def _combo(body: dict, default_symbol: str, default_root: str) -> dict:
    """symbol/root/expiration from a JSON body, cleaned as params.combo
    cleans a query."""
    sym = params.symbol(str(body.get("symbol") or ""), default_symbol)
    root = params.symbol(str(body.get("root") or ""), default_root if sym == default_symbol else sym)
    exp = str(body.get("expiration") or "").strip()
    if exp.upper() == ALL_EXPIRATIONS:
        exp = ALL_EXPIRATIONS
    elif not params.DATE_RE.match(exp):
        exp = params.now_et().date().isoformat()
    return {"symbol": sym, "root": root, "expiration": exp}
