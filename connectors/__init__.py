"""The connector registry: which vendors exist, which connections the user set
up, and which connection serves each capability.

Add a vendor by writing connectors/<name>.py (a Connector subclass, see
base.py) and adding one line to BUILTIN below. Connectors are imported only
when a connection uses them, so one vendor's extra dependencies never stop
the others from loading.

settings.toml lists connections as

    [[connections]]
    connector = "tradier"
    id = "tradier"            # optional; defaults to the connector name
    token = "..."

and may say which connection serves each capability

    [capabilities]
    option_chains = "tradier"

otherwise each capability goes to the first connection that offers it (one
the connector calls a second choice, Connector.second_choice, only when no
other connection offers it). The
older single-provider form ([provider] name = "tradier" plus a [tradier]
table) is still read, as one connection. With neither there are none.
"""

import importlib
import os

from .base import FUTURES_STREAM, STOCK_STREAM, Connector, ConnectorError, Field

# name -> "module:Class". One line per vendor.
BUILTIN = {
    "tradier": "connectors.tradier:TradierConnector",
    "tastytrade": "connectors.tastytrade:TastytradeConnector",
    "tos_rtd": "connectors.tos_rtd:TosRtdConnector",
    "schwab": "connectors.schwab:SchwabConnector",
    "openrouter": "connectors.openrouter:OpenRouterConnector",
    "ollama": "connectors.ollama:OllamaConnector",
    "google_ai": "connectors.google_ai:GoogleAIConnector",
    "anthropic": "connectors.anthropic:AnthropicConnector",
    "openai": "connectors.openai:OpenAIConnector",
    "sec_edgar": "connectors.sec_edgar:SecEdgarConnector",
    "free_delayed": "connectors.free_delayed:FreeDelayedConnector",
    "finnhub": "connectors.finnhub:FinnhubConnector",
    "massive": "connectors.massive:MassiveConnector",
    "fred": "connectors.fred:FredConnector",
    "polymarket": "connectors.polymarket:PolymarketConnector",
    "ibkr": "connectors.ibkr:IbkrConnector",
}

# Connectors that were removed. A saved connection of one is left out
# without a word, with any [capabilities] routes to it, so a member who had
# added it starts as before, minus it. Cboe began answering every automated
# request 403 (2026-12-21).
RETIRED = frozenset({"cboe"})

_registered: dict[str, type[Connector]] = {}


def register(cls: type[Connector]) -> None:
    """Make a connector available without listing it in BUILTIN (tests, plugins)."""
    _registered[cls.name] = cls


def available() -> list[str]:
    """Every connector that can be used: the built-in ones, then any registered."""
    return [*BUILTIN, *(n for n in _registered if n not in BUILTIN)]


def connector_class(name: str) -> type[Connector]:
    if name in _registered:
        return _registered[name]
    if name not in BUILTIN:
        known = ", ".join(sorted({*BUILTIN, *_registered}))
        raise ValueError(f"unknown connector {name!r} (known: {known})")
    module, cls = BUILTIN[name].split(":")
    return getattr(importlib.import_module(module), cls)


class NotConnected(Exception):
    """No connection provides a capability something asked for."""

    def __init__(self, capability: str):
        super().__init__(f"no connection provides {capability}")
        self.capability = capability


