"""The local web server: serves the shell (web/) and the modules (modules/),
and answers the routes that belong to no one tab:

    /api/roots, /api/expirations   the shell's selection bar
    /api/tape/*                    uploads from the recorder (server/tape.py)
    /api/connections/*             what's connected, and the Connections page
                                   (server/connections_api.py)
    /api/about/*                   the terms and their acknowledgement (server/about.py)
    /api/modules                   the tabs
    /api/license/*                 free or premium, and signing in (server/license.py)
    /api/chart/*                   the charts' bars and settings (server/charts.py)
    /api/updates/*                 a newer version, and installing it (server/updates.py)
    /api/phone*, /api/viewer       watching from a paired phone (server/phone.py)

It also runs the recorder during market hours (server/recorder_job.py),
started with the app and stopped cleanly with it, and, when the Recorder
tab's testing switches ask for it, a recorder per source and a capture of
every source's chains (server/source_test.py).

Each module's own routes live in its api.py, under /api/m/<name>/. Data
comes from the connections in settings.toml, asked for by capability
(connectors/); nothing leaves this machine except the calls to those
connections and to the license service (server/license.py: the unlock, the
Chat tab's messages, and server/updates.py's look for a newer version).
"""

import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from connectors import Connections, ConnectorError, NotConnected, saved
from connectors.base import FUTURES_STREAM, STOCK_STREAM, InsiderTrades
from core.paths import PATHS
from core.snapshot import MAX_EXPIRATIONS
from . import params, tape
from . import about, charts, connections_api, diagnostics, forget, license, phone, updates
from .config import load_settings
from .guard import LocalOnly
from . import remote as remote_data
from .license import FREE, License, PremiumRequired
from .book_job import BookJob
from .recorder_job import FREE_LIMIT as FREE_RECORDING_LIMIT, ExtraRecorders, RecorderJob, Recording
from .source_test import CaptureJob, CaptureStore, SourceTest, TestSettings
from .modules import describe as describe_modules, discover as discover_modules, mount as mount_modules
from .store import InsiderKeep, Store
from .tape_files import CleanupSettings, TapeFiles

log = logging.getLogger("open-dashboard")



def _connect(settings: dict) -> tuple[Connections, str]:
    """The connections saved from the Connections page, else the ones in
    settings.toml, and "" -- or none and why not. A connection that can't be
    built (a missing key, say) never stops the app or the other connections:
    it starts without that one, and says so."""
    try:
        return connections_api.build(saved.effective(settings, PATHS.connections, saved.Secrets()))
    except ValueError as e:
        log.warning("no connections: %s", e)
        return Connections({}, {}), str(e)


settings = load_settings()
try:
    saved.move_keys(PATHS.connections, saved.Secrets())
except Exception as e:  # the file or the credential store: the key still works from the file
    log.warning("couldn't move a saved key to the credential store: %s", e)
try:
    # Run from source: start from the installed app's keys (a no-op installed).
    if n := saved.adopt_keys(PATHS.connections, saved.Secrets(), saved.Secrets(saved.SERVICE)):
        log.info("copied %d key(s) from the installed app's names to this source copy's", n)
except Exception as e:  # the credential store: the Connections tab asks for the key
    log.warning("couldn't copy the installed app's keys: %s", e)
connections, connection_problem = _connect(settings)
connections_state = connections_api.ConnectionsState(connections, PATHS.connections, saved.Secrets())
connections_state.problem = connection_problem
app_license = License(settings, saved.Secrets())
# Each tab lives in modules/<name>/ (server/modules.py); mounted further down.
MODULES = discover_modules(PATHS.modules)
_RECORDER_FREE = any(m.name == "recorder" and m.tier == FREE for m in MODULES)


def futures_source(conns) -> str | None:
    """The connection the futures recorder records from: the one serving
    futures_stream, the Connections tab's "Recorder (futures)" choice. Left
    unchosen it follows the stock recorder's (trade_stream) whenever that
    streams futures, even IBKR, which records only the futures' own prints
    while it also records stocks (user, 2026-11-25: "choosing ibkr for it to
    default to tastytrade is not helpful"); connectors/__init__.py _routes."""
    return conns.serving(FUTURES_STREAM)


def stock_trades_source(conns) -> str | None:
    """The connection recording the stocks' own prints apart from their
    options: the one serving stock_stream, the Connections tab's "Recorder
    (stock trades)", when it isn't trade_stream's. None while they're the
    same, as unless chosen: the main recorder records both."""
    cid = conns.serving(STOCK_STREAM)
    return cid if cid and cid != conns.serving("trade_stream") else None


