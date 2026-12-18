"""The connections: what's connected, and the Connections page's routes.

    GET  /api/connections          what's connected and who serves what (no keys)
    GET  /api/connections/setup    everything the page edits: the connectors on
                                   offer and their fields, the connections with
                                   their ordinary values, which keys are set
    POST /api/connections/test     try one connection, saved or not
    PUT  /api/connections          save the page's list and use it at once
    POST /api/connections/reload   read the saved list or settings.toml again
    POST /api/connections/{id}/login          a browser login's address to open
    POST /api/connections/{id}/login/finish   the address it landed on, pasted
                                              back: kept, and used at once

Keys come in, never go out: the page sends a key when the user types one and
leaves it out to keep the one saved, and every answer says only whether a key
is set. Saved connections live in connections.json and the OS's credential
store (connectors/saved.py). A browser login (connectors/base.py,
BrowserLogin) is never typed or sent by the page either: only the vendor's
answer to the pasted address is kept, in the credential store.
"""

import logging
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from connectors import Connections, ConnectorError, available, connector_class, load_connections
from connectors import connection_settings, saved
from connectors.base import BrowserLogin
from core.paths import PATHS

from .config import read_settings

log = logging.getLogger("open-dashboard")

_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _is_address(key: str) -> bool:
    """A field holding an address the connector calls with its keys."""
    return key.endswith("_url")