class Connections:
    """The connections in use. One object for the life of the app, so modules
    can keep it; replace() swaps what it holds when the user changes them."""

    def __init__(self, connections: dict[str, Connector], routes: dict[str, str],
                 offers: dict[str, list[str]] | None = None):
        # id -> connector instance (in settings order), capability -> id, and
        # id -> the capabilities it offers with its settings (Connector.offered).
        # One tuple, swapped whole, so a reader never sees one without the other.
        offers = offers if offers is not None else {cid: c.capabilities() for cid, c in connections.items()}
        self._state = (connections, routes, offers)
        self._listeners = []

    def get(self, capability: str, symbol: str | None = None):
        """The connection serving `capability` (for `symbol`, when given: see
        serving). Raises NotConnected."""
        cid = self.serving(capability, symbol)
        if cid is None:
            raise NotConnected(capability)
        return self._state[0][cid]

    def serving(self, capability: str, symbol: str | None = None) -> str | None:
        """The id of the connection serving `capability`, or None. Stored data
        is labelled with it, so data from different sources never mixes.

        With a future's `symbol` ("/ES"), when the chosen connection's data
        doesn't cover futures (Connector.futures_capabilities) the first
        connection offering `capability` whose data does serves it instead:
        Tradier picked for quotes and chains, tastytrade recording /ES
        beside it, and /ES couldn't be shown at all (Mint, 2026-11-20).
        None of them covering it leaves the chosen one, whose error says so."""
        connections, routes, offers = self._state
        cid = routes.get(capability)
        if not symbol or not symbol.startswith("/"):
            return cid
        if cid is not None and capability in getattr(connections[cid], "futures_capabilities", ()):
            return cid
        return next((other for other, c in connections.items()
                     if capability in getattr(c, "futures_capabilities", ()) and capability in offers.get(other, ())), cid)

    def offers(self, cid: str) -> list[str]:
        """What one connection provides with its settings. Raises ValueError."""
        self.by_id(cid)
        return list(self._state[2][cid])

    def by_id(self, cid: str):
        """One connection by its id, whatever it serves. Raises ValueError."""
        connections = self._state[0]
        if cid not in connections:
            known = ", ".join(connections) or "none"
            raise ValueError(f"no connection called {cid!r} (have: {known})")
        return connections[cid]

    def describe(self) -> dict:
        """What's connected and who serves what. Never includes settings, so
        no key can leak through it."""
        connections, routes, offers = self._state
        return {
            "connections": [{"id": cid, "connector": c.name, "title": c.title,
                             "capabilities": offers[cid]}
                            for cid, c in connections.items()],
            "capabilities": dict(sorted(routes.items())),
        }

    def replace(self, other: "Connections") -> None:
        """Use `other`'s connections from now on, and tell the listeners."""
        self._state = other._state
        for fn in self._listeners:
            fn(self)

    def on_change(self, fn) -> None:
        """Call fn(connections) after each replace()."""
        self._listeners.append(fn)


def connection_settings(settings: dict) -> list[dict]:
    """The connections settings.toml describes, each a dict with `connector`
    and `id`, in file order. Reads the older single-provider form too."""
    if "connections" in settings:
        raw = settings["connections"]
        if not isinstance(raw, list):
            raise ValueError("connections in config/settings.toml must be [[connections]] tables")
    elif "provider" in settings or "tradier" in settings:
        name = settings.get("provider", {}).get("name", "tradier")
        raw = [{**settings.get(name, {}), "connector": name}]
    else:
        raw = []   # none yet: the app starts without, and says what's missing
    out, seen = [], set()
    for entry in raw:
        if not entry.get("connector"):
            raise ValueError("a [[connections]] entry in config/settings.toml has no connector")
        if entry["connector"] in RETIRED and entry["connector"] not in _registered:
            continue
        cid = entry.get("id") or entry["connector"]
        if cid in seen:
            raise ValueError(f"two connections are called {cid!r}: give each its own id")
        seen.add(cid)
        out.append({**entry, "id": cid})
    return out


def _values(cls: type[Connector], entry: dict, first_of_kind: bool) -> dict:
    values = {}
    for f in cls.fields:
        value = entry.get(f.key, f.default)
        # The environment wins, so a key never has to be written to a file. With
        # several connections of one vendor it applies to the first only.
        if f.env and first_of_kind and os.environ.get(f.env):
            value = os.environ[f.env]
        values[f.key] = value
    return values


