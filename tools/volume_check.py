"""Are the recorded tapes complete? Each source's recorded volume against the
official volume, read-only:

  - a stock's shares, hour by hour, against Tradier's 1-minute bars
    (/markets/timesales, consolidated volume from every venue);
  - its options, per contract, against the day volume the option chain
    reports (the connection serving option_chains), over the expiration
    recorded today.

Tapes are the recorder's files, recorder/data/tape-<source>.sqlite; totals
are SUM(size * seen) of live prints (replay = 0), as the Flow tab counts.
Uses the installed app's saved connections and keys.

    python tools/volume_check.py NVDA --since "2026-12-10 20:00"
    python tools/volume_check.py NVDA --sources ibkr,tastytrade,tradier --expiration 2026-12-11

Built 2026-12-11 to check IBKR (stock trades), tastytrade (options) and
Tradier side by side on Mint (docs/feed-measurements.md has earlier runs).
"""

import argparse
import collections
import os
import sqlite3
import sys
import tomllib
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ET = ZoneInfo("America/New_York")
USER = Path(os.environ.get("OPEN_DASHBOARD_HOME") or Path.home() / ".local/share/OpenDashboard")


def connections():
    import connectors.tradier  # noqa: F401  (registers it)
    from connectors import load_connections, saved
    st_path = USER / "config/settings.toml"
    settings = tomllib.loads(st_path.read_text()) if st_path.exists() else {}
    eff = saved.effective(settings, USER / "config/connections.json", saved.Secrets(saved.SERVICE))
    return load_connections(eff, broken=[])


def tape(source: str):
    path = USER / "recorder/data" / f"tape-{source}.sqlite"
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True) if path.exists() else None


def official_shares(tradier, symbol: str, since: datetime, until: datetime) -> dict[str, int]:
    """{"YYYY-MM-DD HH:MM" ET minute: shares} from 1-minute bars, all sessions."""
    rows = tradier._timesales({"symbol": symbol, "interval": "1min", "session_filter": "all",
                               "start": since.strftime("%Y-%m-%d %H:%M"),
                               "end": until.strftime("%Y-%m-%d %H:%M")}, 60.0)
    return {r["time"][:16].replace("T", " "): int(r.get("volume") or 0) for r in rows}


def recorded_shares(db, symbol: str, since: datetime, until: datetime) -> dict[str, int]:
    out = collections.Counter()
    for minute_ms, shares in db.execute(
            """SELECT ts_ms / 60000 * 60000, SUM(size * seen) FROM stock_prints
                WHERE symbol = ? AND replay = 0 AND ts_ms >= ? AND ts_ms < ? GROUP BY 1""",
            (symbol, int(since.timestamp() * 1000), int(until.timestamp() * 1000))):
        out[datetime.fromtimestamp(minute_ms / 1000, ET).strftime("%Y-%m-%d %H:%M")] += shares
    return out


def recorded_options(db, symbol: str, expiration: str, since: datetime) -> dict[tuple, int]:
    """{(right, strike): contracts} of `expiration`, live prints since `since`."""
    return {(r, k): n for r, k, n in db.execute(
        """SELECT right, strike, SUM(size * seen) FROM prints
            WHERE expiration = ? AND replay = 0 AND ts_ms >= ? AND symbol LIKE ?
            GROUP BY right, strike""", (expiration, int(since.timestamp() * 1000), symbol + "%"))}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("symbol")
    p.add_argument("--sources", default="ibkr,tastytrade,tradier")
    p.add_argument("--since", help="ET, \"YYYY-MM-DD HH:MM\" (default: today 04:00)")
    p.add_argument("--until", help="ET (default: now, less 2 minutes for late bars)")
    p.add_argument("--expiration", help="options to check (default: none)")
    a = p.parse_args(argv)
    now = datetime.now(ET)
    since = (datetime.strptime(a.since, "%Y-%m-%d %H:%M").replace(tzinfo=ET) if a.since
             else now.replace(hour=4, minute=0, second=0, microsecond=0))
    until = (datetime.strptime(a.until, "%Y-%m-%d %H:%M").replace(tzinfo=ET) if a.until
             else (now - timedelta(minutes=2)).replace(second=0, microsecond=0))
    sources = [s for s in a.sources.split(",") if s]
    conns = connections()
    tradier = next(c for c in conns._state[0].values() if c.name == "tradier")
    print(f"== {a.symbol} {since:%Y-%m-%d %H:%M} to {until:%Y-%m-%d %H:%M} ET, checked {now:%H:%M} ET")

    official = official_shares(tradier, a.symbol, since, until)
    got = {s: recorded_shares(db, a.symbol, since, until) for s in sources if (db := tape(s))}
    print("\n-- shares by hour: recorded / official (Tradier 1-minute bars) --")
    hours = sorted({m[:13] for m in official} | {m[:13] for g in got.values() for m in g})
    print(f"{'hour':16}{'official':>12}" + "".join(f"{s:>20}" for s in got))
    totals = collections.Counter()
    for h in hours:
        off = sum(v for m, v in official.items() if m.startswith(h))
        totals["official"] += off
        cells = ""
        for s, g in got.items():
            v = sum(n for m, n in g.items() if m.startswith(h))
            totals[s] += v
            cells += f"{v:>12,} {100 * v / off:5.0f}%" if off else f"{v:>12,}    - "
        print(f"{h + ':00':16}{off:>12,}{cells}")
    off = totals["official"]
    print(f"{'total':16}{off:>12,}" + "".join(
        f"{totals[s]:>12,} {100 * totals[s] / off:5.0f}%" if off else f"{totals[s]:>12,}    - " for s in got))

    if a.expiration:
        print(f"\n-- {a.symbol} {a.expiration} options: recorded / chain day volume --")
        chain = conns.get("option_chains", a.symbol).chain(a.symbol, a.expiration)
        day_open = now.replace(hour=9, minute=30, second=0, microsecond=0)
        ref = {(c["right"], float(c["strike"])): int(c.get("volume") or 0) for c in chain}
        ref_total = sum(ref.values())
        print(f"chain ({conns.serving('option_chains', a.symbol)}): {ref_total:,} contracts over "
              f"{sum(1 for v in ref.values() if v)} traded contracts")
        for s in sources:
            db = tape(s)
            if db is None:
                continue
            rec = recorded_options(db, a.symbol, a.expiration, day_open)
            total = sum(rec.values())
            both = [k for k in ref if ref[k]]
            exact = sum(1 for k in both if rec.get(k, 0) == ref[k])
            print(f"{s:12} {total:>10,} = {100 * total / ref_total:5.1f}% of the chain"
                  f"; {exact}/{len(both)} contracts match exactly" if ref_total else f"{s:12} {total:>10,}")


if __name__ == "__main__":
    main()