def _check_address(label: str, value: str) -> None:
    """Keys go only over https, or plain http to this machine. Raises ValueError."""
    try:
        u = urlsplit(value)
        host = (u.hostname or "").lower()
    except ValueError:
        u, host = None, ""
    if u and host and (u.scheme == "https"
                       or (u.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"))):
        return
    raise ValueError(f"{label} must be an https:// address, so your key is never sent unencrypted")


def build(settings: dict) -> tuple[Connections, str]:
    """The connections in `settings`, leaving out any that can't be built,
    and why those were left out ("" when none were). Raises ValueError on
    settings no connection can come from."""
    broken: list[str] = []
    conns = load_connections(settings, broken)
    for why in broken:
        log.warning("left out %s", why)
    return conns, "; ".join(broken)


class ConnectionsState:
    """The connections in use, where they came from, and how to rebuild them."""

    def __init__(self, connections: Connections, path: Path, secrets: saved.Secrets):
        self.connections = connections
        self.path = path
        self.secrets = secrets
        self.problem = ""

    def settings(self, with_keys: bool = True) -> dict:
        """settings.toml with the saved connections in place of its own.
        Raises ValueError."""
        return saved.effective(read_settings(), self.path, self.secrets if with_keys else None)

    def is_saved(self) -> bool:
        return self.path.exists()

    def entries(self) -> list[dict]:
        """The connections in use as [{id, connector, values}], keys included."""
        out = []
        for e in connection_settings(self.settings()):
            fields = connector_class(e["connector"]).fields
            out.append({"id": e["id"], "connector": e["connector"],
                        "values": {f.key: str(e.get(f.key, f.default) or "") for f in fields}})
        return out

    def use(self, fresh: Connections, problem: str = "") -> None:
        self.connections.replace(fresh)
        self.problem = problem


def _connector_info(name: str) -> dict:
    cls = connector_class(name)
    return {"name": name, "title": cls.title or name, "website": cls.website,
            "notes": list(cls.notes),
            "capabilities": cls.capabilities(),
            "switches": dict(cls.switches),
            "second_choice": list(cls.second_choice),
            # False for one that runs on another system only: not offered,
            # and a saved one is kept but says where it runs.
            "here": cls.runs_here(), "platforms": cls.platforms_label,
            "login": issubclass(cls, BrowserLogin),
            "fields": [{"key": f.key, "label": f.label, "secret": f.secret, "default": f.default}
                       for f in cls.fields if not f.login]}


def _login_status(connector: str, values: dict) -> dict | None:
    """{"expires": epoch seconds or None} for a connector that logs in through
    the browser; None for the others."""
    cls = connector_class(connector)
    if not issubclass(cls, BrowserLogin):
        return None
    value = next((values.get(f.key, "") for f in cls.fields if f.login), "")
    return {"expires": cls.login_expires(value)}


def _env_set(connector: str, key: str) -> bool:
    f = next((f for f in connector_class(connector).fields if f.key == key), None)
    return bool(f and f.env and os.environ.get(f.env))


def _check_list(body) -> tuple[list[dict], dict]:
    """The page's list, checked for shape. Raises ValueError."""
    if not isinstance(body, dict) or not isinstance(body.get("connections"), list):
        raise ValueError("expected {connections: [...], capabilities: {...}}")
    out, seen = [], set()
    for e in body["connections"]:
        if not isinstance(e, dict):
            raise ValueError("each connection must be an object")
        cid, name = str(e.get("id") or ""), str(e.get("connector") or "")
        if not _ID_RE.match(cid):
            raise ValueError(f"{cid!r} can't be a name: lowercase letters, digits, - and _, "
                             "starting with a letter")
        if cid in seen:
            raise ValueError(f"two connections are called {cid!r}")
        seen.add(cid)
        if name not in available():
            raise ValueError(f"unknown connector {name!r}")
        values = e.get("values") or {}
        if not isinstance(values, dict):
            raise ValueError("values must be an object")
        keys = {f.key for f in connector_class(name).fields if not f.login}   # logins aren't typed
        # Trimmed, and a box of nothing but spaces is an empty one: two stray
        # spaces in a key box once replaced a working OpenRouter key, since
        # any non-empty key box is a new key.
        values = {k: str(v).strip() for k, v in values.items() if k in keys and v is not None}
        for f in connector_class(name).fields:
            if _is_address(f.key) and values.get(f.key):
                _check_address(f.label, values[f.key])
        out.append({"id": cid, "connector": name, "values": {k: v for k, v in values.items() if v}})
    caps = body.get("capabilities") or {}
    if not isinstance(caps, dict) or not all(isinstance(v, str) for v in caps.values()):
        raise ValueError("capabilities must map a capability to a connection id")
    return out, {k: v for k, v in caps.items() if v}


def _keep_keys(entries: list[dict], current: list[dict]) -> list[dict]:
    """A key the page left out is the one already saved for that connection,
    unless the connection's address changed: a saved key never goes to an
    address it wasn't saved with, or anything able to reach the app could
    point a connection at its own server and collect the key. Raises
    ValueError when such a key is needed again."""
    before = {e["id"]: e for e in current}
    for e in entries:
        old = before.get(e["id"])
        fields = connector_class(e["connector"]).fields
        same = old is not None and old["connector"] == e["connector"]
        moved = same and any(
            (e["values"].get(f.key) or f.default) != (old["values"].get(f.key) or f.default)
            for f in fields if _is_address(f.key))
        for f in fields:
            if f.secret and f.key not in e["values"]:
                kept = old["values"].get(f.key, "") if same else ""
                if kept and moved:
                    raise ValueError(f"{e['id']}: the address changed, so enter {f.label} again")
                e["values"][f.key] = kept
    return entries


def _as_settings(entries: list[dict], caps: dict) -> dict:
    return {"connections": [{**e["values"], "connector": e["connector"], "id": e["id"]} for e in entries],
            "capabilities": caps}


def make_router(state: ConnectionsState) -> APIRouter:
    router = APIRouter()

    @router.get("/api/connections")
    def connections_info():
        """What's connected and which connection serves each capability, and
        why there are none if they couldn't be built. No settings or keys, ever."""
        return {**state.connections.describe(), "problem": state.problem}

    @router.get("/api/connections/setup")
    def setup():
        try:
            current = state.entries()
            caps = state.settings(with_keys=False).get("capabilities", {})
        except ValueError as e:
            current, caps = [], {}
            state.problem = state.problem or str(e)
        live = {c["id"] for c in state.connections.describe()["connections"]}
        conns = []
        for e in current:
            fields = connector_class(e["connector"]).fields
            conns.append({
                "id": e["id"], "connector": e["connector"],
                "values": {f.key: e["values"][f.key] for f in fields if not f.secret},
                # Whether each key is set, never the key.
                "keys": {f.key: ("environment" if _env_set(e["connector"], f.key)
                                 else "saved" if e["values"][f.key] else "")
                         for f in fields if f.secret and not f.login},
                "login": _login_status(e["connector"], e["values"]),
                "live": e["id"] in live,
            })
        return {
            "connectors": [_connector_info(n) for n in available()],
            "connections": conns,
            "capabilities": caps,
            "serving": state.connections.describe()["capabilities"],
            "saved": state.is_saved(),
            "settingsFile": str(PATHS.settings),
            "problem": state.problem,
        }

    @router.post("/api/connections/test")
    async def test(request: Request):
        """Build one connection from the page's values (a key left out is the
        saved one) and make its check() call."""
        try:
            body = await request.json()
            entries, _ = _check_list({"connections": [body]})
            entry = _keep_keys(entries, state.entries())[0]
            cls = connector_class(entry["connector"])
            if not cls.runs_here():
                return {"ok": False, "error": f"{cls.title}: {cls.platforms_label}"}
            conn = load_connections(_as_settings([entry], {})).by_id(entry["id"])
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        try:
            # In a worker thread: the vendor may take a while to answer.
            return {"ok": True, "detail": await run_in_threadpool(conn.check)}
        except ConnectorError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:  # a connector's bug shouldn't look like the app's
            log.exception("connection test")
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @router.put("/api/connections")
    async def save_list(request: Request):
        """Save the whole list and switch to it. Every connection is built
        first; if one can't be, nothing is saved and the ones in use stay."""
        try:
            entries, caps = _check_list(await request.json())
            current = state.entries()
            entries = _keep_keys(entries, current)
            fresh = load_connections(_as_settings(entries, caps))
            previous = (saved.read(state.path) or {}).get("connections", [])
            saved.save(state.path, state.secrets, entries, caps, previous)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        state.use(fresh)
        return setup()

    pending: dict[str, str] = {}   # connection id -> the state its login was sent with

    def _logging_in(cid: str):
        """The saved connection `cid`, built, if it logs in through the
        browser. Raises ValueError."""
        entry = next((e for e in state.entries() if e["id"] == cid), None)
        if entry is None:
            raise ValueError("Save this connection first, then log in")
        if not issubclass(connector_class(entry["connector"]), BrowserLogin):
            raise ValueError(f"{cid} doesn't log in through the browser")
        return load_connections(_as_settings([entry], {})).by_id(cid), entry

    @router.post("/api/connections/{cid}/login")
    def login_start(cid: str):
        try:
            conn, _ = _logging_in(cid)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        pending[cid] = secrets.token_urlsafe(16)
        return {"url": conn.login_url(pending[cid])}

    @router.post("/api/connections/{cid}/login/finish")
    async def login_finish(cid: str, request: Request):
        """Trade the pasted address for a login, keep it, and use it now."""
        try:
            body = await request.json()
            address = str((body or {}).get("address") or "")
            conn, entry = _logging_in(cid)
            value = await run_in_threadpool(conn.finish_login, address, pending.get(cid, ""))
        except (ValueError, ConnectorError) as e:
            return JSONResponse({"error": str(e)}, 400)
        field = next(f.key for f in connector_class(entry["connector"]).fields if f.login)
        try:
            state.secrets.set(cid, field, value)
        except Exception as e:   # the store said no (Cancel on a Mac's Keychain prompt)
            return JSONResponse({"error": saved.store_refused(e)}, 400)
        pending.pop(cid, None)
        log.info("connection %s: logged in", cid)
        try:
            state.use(*build(state.settings()))
        except ValueError as e:
            state.problem = str(e)
        return setup()

    @router.post("/api/connections/reload")
    def reload():
        """Read the connections again (the saved list, else settings.toml) and
        use them, without a restart. If they can't be built, the ones in use
        stay."""
        try:
            fresh, problem = build(state.settings())
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        state.use(fresh, problem)
        return connections_info()

    return router