def _routes(offers: dict[str, tuple[type[Connector], list[str]]], settings: dict) -> dict[str, str]:
    """capability -> connection id: [capabilities] where it says, else the
    first connection offering it, a second choice (Connector.second_choice)
    only when nothing else does. `offers` is {id: (class, what it offers)}.

    FUTURES_STREAM, unless [capabilities] names one, follows trade_stream
    when that connection streams futures (the member's pick, even IBKR,
    which records only the futures' own prints while it records stocks:
    user, 2026-11-25), else the first whose futures runs record the
    options too, else any. STOCK_STREAM, unless named, follows trade_stream."""
    routes: dict[str, str] = {}
    for second in (False, True):
        for cid, (cls, caps) in offers.items():
            for cap in caps:
                if (cap in cls.second_choice) == second:
                    routes.setdefault(cap, cid)
    for cap, cid in settings.get("capabilities", {}).items():
        if cid not in offers:
            raise ValueError(f"[capabilities] {cap} = {cid!r}: no connection has that id")
        if cap not in offers[cid][1]:
            raise ValueError(f"[capabilities] {cap} = {cid!r}: that connection doesn't provide {cap}")
        routes[cap] = cid
    chosen = settings.get("capabilities", {})
    if STOCK_STREAM in routes and STOCK_STREAM not in chosen and "trade_stream" in routes:
        routes[STOCK_STREAM] = routes["trade_stream"]
    if FUTURES_STREAM in routes and FUTURES_STREAM not in chosen:
        able = [cid for cid, (_, caps) in offers.items() if FUTURES_STREAM in caps]
        full = [cid for cid in able if getattr(offers[cid][0], "streams_futures_options", True)]
        stocks = routes.get("trade_stream")
        routes[FUTURES_STREAM] = stocks if stocks in able else (full or able)[0]
    return routes


def _here(settings: dict) -> tuple[list[dict], dict]:
    """The connections that run on this computer (Connector.platforms), and
    the settings without the [capabilities] routes to the others."""
    entries = connection_settings(settings)
    away = {e["id"] for e in entries if not connector_class(e["connector"]).runs_here()} | _retired_ids(settings)
    caps = {k: v for k, v in settings.get("capabilities", {}).items() if v not in away}
    return [e for e in entries if e["id"] not in away], {**settings, "capabilities": caps}


def _retired_ids(settings: dict) -> set[str]:
    """The ids of settings.toml's connections of a RETIRED connector, whose
    [capabilities] routes go with them."""
    raw = settings.get("connections") if isinstance(settings.get("connections"), list) else []
    return {e.get("id") or e["connector"] for e in raw
            if isinstance(e, dict) and e.get("connector") in RETIRED and e["connector"] not in _registered}


def serving_id(settings: dict, capability: str) -> str | None:
    """Which connection settings.toml routes `capability` to, without building
    any (so no keys are needed). Raises ValueError on bad settings."""
    entries, settings = _here(settings)
    offers = {}
    for e in entries:
        cls = connector_class(e["connector"])
        offers[e["id"]] = (cls, cls.offered(_values(cls, e, first_of_kind=False)))
    return _routes(offers, settings).get(capability)


def load_connections(settings: dict, broken: list[str] | None = None) -> Connections:
    """Build every connection in settings.toml and route each capability.
    One that runs on another system only is left out (Connector.platforms).
    Raises ValueError, with a message for the user, on bad settings. Given a
    `broken` list, a connection that can't be built (its key missing: Deny on
    a Mac's Keychain prompt, say) is left out instead, with [capabilities]
    routes to it, and why goes on the list: the others still work."""
    connections: dict[str, Connector] = {}
    offers: dict[str, tuple] = {}
    entries, settings = _here(settings)
    left_out = set()
    for entry in entries:
        cls = connector_class(entry["connector"])
        first = not any(c.name == cls.name for c in connections.values())
        values = _values(cls, entry, first)
        try:
            connections[entry["id"]] = cls(values)
        except ValueError as e:   # say which one, when there are several
            why = f"connection {entry['id']!r}: {e}"
            if broken is None:
                raise ValueError(why) from None
            broken.append(why)
            left_out.add(entry["id"])
            continue
        offers[entry["id"]] = (cls, cls.offered(values))
    if left_out:
        settings = {**settings, "capabilities": {k: v for k, v in settings.get("capabilities", {}).items()
                                                 if v not in left_out}}
    return Connections(connections, _routes(offers, settings),
                       {cid: caps for cid, (_, caps) in offers.items()})


__all__ = ["Connector", "ConnectorError", "Connections", "Field", "NotConnected", "available",
           "connection_settings", "connector_class", "load_connections", "register", "serving_id"]