def futures_compare_sources(conns, wanted) -> list[str]:
    """[recorder] futures_compare in settings.toml: connections to record the
    futures on the list from as well, to compare their tapes (user,
    2026-12-06: IBKR's /ES beside tastytrade's). Each named connection that
    streams futures and isn't the one futures_source picks; read at start,
    so a change takes a restart."""
    if isinstance(wanted, str):
        wanted = [wanted]
    main = futures_source(conns)
    ids = {e["id"] for e in conns.describe()["connections"]}
    out = []
    for cid in wanted or []:
        if (isinstance(cid, str) and cid in ids and cid != main and cid not in out
                and getattr(conns.by_id(cid), "streams_futures", False)):
            out.append(cid)
    return out


def recorder_streams(conns, cid: str | None) -> int | None:
    """How many streams connection `cid` lets the recorder hold, or None."""
    try:
        return getattr(conns.by_id(cid), "recorder_streams", None) if cid else None
    except ValueError:
        return None


def recording_allowed() -> bool:
    """The recorders and tape uploads follow the Recorder tab's tier: while
    it is premium, a free copy records nothing."""
    return _RECORDER_FREE or app_license.premium


# Recorded data from another computer (server/remote.py): a pairing made on
# the About tab, or a [remote] section in settings.toml.
_remote = settings.get("remote", {})
remote = remote_data.Remote(_remote.get("url", ""), _remote.get("token", ""), PATHS.remote,
                            secrets=saved.Secrets())


def recorders_allowed() -> bool:
    """This copy's own recorders: as recording_allowed, and paused while the
    Recorder tab is another computer's (server/remote.py), which records
    instead: what they'd record here wouldn't be shown, and both would
    stream from the same accounts."""
    return recording_allowed() and not remote.active


try:
    # What the recorder records: the app's saved list, else settings.toml.
    # A free copy records one symbol; premium as many as the vendor's stream takes.
    recording = Recording(settings, PATHS.recording,
                          limit=lambda: None if app_license.premium else FREE_RECORDING_LIMIT,
                          hours_path=PATHS.recording_hours)
    recorder = RecorderJob(PATHS.app, settings, recording, connections.serving("trade_stream"),
                           PATHS.recorder_logs, allowed=recorders_allowed)
    # The futures on the list, over the futures session (server/recorder_job.py).
    futures_recorder = RecorderJob(PATHS.app, settings, recording, futures_source(connections),
                                   PATHS.recorder_logs, tag="futures", allowed=recorders_allowed,
                                   futures=True)
    # Each knows the other: whether the futures run has its connection's
    # lines to itself (RecorderJob.own_lines).
    recorder.sibling, futures_recorder.sibling = futures_recorder, recorder
    recorder.streams = recorder_streams(connections, recorder.source)
    futures_recorder.streams = recorder_streams(connections, futures_recorder.source)
    # The stocks' own prints from another connection than their options',
    # when the Connections tab says so (server/recorder_job.py); off otherwise.
    stock_recorder = RecorderJob(PATHS.app, settings, recording, stock_trades_source(connections),
                                 PATHS.recorder_logs, tag="stocks", allowed=recorders_allowed,
                                 stock_trades_only=True)
    stock_recorder.streams = recorder_streams(connections, stock_recorder.source)
    for _a in (recorder, futures_recorder, stock_recorder):
        _a.others = [_b for _b in (recorder, futures_recorder, stock_recorder) if _b is not _a]
    # The same futures from other connections too, when settings.toml asks:
    # each under its own connection id, so the tapes never mix and the Flow
    # tab's Trades menu switches between them.
    compare_recorders = []
    for _cid in futures_compare_sources(connections, settings.get("recorder", {}).get("futures_compare")):
        _job = RecorderJob(PATHS.app, settings, recording, _cid, PATHS.recorder_logs,
                           tag="futures-" + _cid, allowed=recorders_allowed, futures=True)
        _job.sibling = recorder
        _job.streams = recorder_streams(connections, _cid)
        compare_recorders.append(_job)
    # The order book for the Flow tab's heatmap, while IBKR is set up.
    book_recorder = BookJob(PATHS.app, settings, recording, connections, PATHS.recorder_logs,
                            allowed=recorders_allowed)
except ValueError as e:  # a bad symbol list or time: say so plainly
    sys.exit(f"Open Dashboard can't start: {e}")
