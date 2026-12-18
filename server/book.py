"""The order book over time, for the Flow tab's order-book heatmap: resting
size at each price (recorder/ibkr_live.py's book-ibkr.sqlite snapshots) with
the trades that hit it (the symbol's own prints from whichever tape holds
them: tastytrade's futures tape on Mint). Read-only, while the recorders go
on writing (WAL). Only on the computer that records the book; elsewhere
`available` is false and says why.

Rules that are easy to undo:

  - **A column is the book as it last stood in that slice of time.** The
    window is cut into at most `columns` equal slices; each shows the last
    snapshot taken in it. A slice with none carries the one before forward
    while a recording session covered it, and is empty (a gap) when none
    did, so an outage never reads as a quiet book.
  - **Trades are summed per slice, price and side** (bought at the ask,
    sold at the bid, the rest unknown), as the tape's sides say, with how
    many prints made them up (a print and its repeats count once).
  - **Sizes are contracts (or shares) as IBKR reports them**, the heatmap
    scales colour per window, so a quiet hour still shows its walls.
"""

import json
import sqlite3
from pathlib import Path

from core.sessions import is_future

BOOK_FILE = "book-ibkr.sqlite"
MAX_COLUMNS = 900
MAX_WINDOW_MS = 6 * 3_600_000
MIN_WINDOW_MS = 10_000
BUY = ("ask", "near_ask")
SELL = ("bid", "near_bid")
# Futures ticks (the price step), for symbols whose prints are too few to
# show it.
TICKS = {"/ES": 0.25, "/MES": 0.25, "/NQ": 0.25, "/MNQ": 0.25, "/RTY": 0.1, "/M2K": 0.1,
         "/YM": 1.0, "/MYM": 1.0, "/CL": 0.01, "/GC": 0.1}


def _open(path: Path):
    if not path.exists():
        return None
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    db.execute("PRAGMA busy_timeout = 5000")
    return db


def has_book(folder: Path) -> bool:
    return (Path(folder) / BOOK_FILE).exists()


def latest_ms(folder: Path, symbol: str, before: int | None = None) -> int | None:
    """The newest snapshot of `symbol`, or the newest before `before` (ms)."""
    db = _open(Path(folder) / BOOK_FILE)
    if db is None:
        return None
    try:
        row = db.execute("SELECT MAX(ts_ms) FROM book WHERE symbol = ? AND ts_ms < ?",
                         (symbol, before or 2**62)).fetchone()
        return row[0] if row else None
    finally:
        db.close()


def sessions(db, symbol: str, a: int, b: int) -> list[list[int]]:
    """Merged recording spans of `symbol` overlapping [a, b)."""
    rows = db.execute("SELECT started_ms, ended_ms FROM book_sessions WHERE symbol = ? AND ended_ms >= ? "
                      "AND started_ms < ? ORDER BY started_ms", (symbol, a, b)).fetchall()
    out = []
    for s, e in rows:
        if out and s <= out[-1][1] + 5_000:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def _covered(spans, t0: int, t1: int) -> bool:
    return any(s < t1 and e > t0 for s, e in spans)


def columns_of(snapshots, spans, start: int, end: int, n: int) -> list[dict | None]:
    """`snapshots` [(ts, bids, asks)] ascending -> n columns over [start,
    end): the last snapshot in each, carried forward through covered
    slices with none, None where nothing was recording."""
    width = (end - start) / n
    cols: list[dict | None] = [None] * n
    i, last = 0, None
    # The book as it stood when the window opened.
    while i < len(snapshots) and snapshots[i][0] < start:
        last = snapshots[i]
        i += 1
    for c in range(n):
        t0, t1 = start + c * width, start + (c + 1) * width
        while i < len(snapshots) and snapshots[i][0] < t1:
            last = snapshots[i]
            i += 1
        if not _covered(spans, t0, t1):
            last = None      # a gap: the book before it isn't carried past it
            continue
        if last is not None:
            cols[c] = {"bids": last[1], "asks": last[2]}
    return cols


def trades_of(prints, start: int, end: int, n: int) -> list[list]:
    """[(ts, price, size*seen, side)] -> [[column, price, bought, sold, other, prints]]."""
    width = (end - start) / n
    agg: dict[tuple, list] = {}
    for ts, price, size, side in prints:
        c = int((ts - start) / width)
        if not 0 <= c < n:
            continue
        cell = agg.setdefault((c, price), [0, 0, 0, 0])
        cell[0 if side in BUY else 1 if side in SELL else 2] += size
        cell[3] += 1
    return [[c, p, *v] for (c, p), v in sorted(agg.items())]


