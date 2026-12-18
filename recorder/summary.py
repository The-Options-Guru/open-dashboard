"""Read back one expiration's tape, per root: totals by side, repeat rate,
connection gaps, and the strikes with the most one-sided flow.

Every contract total is SUM(size * seen), not SUM(size): same-millisecond
repeats are real fills (store.py), and dropping them undercounts by ~13%.

    python summary.py [--expiration YYYY-MM-DD] [--top 15] [--combos SPX:SPXW,SPY:SPY,QQQ:QQQ,NDX:NDXP]
"""

import sqlite3
from datetime import datetime

from config import ET, load_config


def et(ms):
    return "-" if ms is None else f"{datetime.fromtimestamp(ms / 1000, ET):%H:%M:%S}"


def main():
    cfg = load_config()
    if not cfg.db_path.exists():
        print(f"no tape at {cfg.db_path}")
        return
    db = sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    exp = cfg.expiration

    print("Connections:")
    for s in db.execute("SELECT * FROM sessions WHERE expiration = ? ORDER BY id", (exp,)):
        roots = s["roots"] if "roots" in s.keys() and s["roots"] else "SPXW"
        print(f"  #{s['id']} {et(s['started_ms'])} -> {et(s['ended_ms'])} [{roots}] "
              f"{s['end_reason'] or '(open or killed)'}")

    for combo in cfg.combos:
        print()
        summarize_root(db, cfg, exp, combo.root)
    db.close()


def summarize_root(db, cfg, exp, root):
    # GLOB on root + digit, so "SPX" never sweeps in "SPXW" (see pusher.aggregate).
    where = "expiration = ? AND symbol GLOB ? || '[0-9]*'"
    t = db.execute(f"""
        SELECT COUNT(*) n_rows, SUM(seen) events, SUM(size * seen) contracts,
               SUM(replay) replays, MIN(ts_ms) first, MAX(ts_ms) last
        FROM prints WHERE {where}""", (exp, root)).fetchone()
    if not t["n_rows"]:
        print(f"{root} {exp}: no prints")
        return
    repeats = t["events"] - t["n_rows"]
    print(f"{root} {exp}: {t['n_rows']} distinct print rows, {t['contracts']} contracts, "
          f"{et(t['first'])}-{et(t['last'])} ET")
    print(f"  {t['events']} prints incl. {repeats} same-ms repeats "
          f"({100 * repeats / t['events']:.1f}%) | first seen in a replay: {t['replays']}")

    print("\nContracts by side:")
    sides = {r["side"]: r for r in db.execute(
        f"SELECT side, SUM(size * seen) c, SUM(seen) n FROM prints WHERE {where} GROUP BY side",
        (exp, root))}
    for s in ("ask", "near_ask", "mid", "near_bid", "bid", "none"):
        if s in sides:
            r = sides[s]
            print(f"  {s:<9} {r['c']:>9}  {100 * r['c'] / t['contracts']:5.1f}%  ({r['n']} prints)")

    # Buyer- minus seller-initiated contracts per strike and side. near_* are
    # counted with their side; mid and none are left out rather than guessed.
    rows = db.execute(f"""
        SELECT strike, right,
          SUM(CASE WHEN side IN ('ask','near_ask') THEN size * seen ELSE 0 END) buy,
          SUM(CASE WHEN side IN ('bid','near_bid') THEN size * seen ELSE 0 END) sell,
          SUM(size * seen) total
        FROM prints WHERE {where} GROUP BY strike, right""", (exp, root)).fetchall()
    rows.sort(key=lambda r: abs(r["buy"] - r["sell"]), reverse=True)
    print("\nMost one-sided strikes (buy - sell, contracts):")
    print("  strike  right      buy     sell     net   total")
    for r in rows[:cfg.top]:
        print(f"  {r['strike']:>6g}  {r['right']:<5} {r['buy']:>8} {r['sell']:>8} "
              f"{r['buy'] - r['sell']:>7} {r['total']:>7}")


if __name__ == "__main__":
    main()
