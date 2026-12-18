"""The charts' shared backend: bars at any timeframe, and the member's chart
settings. Used by the Chart tab (modules/chart/) and the GEX tab's price
chart (modules/gex/web/price.js), which draw with one component
(web/js/chart.js), so it lives here rather than in either module.

    GET /api/chart/bars?symbol=SPX&tf=5m   bars at a timeframe (core/bars.py);
                                           &ext=1 adds pre-market and after hours
    GET /api/chart/settings                the member's settings, or defaults
    PUT /api/chart/settings                save them
    GET /api/chart/indicators              the built-in indicators and the member's own
    PUT /api/chart/indicators/<id>         save one of the member's own (my.<letters>)
    DELETE /api/chart/indicators/<id>      remove one
    POST /api/chart/ai-indicator           {request, code?, problem?, talk?} or {pine, request?}
                                           (a TradingView script to convert), and the AI
                                           tab's picked model if any: the member's AI
                                           model writes (or changes) one: {code, model},
                                           or answers a question about it: {answer, model}.
                                           Nothing is saved: the page shows the code,
                                           and the member saves it or not.

Indicators are JavaScript, run only in the page's sandbox (web/js/
indicators.js): this file stores and lists their code and never runs it.
The built-ins ship in web/indicators/ (index.json lists them, with their
version and when their values were checked); the member's own, written by
them, by the AI or pasted from someone else, are files in their charts
folder, so an update adds and fixes built-ins without touching theirs. The
two never share an id: built-ins are od.<name>, the member's my.<random>.

A free copy gets the GEX tab's own chart, 5-minute regular-session bars
and nothing to set: any other timeframe, extended hours, saving settings
and anything about indicators answer 402 like a premium tab's routes
(server/license.py).

The settings live in the member's folder (core/paths.py, PATHS.charts),
never the program's, so updating the app keeps them. Both charts read the
one file: changing the timeframe or an indicator on one changes the other.
"""

import json
import logging
import os
import re
import threading
import time
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from connectors import ConnectorError, NotConnected
from core import ai, bars as tfs
from core.sessions import ET, in_overnight, is_future, is_market_hours, now_et
from server import params
from .license import PremiumRequired

log = logging.getLogger("open-dashboard")

FREE_TIMEFRAME = "5m"     # the GEX tab's chart, on a free copy
CACHE_S = {"1min": 60}    # during market hours; other sizes CACHE_OPEN_S
CACHE_OPEN_S = 300
CACHE_CLOSED_S = 15 * 60
MAX_SETTINGS_BYTES = 256 * 1024
SETTINGS_VERSION = 1
MAX_CODE_BYTES = 64 * 1024
MAX_MINE = 200
MINE_ID = re.compile(r"^my\.[a-z0-9]{6,32}$")
ORIGINS = ("mine", "ai", "imported")   # who wrote one: the member, the AI, someone else
MODEL_RE = re.compile(r"^[A-Za-z0-9][\w.\-/:@]{0,199}$")   # as the AI tab's (modules/ai/api.py)


def default_settings() -> dict:
    return {"version": SETTINGS_VERSION, "timeframe": FREE_TIMEFRAME, "timeframes": [],
            "extended": False, "overnight": False, "indicators": [], "drawings": {}}


