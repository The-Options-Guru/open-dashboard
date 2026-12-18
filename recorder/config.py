"""Recorder configuration: connections, paths, the upload target and the stop time.

Data comes through the dashboard's connections (connectors/): the ones saved
from its Connections page, else its settings.toml (core/paths.py says where
each is; connectors/saved.py). The recorder needs one that provides
trade_stream, plus option_chains and quotes. Keys can also
come from the environment or recorder/.env (e.g. TRADIER_TOKEN). The upload
target is looked up in the environment, then recorder/.env, then
settings.toml. So on the machine running the dashboard nothing extra is
needed. Nothing here is Windows- or Linux-specific.

What to record is settings.toml's [recorder] combos and all_combos
(core/recording.py), which the dashboard reads too; --combos and
--all-combos override them for one run (the dashboard passes both).

The recorder records from one connection: --connection names it, else the
one serving trade_stream. Its id labels everything uploaded (the source,
server/store.py) and names the local tape file, recorder/data/tape-<id>.sqlite,
so recorders on two connections can run side by side without mixing.

Futures ("/ES:ESW") are recorded by a run of their own, --futures, over the
futures session (core/recording.py futures_window): its expiration is the
session's date (from 18:00 ET, tomorrow's), its stop time is on that date,
and its tape is tape-<id>-futures.sqlite, so it runs beside the stocks' run
on the same connection. Each run records only its own kind of combo."""

import argparse
import os
import sys
import tomllib
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# The recorder runs as scripts from recorder/; the connectors live beside it.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.paths import PATHS  # noqa: E402 -- needs ROOT on the path
from core.recording import parse_combos, recorded_combos  # noqa: E402
from core.sessions import session_date_of  # noqa: E402

SETTINGS_PATH = PATHS.settings
# The symbols saved from the dashboard's Recorder tab, which win over
# settings.toml (core/recording.py).
SAVED_PATH = PATHS.recording


def _load_toml(path):
    if not path.exists():
        return {}
    # utf-8-sig: a byte-order mark is fine (server/config.py read_toml).
    return tomllib.loads(path.read_bytes().decode("utf-8-sig"))


def _read_settings(path):
    """The upload settings from the dashboard's settings.toml, by the
    recorder's names."""
    s = _load_toml(path)
    server, recorder = s.get("server", {}), s.get("recorder", {})
    host = server.get("host", "127.0.0.1")
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    out = {
        "TAPE_INGEST_URL": recorder.get("ingest_url")
        or f"http://{host}:{server.get('port', 8787)}/api/tape/ingest",
        "TAPE_INGEST_TOKEN": recorder.get("ingest_token"),
    }
    return {k: v for k, v in out.items() if v}


def connect(cfg):
    """The connections the recorder streams and fetches chains through, as
    (trade_stream, option_chains, quotes). The stream is cfg.source's; chains
    and quotes come from it too when it provides them, else from whatever
    serves them. Exits with a message for the user when settings are wrong or
    nothing provides one of them."""
    from connectors import NotConnected, load_connections
    # Which recorder this process is, for a connector that must not collide
    # with the dashboard's own connection to the same program (IBKR's client
    # IDs, connectors/ibkr.py).
    os.environ["OPEN_DASHBOARD_RECORDER"] = "futures" if cfg.futures else "stocks"
    # recorder/.env may carry keys (TRADIER_TOKEN, ...); the environment wins.
    for k, v in _read_env_file(HERE / ".env").items():
        os.environ.setdefault(k, v)
    try:
        conns = load_connections(_connection_settings(cfg.settings_path, with_keys=True))
        mine, offers = conns.by_id(cfg.source), conns.offers(cfg.source)
        if "trade_stream" not in offers:
            raise ValueError(f"connection {cfg.source!r} has no trade stream to record")
        own = lambda cap: mine if cap in offers else conns.get(cap)  # noqa: E731
        return mine, own("option_chains"), own("quotes")
    except ValueError as e:
        raise SystemExit(f"recorder can't start: {e}") from None
    except NotConnected as e:
        raise SystemExit(f"recorder can't start: {e} (see the dashboard's Connections page)") from None


def _connection_settings(settings_path, with_keys):
    """settings.toml with the connections saved from the dashboard in place of
    its own, as the dashboard uses them. Raises ValueError."""
    from connectors import saved
    if with_keys:
        try:
            # Run from source and before the dashboard: as the dashboard does (server/app.py).
            saved.adopt_keys(PATHS.connections, saved.Secrets(), saved.Secrets(saved.SERVICE))
        except Exception:
            pass   # the credential store: the key is asked for as if never saved
    return saved.effective(_load_toml(settings_path), PATHS.connections,
                           saved.Secrets() if with_keys else None)


def _source(settings_path, asked):
    """The connection id to record from: --connection, else the one serving
    trade_stream. Exits with a message when there is none."""
    from connectors import serving_id
    if asked:
        return asked
    try:
        cid = serving_id(_connection_settings(settings_path, with_keys=False), "trade_stream")
    except ValueError as e:
        raise SystemExit(f"recorder can't start: {e}") from None
    if not cid:
        raise SystemExit("recorder can't start: no connection provides trade_stream "
                         "(see the dashboard's Connections page)")
    return cid


