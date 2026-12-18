"""Record a fixture for test_snapshot_recorded.py from your own connection.

    python -m tests.record_fixture

Fetches each response once, builds the snapshots from that same data, and
writes tests/fixtures/recorded/tradier_spx.json.gz. That folder is gitignored:
it's real market data from your account, and stays on your machine.

Re-record after a deliberate change to the GEX math; otherwise the recording
is what guards against an accidental one.
"""

import gzip
import json
from datetime import datetime
from pathlib import Path

from connectors import load_connections
from core.sessions import ET
from core.snapshot import build_snapshot
from server.config import load_settings

OUT = Path(__file__).parent / "fixtures" / "recorded" / "tradier_spx.json.gz"
SYMBOL, ROOT = "SPX", "SPXW"


class Recording:
    """Passes calls through to the real connections once and keeps the answers."""

    def __init__(self, chains, quotes):
        self.chains, self.quotes = chains, quotes
        self.calls = {"quote": {}, "expirations": {}, "chain": {}}

    def _once(self, kind, key, fetch):
        if key not in self.calls[kind]:
            self.calls[kind][key] = fetch()
        return self.calls[kind][key]

    def quote(self, symbol):
        return self._once("quote", symbol, lambda: self.quotes.quote(symbol))

    def expirations(self, symbol):
        return self._once("expirations", symbol, lambda: self.chains.expirations(symbol))

    def chain(self, symbol, expiration):
        return self._once("chain", f"{symbol}|{expiration}",
                          lambda: self.chains.chain(symbol, expiration))


def main():
    conns = load_connections(load_settings())
    rec = Recording(conns.get("option_chains"), conns.get("quotes"))
    # A fixed clock, so time-to-expiry, and so the snapshot, is reproducible.
    now = datetime.now(ET).replace(hour=14, minute=30, second=0, microsecond=0)
    expiration = rec.expirations(SYMBOL)[0]
    # Fetch everything first; then build both snapshots from the same answers.
    build_snapshot(rec, rec, SYMBOL, ROOT, "ALL", now, 0.05)
    expected = {"one": build_snapshot(rec, rec, SYMBOL, ROOT, expiration, now, 0.05),
                "all": build_snapshot(rec, rec, SYMBOL, ROOT, "ALL", now, 0.05)}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT, "wt", encoding="utf-8") as f:
        json.dump({"recorded": datetime.now(ET).isoformat(timespec="seconds"),
                   "now": now.isoformat(), "expiration": expiration,
                   "calls": rec.calls, "expected": expected}, f)
    print(f"wrote {OUT}: {len(rec.calls['chain'])} chains")


if __name__ == "__main__":
    main()