def _trade_file(folder: Path, symbol: str, trade_source: str | None) -> Path | None:
    """The tape holding `symbol`'s own prints: the asked source's, else any."""
    folder = Path(folder)
    suffix = "-futures" if is_future(symbol) else ""
    if trade_source:
        p = folder / f"tape-{trade_source}{suffix}.sqlite"
        if p.exists():
            return p
    for p in sorted(folder.glob(f"tape-*{suffix}.sqlite"), key=lambda p: -p.stat().st_mtime):
        if (suffix or not p.stem.endswith("-futures")):
            return p
    return None


def read(folder: Path, symbol: str, end_ms: int, window_ms: int, columns: int = 600,
         trade_source: str | None = None) -> dict:
    folder = Path(folder)
    window_ms = max(MIN_WINDOW_MS, min(MAX_WINDOW_MS, int(window_ms)))
    n = max(10, min(MAX_COLUMNS, int(columns)))
    start, end = int(end_ms) - window_ms, int(end_ms)
    out = {"symbol": symbol, "available": False, "start": start, "end": end, "columns": [],
           "trades": [], "tick": TICKS.get(symbol), "recorder": has_book(folder)}
    db = _open(folder / BOOK_FILE)
    if db is None:
        out["reason"] = ("No order book is recorded on this computer. It comes from IBKR depth of book: "
                         "add an IBKR connection on the Connections tab, with IB Gateway running, and "
                         "the app records it.")
        return out
    try:
        spans = sessions(db, symbol, start - 60_000, end)
        # Only what the columns use: the book as the window opened, and the
        # last snapshot in each column (SQLite takes the bare columns from
        # the MAX row). Hours at 4 snapshots a second would otherwise mean
        # tens of thousands of rows parsed per request.
        before = db.execute("""SELECT ts_ms, bids, asks FROM book WHERE symbol = ? AND ts_ms >= ? AND ts_ms < ?
                               ORDER BY ts_ms DESC LIMIT 1""", (symbol, start - 60_000, start)).fetchall()
        inside = db.execute("""SELECT MAX(ts_ms), bids, asks FROM book WHERE symbol = ? AND ts_ms >= ? AND ts_ms < ?
                               GROUP BY (ts_ms - ?) * ? / ? ORDER BY 1""",
                            (symbol, start, end, start, n, window_ms)).fetchall()
        rows = before + inside
    finally:
        db.close()
    if not rows:
        out["reason"] = f"No order book for {symbol} in this window."
        out["spans"] = spans
        return out
    snaps = [(ts, json.loads(b), json.loads(a)) for ts, b, a in rows]
    cols = columns_of(snaps, spans, start, end, n)
    out.update(available=True, spans=spans, columns=cols, width=(end - start) / n)

    path = _trade_file(folder, symbol, trade_source)
    if path is not None:
        tdb = _open(path)
        try:
            # Summed per column, price and side in SQLite (trades_of's rules).
            buy, sell = ",".join("?" * len(BUY)), ",".join("?" * len(SELL))
            rows_t = tdb.execute(f"""
                SELECT (ts_ms - ?) * ? / ? AS c, price,
                       SUM(CASE WHEN side IN ({buy}) THEN size * seen ELSE 0 END),
                       SUM(CASE WHEN side IN ({sell}) THEN size * seen ELSE 0 END),
                       SUM(CASE WHEN side IN ({buy}) OR side IN ({sell}) THEN 0 ELSE size * seen END),
                       COUNT(*)
                FROM stock_prints WHERE symbol = ? AND ts_ms >= ? AND ts_ms < ?
                GROUP BY c, price ORDER BY c, price""",
                (start, n, window_ms, *BUY, *SELL, *BUY, *SELL, symbol, start, end)).fetchall()
        finally:
            tdb.close()
        out["trades"] = [[int(c), p, b, s, o, k] for c, p, b, s, o, k in rows_t if 0 <= c < n]
        out["tradeSource"] = path.stem.removeprefix("tape-").removesuffix("-futures")
    if out["tick"] is None:
        prices = sorted({p for _, b, a in snaps[-50:] for p, _ in b + a})
        steps = [round(y - x, 6) for x, y in zip(prices, prices[1:]) if y > x]
        out["tick"] = min(steps) if steps else 0.01
    return out
