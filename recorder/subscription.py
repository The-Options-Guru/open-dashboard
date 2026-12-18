"""Fitting the stream subscription under the vendor's caps.

How big a subscription may be is the connector's to say (TradeStream.
stream_fits in connectors/base.py); which symbols to drop when it's too big
is decided here, the same for every vendor.

The history behind it, on Tradier: a subscribe is one message carrying every
symbol, and the market-events WebSocket refuses it two ways, both probed
2026-09-30:

 - more than 2,000 symbols: close 1007 "too many symbols requested"
   (2,000 accepted, 2,001 refused). The binding one.
 - a text message over 65,536 characters: close 1009 "message too big"
   (65,518 accepted, 65,980 refused). Only reachable past ~2,800 symbols,
   so it fires first on a list that is far over the count cap.

An ordinary day's four 0DTE chains are ~1,970 symbols -- 30 under the cap.
That day was quarter-end and listed 3,334 (75.5 KB), so every connect was
refused (1009) and nothing recorded from 09:20 ET until this fix.

A second subscribe on the same socket *replaces* the first, so the list can't
be split across messages. Several connections can, though: since 2026-10-27
the recorder holds up to the connector's `recorder_streams` of them
(connectors/base.py TradeStream), and split() shares the list over them --
each contract on exactly one, since one print arriving twice would count as
two fills (store.py). Measured 2026-10-26: Tradier allows about nine sessions
an account, tastytrade had no account cap found.
So when the whole list doesn't fit them all, the contracts furthest from spot go first,
ranked by relative distance (|strike / spot - 1|) so SPXW and SPY strikes are
comparable. The underlyings are always kept. With "all expirations" on, every
combo's front expiration is ranked ahead of every later one: the front chains
are kept whole when they fit, and the later ones get the room left, nearest
the money first (2026-10-17: SPX alone lists ~12,000 contracts over 52
expirations, against a 2,000 cap). A chain refresh that lists new
strikes mid-session goes through the same fit, so an ordinary day that grows
past 2,000 trims its far wing instead of losing the connection.

When the list is over the cap, a front expiration is kept only within
FRONT_RANGE of spot (5%), not whole, since 2026-10-18: five full days of
SPXW 0DTE tape (2.04 million contracts, 10-12 to 10-16) traded 99.5% of
their contracts within 5% of spot and 99.9% within 10%, and /ES lists its
dailies from strike 100 to 10,100 (734 contracts; 308 within 5%). The
room that frees goes to the later expirations, nearest the money first.
The window follows spot: every chain refresh fits again.

Pure functions, so test_subscription.py can exercise them without a socket."""


def strike_of(occ):
    """"SPXW260930C06700000" -> 6700.0. OCC's last 8 digits are strike x 1000."""
    return int(occ[-8:]) / 1000


# How far from spot a front expiration is kept when the list is over the cap.
FRONT_RANGE = 0.05


def fit(chains, spots, root_underlying, underlyings, fits, front=None, front_range=FRONT_RANGE):
    """Choose the symbols to subscribe.

    chains: {leg: [OCC symbols]}, a leg being a root or (root, expiration);
    spots: {underlying: price} (may be missing some); root_underlying: {leg:
    underlying}; fits(symbols) -> bool says whether one subscription can carry
    a list; front: the legs to keep before any other (None: all alike), each
    only within `front_range` of spot (None: whole).
    Returns (symbols, cutoff) where symbols is sorted and cutoff is the
    relative distance from spot of the last contract kept, or None when
    nothing had to be dropped.

    A root whose underlying has no spot is ranked around its median strike --
    a chain is listed roughly symmetric about the money, and a wrong centre
    still only drops the far tail."""
    options = sorted(set(s for syms in chains.values() for s in syms))
    everything = sorted(set(options) | set(underlyings))
    if fits(everything):
        return everything, None

    centre = {}
    for root, syms in chains.items():
        spot = spots.get(root_underlying.get(root))
        if not spot and syms:
            strikes = sorted(strike_of(s) for s in syms)
            spot = strikes[len(strikes) // 2]
        centre[root] = spot
    first = set(chains) if front is None else set(front)
    ranked = sorted(
        (False if root in first and (front_range is None or d <= front_range) else True, d, s)
        for root, syms in chains.items() if centre.get(root)
        for s in set(syms) for d in (abs(strike_of(s) / centre[root] - 1),))

    # Largest prefix of the nearest-first ranking that fits. Binary search,
    # asking the connector each time, so the answer is exact, not estimated.
    def prefix_fits(n):
        return fits(sorted({s for *_, s in ranked[:n]} | set(underlyings)))

    lo, hi = 0, len(ranked)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if prefix_fits(mid):
            lo = mid
        else:
            hi = mid - 1
    kept = sorted({s for *_, s in ranked[:lo]} | set(underlyings))
    return kept, (ranked[lo - 1][1] if lo else 0.0)


def split(options, underlyings, fits, streams, keep=None):
    """Share `options` over `streams` subscriptions, each carrying every
    underlying too (it keeps a stream of far contracts from going silent;
    the recorder uses the first stream's) and each passing fits(). A
    contract is on one only.

    keep: the lists from the last split. A contract stays on the stream it
    was on, so a chain refresh doesn't move contracts between streams
    (resubscribing one replays its last trade); new ones fill the earliest
    streams with room. When the kept places no longer fit, the list is
    split afresh.
    Returns [sorted option lists], `streams` long (some maybe empty), or
    None when they don't all fit."""
    want = set(options)
    under = sorted(set(underlyings))

    def fill(lists, rest):
        for lst in lists:
            if not rest:
                break
            # Largest prefix of `rest` this stream still takes.
            lo, hi = 0, len(rest)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if fits(sorted(set(lst) | set(rest[:mid]) | set(under))):
                    lo = mid
                else:
                    hi = mid - 1
            lst.extend(rest[:lo])
            rest = rest[lo:]
        return None if rest else [sorted(lst) for lst in lists]

    if keep:
        lists = [[s for s in old if s in want] for old in list(keep)[:streams]]
        lists += [[] for _ in range(streams - len(lists))]
        placed = {s for lst in lists for s in lst}
        if all(fits(sorted(set(lst) | set(under))) for lst in lists):
            got = fill(lists, sorted(want - placed))
            if got is not None:
                return got
    return fill([[] for _ in range(streams)], sorted(want))


def fits_streams(underlyings, fits, streams):
    """fits() for the whole list, over `streams` subscriptions: whether
    split() can place it. For fit()."""
    under = set(underlyings)
    if streams <= 1:
        return fits
    return lambda symbols: split([s for s in symbols if s not in under], under, fits, streams) is not None