class BarService:
    """Bars for a symbol at a timeframe, from the connection serving bars or,
    failing that, any other that has them (a future's may come only from one
    that knows futures). Each connection's own bar sizes decide what a
    timeframe is built from (core/bars.py); answers are cached briefly,
    keyed by connection, so switching never serves the old one's."""

    def __init__(self, connections):
        self.connections = connections
        self.cache: dict[tuple, tuple[float, list]] = {}
        self.lock = threading.Lock()

    def sources(self, symbol: str | None = None) -> list[str]:
        serving = self.connections.serving("bars", symbol)
        if serving is None:
            raise NotConnected("bars")
        others = [c["id"] for c in self.connections.describe()["connections"]
                  if "bars" in c["capabilities"] and c["id"] != serving]
        return [serving, *others]

    def get(self, symbol: str, tf: tfs.Timeframe, extended: bool = False,
            overnight: bool = False) -> dict:
        """{"bars", "source", "base", "cached", "extended", "overnight"}, or
        raises LookupError with a message for the member when no connection
        can give them. `extended` adds the bars outside 09:30-16:00 (connectors/
        base.py Bars.bars), a stock's 04:00-20:00; `overnight` with it keeps a
        stock's 20:00-04:00 too (core/sessions.py in_overnight), which the
        connections send with extended and this trims off unless asked. A
        future's chart is whole either way; a daily-or-longer chart is the
        same either way."""
        extended = extended and tf.intraday
        overnight = overnight and extended and not is_future(symbol)

        def answer(raw, source, base, cached):
            if extended and not overnight and not is_future(symbol):
                raw = [b for b in raw if not in_overnight(datetime.fromisoformat(b["t"][:19]).replace(tzinfo=ET))]
            return {"bars": tfs.aggregate(raw, tf, base), "source": source, "base": base,
                    "cached": cached, "extended": extended, "overnight": overnight}

        days = tfs.lookback_days(tf)
        open_ = is_market_hours(now_et(), is_future(symbol))
        stale, why = None, []
        for source in self.sources(symbol):
            conn = self.connections.by_id(source)
            base = tfs.base_interval(tf, getattr(conn, "intervals", ("5min",)))
            if base is None:
                why.append(f"{getattr(conn, 'title', source)} has no bars to build {tf.label} from")
                continue
            key = (source, symbol, base, days, extended)
            max_age = CACHE_S.get(base, CACHE_OPEN_S) if open_ else CACHE_CLOSED_S
            with self.lock:
                hit = self.cache.get(key)
            if hit and time.time() - hit[0] < max_age:
                return answer(hit[1], source, base, True)
            stale = stale or (hit and (hit[1], source, base))
            try:
                got = conn.bars(symbol, days, base, extended=True) if extended                     else conn.bars(symbol, days, base)
            except ConnectorError as e:
                log.warning("chart bars %s %s from %s: %s", symbol, base, source, e)
                why.append(f"{getattr(conn, 'title', source)} didn't answer")
                continue
            if not got:
                why.append(f"{getattr(conn, 'title', source)} sent no {base} bars for {symbol}")
                continue
            with self.lock:
                self.cache[key] = (time.time(), got)
            return answer(got, source, base, False)
        if stale:   # a chart a few minutes old beats an empty one
            raw, source, base = stale
            return answer(raw, source, base, True)
        raise LookupError("; ".join(why) or "no bars")


# -- settings ------------------------------------------------------------------

def _clean_indicator(entry) -> dict:
    if not isinstance(entry, dict):
        raise ValueError("each indicator is an object")
    uid, ind = entry.get("uid"), entry.get("id")
    if not isinstance(uid, str) or not uid or len(uid) > 64:
        raise ValueError("an indicator needs a uid")
    if not isinstance(ind, str) or not ind or len(ind) > 128:
        raise ValueError("an indicator needs an id")
    out = {"uid": uid, "id": ind, "hidden": bool(entry.get("hidden", False))}
    for part in ("params", "style"):
        value = entry.get(part, {})
        if not isinstance(value, dict):
            raise ValueError(f"an indicator's {part} is an object")
        for k, v in value.items():
            if not isinstance(k, str) or not (v is None or isinstance(v, (str, int, float, bool))):
                raise ValueError(f"an indicator's {part} holds plain values only")
        out[part] = value
    out["anchors"] = _clean_anchors(entry.get("anchors", {}))
    return out


ANCHOR_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
MAX_ANCHORED_SYMBOLS = 200


def _clean_anchors(value) -> dict:
    """An indicator's clicked bars, {symbol: {input key: bar time}}: each
    symbol keeps its own (web/js/indicators.js)."""
    if not isinstance(value, dict) or len(value) > MAX_ANCHORED_SYMBOLS:
        raise ValueError(f"an indicator's anchors are an object of up to {MAX_ANCHORED_SYMBOLS} symbols")
    out = {}
    for sym, keys in value.items():
        if not isinstance(sym, str) or not sym or len(sym) > 32 or not isinstance(keys, dict) or len(keys) > 8:
            raise ValueError("an indicator's anchors are {symbol: {input: time}}")
        for k, t in keys.items():
            if not isinstance(k, str) or len(k) > 40 or not isinstance(t, str) or not ANCHOR_TIME.fullmatch(t):
                raise ValueError("an anchor is a bar time, 2026-11-09T10:35:00")
        if keys:
            out[sym] = dict(keys)
    return out