def _read_env_file(path):
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def _lookup(name, *files):
    if os.environ.get(name):
        return os.environ[name]
    for f in files:
        if f.get(name):
            return f[name]
    return None


def et_today():
    """Today's date in ET as YYYY-MM-DD -- the 0DTE expiration to record."""
    return datetime.now(ET).strftime("%Y-%m-%d")


def et_clock_today(hhmm, day=None):
    """"HH:MM" in ET -> that instant today (or on `day`, YYYY-MM-DD) in epoch
    ms. zoneinfo gets EST/EDT right."""
    h, m = (int(x) for x in hhmm.split(":"))
    d = datetime.fromisoformat(day).date() if day else datetime.now(ET).date()
    return int(datetime.combine(d, time(h, m), tzinfo=ET).timestamp() * 1000)


def load_config(argv=None):
    p = argparse.ArgumentParser(description="0DTE time & sales recorder")
    p.add_argument("--until", default=None,
                   help="stop time, HH:MM ET (default 16:05; with --futures 17:00 on the session's date)")
    p.add_argument("--futures", action="store_true",
                   help="record the futures combos (\"/ES:ESW\") over the futures session, "
                        "not the stocks' and indices'")
    p.add_argument("--expiration", default=None, help="YYYY-MM-DD (default: today in ET)")
    p.add_argument("--combos", default=None,
                   help="comma-separated SYMBOL:ROOT pairs to record "
                        "(default: settings.toml [recorder] combos)")
    p.add_argument("--all-combos", default=None,
                   help="SYMBOL:ROOT pairs recorded on every listed expiration, not only the front "
                        "one (default: settings.toml [recorder] all_combos; \"\" for none)")
    p.add_argument("--connection", default=None,
                   help="id of the connection to record from (default: the one serving trade_stream)")
    p.add_argument("--stop-on-stdin-close", action="store_true",
                   help="stop cleanly when stdin closes (how the dashboard runs it)")
    p.add_argument("--own-lines", action="store_true",
                   help="no other run records from this connection: a futures run whose connection "
                        "keeps futures options off to spare its lines (IBKR) records them after all")
    p.add_argument("--stock-trades-only", action="store_true",
                   help="the stocks' own prints only, no options: another connection records their "
                        "options (the Connections tab's Recorder (stock trades), connectors/base.py "
                        "STOCK_STREAM)")
    p.add_argument("--data-dir", default=None)
    p.add_argument("--top", type=int, default=15, help="summary only: strikes to list")
    args = p.parse_args(argv)
    if args.stock_trades_only and args.futures:
        raise SystemExit("recorder can't start: --stock-trades-only is for stocks, not --futures")

    local_env = _read_env_file(HERE / ".env")
    settings = _read_settings(SETTINGS_PATH)
    try:
        combos, all_combos = recorded_combos(_load_toml(SETTINGS_PATH), SAVED_PATH)
        if args.combos is not None:
            combos = parse_combos(args.combos)
        if args.all_combos is not None:
            all_combos = parse_combos(args.all_combos)
        combos += [c for c in all_combos if c not in combos]
    except ValueError as e:
        raise SystemExit(f"recorder can't start: {e}") from None
    # Each run records its own kind: a future's day isn't a stock's.
    combos = [c for c in combos if c.future == args.futures]
    all_combos = [c for c in all_combos if c.future == args.futures]
    if not combos:
        raise SystemExit("recorder can't start: nothing to record ([recorder] combos has no "
                         + ("futures)" if args.futures else "stocks or indices; futures record with --futures)"))
    source = _source(SETTINGS_PATH, args.connection)

    expiration = args.expiration or (session_date_of(datetime.now(ET), futures=True) if args.futures
                                     else et_today())
    data_dir = Path(os.environ.get("TAPE_DATA_DIR") or args.data_dir or PATHS.tape).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    return argparse.Namespace(
        settings_path=SETTINGS_PATH,
        combos=combos,
        all_combos=all_combos,
        # The connection recorded from: labels every upload (server/store.py).
        source=source,
        stop_on_stdin_close=args.stop_on_stdin_close,
        own_lines=args.own_lines,
        stock_trades_only=args.stock_trades_only,
        futures=args.futures,
        expiration=expiration,
        # 0DTE SPXW and SPY stop trading at 16:00 ET; a few minutes' grace catches
        # late prints. A timer can pass --until to override. It is on the
        # expiration's date: a futures session ends at 17:00 ET on its own,
        # which from 18:00 is tomorrow, and so does an overnight window's.
        until_ms=et_clock_today(args.until or ("17:00" if args.futures else "16:05"), expiration),
        # One file per connection (and kind), so two recorders never share one.
        db_path=data_dir / f"tape-{source}{'-futures' if args.futures else ''}.sqlite",
        # Upload to the dashboard's server (pusher.py). No URL = recording only.
        # The token is optional: the local server accepts this machine without one.
        ingest_url=_lookup("TAPE_INGEST_URL", local_env, settings),
        ingest_token=_lookup("TAPE_INGEST_TOKEN", local_env, settings),
        top=args.top,
    )
