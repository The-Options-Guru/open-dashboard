"""Pure functions: decide which side initiated a print, and turn one stream
event (connectors/base.py, StreamSession) into the row store.py keeps. The
vendor's own message format is the connector's business, not this file's.
No I/O, so test_classify.py can exercise them directly."""

import math
import re

# Side of the print against the quote stamped on it (docs/tape-notes.md 6.10):
#   "ask"      at or above the ask   -- buyer-initiated
#   "bid"      at or below the bid   -- seller-initiated
#   "near_ask" inside, nearer the ask
#   "near_bid" inside, nearer the bid
#   "mid"      exactly at the midpoint -- genuinely unknown, never split 50/50
#   "none"     no usable quote (missing, zero ask, or crossed)
#
# near_* are kept apart from the at-quote buckets so a later reader can decide
# how far to trust the midpoint split. Complex-order legs print against the
# package, not this leg's quote, and nothing in the feed marks them -- they
# land in any bucket.


def classify_side(last, bid, ask):
    if last is None or bid is None or ask is None:
        return "none"
    if not all(math.isfinite(v) for v in (last, bid, ask)):
        return "none"
    if ask <= 0 or bid < 0 or bid > ask:
        return "none"
    if last >= ask:
        return "ask"
    if last <= bid:
        return "bid"
    # Compare 2*last against bid+ask in whole cents, so float noise (7.7 + 7.8
    # is 15.499999...) can't push an exact-midpoint print to one side.
    twice_last = round(last * 200)
    total = round((bid + ask) * 100)
    if twice_last == total:
        return "mid"
    return "near_ask" if twice_last > total else "near_bid"


_OCC = re.compile(r"^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")


def parse_occ(symbol):
    """"SPXW260923P07705000" -> dict(root, expiration, right, strike), or None."""
    m = _OCC.match(symbol or "")
    if not m:
        return None
    return {
        "root": m[1],
        "expiration": f"20{m[2]}-{m[3]}-{m[4]}",
        "right": m[5],
        "strike": int(m[6]) / 1000,
    }


def tick_row(event, rx_ms):
    """A stream `tick` event (connectors/base.py StreamSession) -> the spot
    row store.add_tick takes: {symbol, ts_ms, price, rx_ms}."""
    return {"symbol": event["symbol"], "ts_ms": event["ts_ms"], "price": event["price"],
            "rx_ms": rx_ms}


def stock_row(event, rx_ms):
    """A stream `stock` event -> a share print row with its side, as
    store.add_stock takes it."""
    return {
        "symbol": event["symbol"],
        "ts_ms": event["ts_ms"],
        "price": event["price"],
        "size": event["size"],
        "bid": event["bid"],
        "ask": event["ask"],
        "exch": event["exch"],
        "side": classify_side(event["price"], event["bid"], event["ask"]),
        "rx_ms": rx_ms,
        "cond": event.get("cond") or None,
    }


def print_row(event, rx_ms):
    """A stream `option` event -> a print row with its side, as store.add
    takes it, or None if the symbol isn't an OCC symbol."""
    occ = parse_occ(event["symbol"])
    if not occ:
        return None
    return {
        "symbol": event["symbol"],
        "root": occ["root"],  # not stored (the OCC symbol carries it); for per-root stats
        "expiration": occ["expiration"],
        "right": occ["right"],
        "strike": occ["strike"],
        "ts_ms": event["ts_ms"],
        "price": event["price"],
        "size": event["size"],
        "bid": event["bid"],
        "ask": event["ask"],
        "exch": event["exch"],
        "side": classify_side(event["price"], event["bid"], event["ask"]),
        "rx_ms": rx_ms,
    }