DRAWING_POINTS = {"trend": 2, "hline": 1, "fib": 2}   # web/js/drawings.js
MAX_DRAWINGS_PER_SYMBOL = 100
MAX_DRAWINGS = 1000
DRAWING_ID = re.compile(r"^[a-z0-9]{4,32}$")
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _clean_drawings(value) -> dict:
    """The member's trend lines, levels and Fibonacci retracements,
    {symbol: [{id, type, points: [{t, p}], ext?, color?}]}: each symbol keeps
    its own, drawn on every timeframe (web/js/drawings.js)."""
    if not isinstance(value, dict) or len(value) > MAX_ANCHORED_SYMBOLS:
        raise ValueError(f"drawings are an object of up to {MAX_ANCHORED_SYMBOLS} symbols")
    out, total = {}, 0
    for sym, items in value.items():
        if not isinstance(sym, str) or not sym or len(sym) > 32 or not isinstance(items, list):
            raise ValueError("drawings are {symbol: [drawing]}")
        if len(items) > MAX_DRAWINGS_PER_SYMBOL:
            raise ValueError(f"up to {MAX_DRAWINGS_PER_SYMBOL} drawings on a symbol")
        total += len(items)
        if total > MAX_DRAWINGS:
            raise ValueError(f"up to {MAX_DRAWINGS} drawings in all")
        kept = []
        for d in items:
            if not isinstance(d, dict) or d.get("type") not in DRAWING_POINTS:
                raise ValueError(f"a drawing's type is one of {', '.join(DRAWING_POINTS)}")
            if not isinstance(d.get("id"), str) or not DRAWING_ID.match(d["id"]):
                raise ValueError("a drawing needs an id")
            points = d.get("points")
            if not isinstance(points, list) or len(points) != DRAWING_POINTS[d["type"]]:
                raise ValueError(f"a {d['type']} drawing has {DRAWING_POINTS[d['type']]} point(s)")
            clean_points = []
            for pt in points:
                t, price = (pt.get("t"), pt.get("p")) if isinstance(pt, dict) else (None, None)
                if not isinstance(t, str) or not ANCHOR_TIME.fullmatch(t):
                    raise ValueError("a drawing's point has a bar time, 2026-11-09T10:35:00")
                if isinstance(price, bool) or not isinstance(price, (int, float)) or price != price                         or abs(price) > 1e12:
                    raise ValueError("a drawing's point has a price")
                clean_points.append({"t": t, "p": price})
            one = {"id": d["id"], "type": d["type"], "points": clean_points}
            if d.get("ext"):
                one["ext"] = True
            if isinstance(d.get("color"), str) and HEX_COLOR.match(d["color"]):
                one["color"] = d["color"]
            kept.append(one)
        if kept:
            out[sym] = kept
    return out


def clean_settings(body) -> dict:
    """The settings as saved, or ValueError naming what's wrong. Unknown
    keys are dropped; a timeframe that doesn't parse is refused."""
    if not isinstance(body, dict):
        raise ValueError("settings are an object")
    out = default_settings()
    tf = body.get("timeframe", FREE_TIMEFRAME)
    out["timeframe"] = tfs.parse(tf).label
    saved = body.get("timeframes", [])
    if not isinstance(saved, list) or len(saved) > 30:
        raise ValueError("timeframes is a list of up to 30")
    out["timeframes"] = list(dict.fromkeys(tfs.parse(t).label for t in saved))
    out["extended"] = bool(body.get("extended", False))
    out["overnight"] = bool(body.get("overnight", False))
    inds = body.get("indicators", [])
    if not isinstance(inds, list) or len(inds) > 40:
        raise ValueError("indicators is a list of up to 40")
    out["indicators"] = [_clean_indicator(i) for i in inds]
    out["drawings"] = _clean_drawings(body.get("drawings", {}))
    return out