# Testing the sources against each other is the developer's tool, in a copy
# run from source only: it asks every connection for chains as often as
# every 30 seconds, around the clock, which a member could leave running
# into their providers' limits and lose a key over. The installed app has
# none of it (the Recorder tab hides the section), whatever an earlier
# version saved in data/source-test.json.
source_test = None
if not app_license.frozen:
    test_settings = TestSettings(PATHS.source_test)
    capture_store = CaptureStore(PATHS.capture)
    source_test = SourceTest(test_settings, capture_store,
                             CaptureJob(connections, recording, test_settings, capture_store,
                                        allowed=recorders_allowed),
                             ExtraRecorders(PATHS.app, settings, recording, PATHS.recorder_logs,
                                            allowed=recorders_allowed), connections)


def _restart_recorders(why: str) -> None:
    recorder.restart(why)
    futures_recorder.restart(why)
    stock_recorder.restart(why)
    for job in compare_recorders:
        job.restart(why)
    book_recorder.restart(why)
    if source_test:
        source_test.extra.restart(why)
        source_test.capture.wake()


def _license_changed() -> None:
    """Signing in starts the recorders at once; signing out stops them, and
    the phone listener (server/phone.py)."""
    phone_access.sync()
    _restart_recorders("premium changed")


app_license.on_change(_license_changed)
# Reading another computer's recordings pauses this one's recorders; back
# to this computer's starts them again.
remote.on_change(lambda: _restart_recorders("recorded data from another computer switched"))
# Keeps the recorder's tape from growing forever (the Recorder tab's setting).
tape_files = TapeFiles(PATHS.tape, PATHS.recorder_logs, CleanupSettings(PATHS.tape_cleanup))
# Rows stored before sources existed came from whatever served these then.
store = Store(PATHS.database,
              {"chains": connections.serving("option_chains"), "tape": connections.serving("trade_stream")})
if store.migrated:
    log.info("labelled existing data with its source: %s", ", ".join(store.migrated))


def _keep_insider_filings(conns: Connections) -> None:
    """Each insider_trades connection keeps the filings it reads in the
    store, so a restart doesn't read them again (InsiderTrades.keep)."""
    for entry in conns.describe()["connections"]:
        c = conns.by_id(entry["id"])
        if isinstance(c, InsiderTrades):
            c.keep = InsiderKeep(store, entry["id"])


_keep_insider_filings(connections)
connections.on_change(_keep_insider_filings)

DEFAULT_SYMBOL = str(settings.get("dashboard", {}).get("default_symbol", "SPX")).upper()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Kept in server.log, which otherwise has only warnings: a log someone
    # sends says which version, PC and setup wrote it.
    log.info("started: %s", diagnostics.summary(app_license, connections), extra={"keep": True})
    recorder.start()
    futures_recorder.start()
    stock_recorder.start()
    for job in compare_recorders:
        job.start()
    book_recorder.start()
    if source_test:
        source_test.start()
    tape_files.start()
    # The tabs' own background jobs (server/modules.py make_jobs).
    module_jobs.start()
    app_license.start()
    app_updates.start()
    phone_access.sync()
    yield
    phone_access.stop()
    app_updates.stop()
    app_license.stop()
    module_jobs.stop()
    tape_files.stop()
    # Ctrl+C or closing the dashboard: the recorders flush and stop first.
    if source_test:
        source_test.stop()
    book_recorder.stop()
    for job in compare_recorders:
        job.stop()
    stock_recorder.stop()
    futures_recorder.stop()
    recorder.stop()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
# Recorded data from another computer, while paired and on (server/remote.py).
# Added before LocalOnly, so it runs after the guard.
app.add_middleware(remote_data.RemoteData, remote=remote)
# Added last, so it runs first: nothing reaches a route unless it passes.
app.add_middleware(LocalOnly, allowed_hosts=settings.get("server", {}).get("allowed_hosts", []))


@app.exception_handler(NotConnected)
async def not_connected(request: Request, e: NotConnected):
    # A feature whose data nobody provides says which kind is missing, so the
    # page can ask the user to connect one rather than show a generic error.
    return JSONResponse({"error": str(e), "capability": e.capability}, 503)


@app.exception_handler(PremiumRequired)
async def premium_required(request: Request, e: PremiumRequired):
    # 402: the page shows the tab locked rather than an error.
    return JSONResponse({"error": str(e), "premium": True, "module": e.module}, 402)


@app.middleware("http")
async def no_store(request: Request, call_next):
    res = await call_next(request)
    if request.url.path.startswith("/api/"):
        # A cached snapshot would break the age check the refresh model rests on.
        res.headers["cache-control"] = "no-store"
    else:
        # Page files are revalidated on every load (a 304 when unchanged), so
        # after an update the browser never runs an old script against the
        # new server's routes. Without it, it reused a cached dashboard.js
        # that still called the routes 2c moved.
        res.headers["cache-control"] = "no-cache"
    return res


