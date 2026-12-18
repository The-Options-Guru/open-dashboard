"""Is IBKR's tick-by-tick tape every trade? Sets tape-ibkr.sqlite (recorder/
ibkr_live.py) against another recorder's tape (Tradier's by default) over
the same minutes: shares and prints per stock, and per exchange, plus how
much of the window each was connected. Read-only.

    python tools/ibkr_compare.py                    # the last 30 minutes
    python tools/ibkr_compare.py --minutes 120 --other tastytrade
    python tools/ibkr_compare.py --data-dir ~/.local/share/OpenDashboard/recorder/data

Also prints ibkr-live-status.json: IBKR's own day volume over the time the
recorder has run, against the shares it recorded (`complete`).
"""

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _open(path: Path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True) if path.exists() else None


def covered_ms(db, symbol: str, a: int, b: int) -> int:
    """How much of [a, b) a session naming `symbol` was connected."""
    rows = db.execute("""SELECT started_ms, ended_ms FROM sessions
                          WHERE ended_ms > ? AND started_ms < ? AND stocks IS NOT NULL
                            AND (',' || stocks || ',') LIKE '%,' || ? || ',%'""", (a, b, symbol)).fetchall()
    spans = sorted((max(s, a), min(e, b)) for s, e in rows)
    total, end = 0, a
    for s, e in spans:
        s = max(s, end)
        if e > s:
            total += e - s
            end = e
    return total


def totals(db, symbol: str, a: int, b: int):
    shares, prints = db.execute("SELECT COALESCE(SUM(size * seen), 0), COALESCE(SUM(seen), 0) FROM stock_prints "
                                "WHERE symbol = ? AND ts_ms >= ? AND ts_ms < ?", (symbol, a, b)).fetchone()
    by = dict(db.execute("SELECT exch, SUM(size * seen) FROM stock_prints WHERE symbol = ? AND ts_ms >= ? "
                         "AND ts_ms < ? GROUP BY exch", (symbol, a, b)).fetchall())
    return int(shares), int(prints), by


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--minutes", type=int, default=30)
    p.add_argument("--end-ms", type=int, default=None, help="window end (default: 1 minute ago)")
    p.add_argument("--other", default="tradier", help="the connection to compare with")
    p.add_argument("--symbols", default="", help="default: every stock in the IBKR tape")
    p.add_argument("--data-dir", default=None)
    a = p.parse_args(argv)
    if a.data_dir is None:
        from core.paths import PATHS
        a.data_dir = str(PATHS.tape)
    data = Path(a.data_dir).expanduser()
    ib, other = _open(data / "tape-ibkr.sqlite"), _open(data / f"tape-{a.other}.sqlite")
    if ib is None:
        sys.exit(f"no {data / 'tape-ibkr.sqlite'}: run recorder/ibkr_live.py --tape first")
    end = a.end_ms or (int(time.time() * 1000) // 60_000 - 1) * 60_000
    start = end - a.minutes * 60_000
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()] or \
        [r[0] for r in ib.execute("SELECT DISTINCT symbol FROM stock_prints WHERE ts_ms >= ?", (start,))]
    print(f"window {time.strftime('%Y-%m-%d %H:%M', time.localtime(start / 1000))} - "
          f"{time.strftime('%H:%M', time.localtime(end / 1000))} ({a.minutes} min), ibkr vs {a.other}")
    for sym in syms:
        s1, p1, by1 = totals(ib, sym, start, end)
        c1 = covered_ms(ib, sym, start, end) / (end - start)
        line = f"\n{sym}: ibkr {s1:,} shares / {p1:,} prints (connected {c1:.0%})"
        if other is not None:
            s2, p2, by2 = totals(other, sym, start, end)
            c2 = covered_ms(other, sym, start, end) / (end - start)
            line += f" | {a.other} {s2:,} / {p2:,} (connected {c2:.0%})"
            if s2:
                line += f" | ibkr/{a.other} {s1 / s2:.2f}x"
        print(line)
        exch = sorted(set(by1) | set((other and by2) or {}), key=lambda e: -(by1.get(e, 0)))
        for e in exch:
            o = f"{(by2 if other else {}).get(e, 0):>14,}" if other else ""
            print(f"   {e or '?':>10} {by1.get(e, 0):>14,} {o}")
    st = data / "ibkr-live-status.json"
    if st.exists():
        print("\nibkr-live-status.json (IBKR's own day volume since the stream started):")
        for sym, v in json.loads(st.read_text()).get("stocks", {}).items():
            print(f"   {sym}: recorded {v['shares_since_start']:,} vs IBKR volume {v['ibkr_volume_since_start']}"
                  f" -> complete {v['complete']}")


if __name__ == "__main__":
    main()