class ChartSettings:
    """settings.json in the member's charts folder."""

    def __init__(self, folder):
        self.path = folder / "settings.json"
        self.lock = threading.Lock()

    def read(self) -> dict:
        try:
            return clean_settings(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return default_settings()
        except (OSError, ValueError) as e:   # a damaged file: start over, keep it to look at
            log.warning("chart settings unreadable, using defaults: %s", e)
            return default_settings()

    def write(self, settings: dict) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(settings, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)


# -- indicators ----------------------------------------------------------------

def builtin_indicators(folder) -> list[dict]:
    """web/indicators/index.json's entries with their code. A missing file is
    left out (logged), never fatal."""
    try:
        listed = json.loads((folder / "index.json").read_text(encoding="utf-8"))["indicators"]
    except (OSError, ValueError, KeyError) as e:
        log.warning("built-in indicators unreadable: %s", e)
        return []
    out = []
    for entry in listed:
        try:
            code = (folder / entry["file"]).read_text(encoding="utf-8")
        except (OSError, KeyError) as e:
            log.warning("built-in indicator %s left out: %s", entry.get("id"), e)
            continue
        out.append({"id": entry["id"], "version": entry.get("version", 1),
                    "verified": entry.get("verified"), "code": code})
    return out


def clean_mine(ind_id: str, body) -> dict:
    """One of the member's own as saved, or ValueError naming what's wrong."""
    if not MINE_ID.match(ind_id):
        raise ValueError("an indicator of your own has an id like my.ab12cd")
    if not isinstance(body, dict):
        raise ValueError("an indicator is an object")
    name, code, origin = body.get("name"), body.get("code"), body.get("origin", "mine")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ValueError("an indicator needs a name of up to 80 characters")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("an indicator needs its code")
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise ValueError(f"an indicator's code is up to {MAX_CODE_BYTES // 1024} KB")
    if origin not in ORIGINS:
        raise ValueError(f"origin is one of {', '.join(ORIGINS)}")
    now = int(time.time())
    created = body.get("created")
    return {"id": ind_id, "name": name.strip(), "code": code, "origin": origin,
            "created": created if isinstance(created, int) else now, "updated": now}


class MyIndicators:
    """<charts folder>/indicators/<id>.json, one per indicator."""

    def __init__(self, folder):
        self.folder = folder / "indicators"
        self.lock = threading.Lock()

    def path(self, ind_id: str):
        return self.folder / f"{ind_id}.json"

    def read(self, ind_id: str) -> dict | None:
        try:
            return json.loads(self.path(ind_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def all(self) -> list[dict]:
        out = []
        for p in sorted(self.folder.glob("my.*.json")) if self.folder.is_dir() else []:
            ind = self.read(p.stem)
            try:
                out.append({**clean_mine(p.stem, ind), "created": ind.get("created"),
                            "updated": ind.get("updated")})
            except (ValueError, AttributeError) as e:
                log.warning("indicator %s unreadable: %s", p.name, e)
        return out

    def save(self, ind: dict) -> None:
        with self.lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.path(ind["id"])
            if not path.exists() and len(list(self.folder.glob("my.*.json"))) >= MAX_MINE:
                raise ValueError(f"up to {MAX_MINE} indicators of your own")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(ind, indent=1), encoding="utf-8")
            os.replace(tmp, path)

    def delete(self, ind_id: str) -> bool:
        with self.lock:
            try:
                self.path(ind_id).unlink()
                return True
            except FileNotFoundError:
                return False


def make_router(connections, folder, license=None, builtin_folder=None) -> APIRouter:
    router = APIRouter()
    service = BarService(connections)
    store = ChartSettings(folder)
    mine = MyIndicators(folder)

    def premium() -> bool:
        return license is None or license.premium

    @router.get("/api/chart/bars")
    def chart_bars(request: Request):
        symbol = params.symbol(request.query_params.get("symbol"), "SPX")
        try:
            tf = tfs.parse(request.query_params.get("tf") or FREE_TIMEFRAME)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        ext = request.query_params.get("ext")
        extended = ext in ("1", "2", "true")
        overnight = ext == "2"   # extended hours and a stock's overnight session
        if (tf.label != FREE_TIMEFRAME or extended) and not premium():
            raise PremiumRequired("chart")
        try:
            got = service.get(symbol, tf, extended, overnight)
        except LookupError as e:
            return JSONResponse({"symbol": symbol, "tf": tf.label, "bars": [], "error": str(e)}, 502)
        return {"symbol": symbol, "tf": tf.label, "intraday": tf.intraday, **got}

    @router.get("/api/chart/settings")
    def get_settings():
        return {**(store.read() if premium() else default_settings()), "editable": premium()}

    @router.put("/api/chart/settings")
    async def put_settings(request: Request):
        if not premium():
            raise PremiumRequired("chart")
        raw = await request.body()
        if len(raw) > MAX_SETTINGS_BYTES:
            return JSONResponse({"error": "settings too large"}, 413)
        try:
            cleaned = clean_settings(json.loads(raw or b"{}"))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        store.write(cleaned)
        return {**cleaned, "editable": True}

    @router.get("/api/chart/indicators")
    def list_indicators():
        if not premium():
            raise PremiumRequired("chart")
        return {"builtin": builtin_indicators(builtin_folder) if builtin_folder else [],
                "mine": mine.all()}

    @router.put("/api/chart/indicators/{ind_id}")
    async def save_indicator(ind_id: str, request: Request):
        if not premium():
            raise PremiumRequired("chart")
        raw = await request.body()
        if len(raw) > MAX_CODE_BYTES * 2:
            return JSONResponse({"error": "indicator too large"}, 413)
        try:
            body = json.loads(raw or b"{}")
            before = mine.read(ind_id) if MINE_ID.match(ind_id) else None
            if before and isinstance(body, dict):   # an edit keeps when it was made
                body = {**body, "created": before.get("created")}
            ind = clean_mine(ind_id, body)
            mine.save(ind)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return ind

    @router.post("/api/chart/ai-indicator")
    async def ai_indicator(request: Request):
        if not premium():
            raise PremiumRequired("chart")
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "expected JSON"}, 400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "expected a JSON object"}, 400)
        llm = connections.get("llm")   # NotConnected: the app answers 503, naming it
        lib_path = builtin_folder.parent / "js" / "indicator-lib.js" if builtin_folder else None
        try:
            lib = lib_path.read_text(encoding="utf-8") if lib_path else ""
            messages = ai.build_indicator_messages(body.get("request"), lib, body.get("code"),
                                                   body.get("problem"), body.get("pine"),
                                                   body.get("talk"))
        except (OSError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 400)
        # Each of the connection's models in turn, as the AI tab does; the
        # reply is short, so it's sent whole rather than streamed.
        # The AI tab's pick first (the page sends it), then the connection's.
        # A pick made for another connection (the member has since switched,
        # say from OpenRouter to Ollama) is left out: the one serving now
        # wouldn't know it.
        picked = body.get("model")
        if picked is not None and not (isinstance(picked, str) and MODEL_RE.match(picked)):
            return JSONResponse({"error": "not a model id"}, 400)
        made_for = body.get("connection")
        if isinstance(made_for, str) and made_for != connections.serving("llm"):
            picked = None
        own = tuple(getattr(llm, "models", ()) or ()) or (llm.model,)
        failed = []   # [(model, why)], said with the answer so a skipped pick isn't a mystery
        for model in dict.fromkeys(([picked] if picked else []) + list(own)):
            try:
                reply = await run_in_threadpool(lambda m=model: "".join(llm.chat(messages, model=m)))
            except ConnectorError as e:
                log.warning("ai indicator %s: %s", model, e)
                failed.append((model, str(e)))
                continue
            skipped = [{"model": m, "error": why} for m, why in failed]
            # A question gets an answer in words, and the code stays as it
            # is; a conversion or a fix always wants code.
            answer = None if body.get("pine") or body.get("problem") else ai.indicator_answer(reply)
            if answer:
                return {"answer": answer, "model": model, "skipped": skipped}
            try:
                code = ai.extract_indicator(reply)
            except ValueError as e:
                failed.append((model, str(e)))
                continue
            if isinstance(body.get("pine"), str):
                code = ai.keep_license(body["pine"], code)
            return {"code": code, "model": model, "skipped": skipped}
        return JSONResponse({"error": "; ".join(f"{m}: {why}" for m, why in failed) or "no model answered"}, 502)

    @router.delete("/api/chart/indicators/{ind_id}")
    def delete_indicator(ind_id: str):
        if not premium():
            raise PremiumRequired("chart")
        if not MINE_ID.match(ind_id):
            return JSONResponse({"error": "only your own indicators can be removed"}, 400)
        if not mine.delete(ind_id):
            return JSONResponse({"error": "no such indicator"}, 404)
        return {"deleted": ind_id}

    return router