# -- the selection bar (web/js/selection.js) ----------------------------------

@app.get("/api/roots")
def roots(request: Request):
    symbol = params.symbol(request.query_params.get("symbol"), DEFAULT_SYMBOL)
    try:
        return {"symbol": symbol, "roots": connections.get("option_chains", symbol).option_roots(symbol)}
    except (ConnectorError, NotConnected) as e:
        log.warning("roots: %s", e)
        # The root selector must stay usable, so this answers 200.
        return {"symbol": symbol, "roots": [symbol], "error": "data provider unavailable"}


@app.get("/api/expirations")
def expirations(request: Request):
    """The nearest expirations; with `root`, the nearest that root lists.
    A future's that are over are left out (params.upcoming)."""
    symbol = params.symbol(request.query_params.get("symbol"), DEFAULT_SYMBOL)
    root = request.query_params.get("root")
    try:
        chains = connections.get("option_chains", symbol)
        if root:
            listed = chains.root_expirations(symbol).get(params.symbol(root, symbol)) or []
        else:
            listed = chains.expirations(symbol)
        return {"symbol": symbol, "expirations": params.upcoming(symbol, listed)[:MAX_EXPIRATIONS]}
    except ConnectorError as e:
        log.warning("expirations: %s", e)
        return JSONResponse({"symbol": symbol, "expirations": [],
                             "error": "data provider unavailable"}, 502)


# -- tape uploads (recorder) --------------------------------------------------

app.include_router(tape.make_router(store, settings.get("recorder", {}).get("ingest_token") or None,
                                    allowed=recording_allowed))


app.include_router(connections_api.make_router(connections_state))
app.include_router(about.make_router(PATHS))
# How the app stops: set by server/__main__.py (the server) and server/window.py
# (the window), whichever it runs in.
app.state.stop = lambda: None
app.include_router(forget.make_router(lambda: app.state.stop()))
# A newer version: found, downloaded and installed from the About tab. The
# page is told when a recorder is running, which installing would stop.
app_updates = updates.Updates(
    PATHS.updates, settings, log_file=PATHS.server_log.parent / "update-install.log",
    busy=lambda: any(job.status()["pid"] for job in (recorder, futures_recorder, stock_recorder,
                                                          *compare_recorders)))
app.include_router(updates.make_router(app_updates, lambda: app.state.stop()))
app.include_router(diagnostics.make_router(app_license, connections, PATHS.server_log,
                                           PATHS.recorder_logs))
# Paired phones watching through a second listener (server/phone.py).
phone_access = phone.PhoneAccess(
    app, phone.Phones(PATHS.phones), lambda: app_license.premium,
    port=int(settings.get("phone", {}).get("port", phone.DEFAULT_PORT)))
app.include_router(phone.make_router(phone_access))


# The recorder follows whichever connection serves trade_stream; the futures
# recorder, whichever streams futures.
connections.on_change(lambda c: recorder.set_source(
    c.serving("trade_stream"), recorder_streams(c, c.serving("trade_stream"))))
connections.on_change(lambda c: futures_recorder.set_source(
    futures_source(c), recorder_streams(c, futures_source(c))))
connections.on_change(lambda c: stock_recorder.set_source(
    stock_trades_source(c), recorder_streams(c, stock_trades_source(c))))


# -- modules ----------------------------------------------------------------
# Mounted here, before the catch-alls below, which would otherwise answer
# their URLs first. The jobs named here are the app's, which the recorder
# and the tape uploads above run on; each tab makes its own.

module_jobs = mount_modules(app, MODULES, connections, store, settings, recording,
                            {"recorder": recorder, "recorder_futures": futures_recorder,
                             "recorder_stocks": stock_recorder,
                             "source_test": source_test, "tape_files": tape_files}, app_license,
                            remote=remote)


@app.get("/api/modules")
def modules_info():
    """The tabs the page draws, in order, with any capability they lack and
    whether they're locked."""
    return describe_modules(MODULES, connections, app_license)

app.include_router(license.make_router(app_license))
app.include_router(remote_data.make_router(remote))
# The charts' bars and settings, shared by the Chart and GEX tabs.
app.include_router(charts.make_router(connections, PATHS.charts, app_license, PATHS.web / "indicators"))


@app.get("/api/{rest:path}")
def api_not_found(rest: str):
    return JSONResponse({"error": "not found"}, 404)


app.mount("/", StaticFiles(directory=PATHS.web, html=True), name="web")
