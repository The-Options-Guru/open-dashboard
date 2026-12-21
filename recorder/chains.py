"""What the recorder asks of the connections besides the stream: each leg's
chain (what to subscribe to, and every contract's open interest), the
nearest and later listed expirations, whether the market trades today, and
spot quotes. Blocking calls; record.py runs them in a thread.

`chains` is any OptionChains connection and `quotes` any Quotes connection
(connectors/base.py), so nothing here knows the vendor."""

from datetime import datetime
from zoneinfo import ZoneInfo


def chain_options(chains, combo, expiration):
    """One combo's root on one expiration, as OptionChains.chain dicts sorted
    by OCC symbol, or [] if the date isn't listed. A connection that lists
    the contracts but won't price them (connectors/base.py QuotesRefused: an
    unfunded tastytrade account) still gives the list, which is all the
    recorder needs to subscribe; open interest then isn't snapshotted."""
    try:
        listed = chains.chain(combo.symbol, expiration)
    except Exception as e:  # noqa: BLE001 -- only QuotesRefused carries rows; anything else goes on up
        listed = getattr(e, "rows", None)
        if listed is None:
            raise
        _warn_unpriced(str(e))
    return sorted((o for o in listed if o["root"] == combo.root), key=lambda o: o["symbol"])


_warned = set()


def _warn_unpriced(message):
    """Say once per run why the chain came without prices."""
    if message not in _warned:
        _warned.add(message)
        try:   # record.py log()'s shape; never let logging stop the recording
            print(f"[{datetime.now(ZoneInfo('America/New_York')):%H:%M:%S} ET]",
                  f"{message}. Recording goes on without open interest.", flush=True)
        except (OSError, ValueError):
            pass


def all_chains(chains, legs):
    """{(root, expiration): [option dicts]} for every leg (a combo on one
    expiration). A leg with nothing listed maps to []."""
    return {(c.root, exp): chain_options(chains, c, exp) for c, exp in legs}


def next_listed(chains, combo, after, tries=3):
    """The first expiration after `after` on which `combo.root` lists
    contracts, as (expiration, [option dicts]), or (None, []).

    "1DTE" is the next *listed* expiration, not tomorrow: Friday's is Monday's.
    The expirations list is per underlying, not per root, so a date is
    confirmed by its chain; the chain is needed anyway, so that costs nothing
    on the usual first try."""
    for exp in sorted(d for d in chains.expirations(combo.symbol) if d > after)[:tries]:
        opts = chain_options(chains, combo, exp)
        if opts:
            return exp, opts
    return None, []


def to_nearest(chains, legs, options, day):
    """Legs with nothing listed on `day` moved to their combo's nearest listed
    expiration: a stock without daily expirations (AAPL lists Fridays, some
    Mondays and Wednesdays too) is recorded on its front one instead. Returns
    (legs, options, notes), notes being what to log. A combo with nothing
    listed at all, or whose lookup failed, keeps its empty leg: no options,
    but its underlying (a stock's own prints) is still recorded."""
    out_legs, out_options, notes = [], {}, []
    for c, exp in legs:
        opts = options.get((c.root, exp)) or []
        if not opts and exp == day:
            try:
                near, near_opts = next_listed(chains, c, day)
            except Exception as err:  # noqa: BLE001 -- the other combos record regardless
                notes.append(f"{c.root}: nothing listed for {day}, and its next expiration lookup failed ({err})")
                near = None
            else:
                if near:
                    notes.append(f"{c.root}: nothing listed for {day}; recording its nearest expiration, {near}")
                    exp, opts = near, near_opts
                else:
                    notes.append(f"{c.root}: no expiration listed after {day}; not recording its options")
        out_legs.append((c, exp))
        out_options[(c.root, exp)] = opts
    return out_legs, out_options, notes


def later_expirations(chains, combo, after):
    """Every expiration after `after` that `combo.root` lists, soonest first:
    the root's own list where the connection can tell roots apart (SPX's
    monthlies aren't SPXW's), else the underlying's."""
    if hasattr(chains, "root_expirations"):
        listed = chains.root_expirations(combo.symbol).get(combo.root) or []
    else:
        listed = chains.expirations(combo.symbol)
    return sorted(d for d in set(listed) if d > after)


def add_all(chains, legs, options, all_combos, day, missed=None):
    """"All expirations": each of `all_combos` also on every expiration after
    the one it records (after `day` for one not otherwise recorded). Appends
    to `legs` and `options`; returns notes to log. A later expiration whose
    chain fails is left out and said, so the front one records regardless,
    and appended to `missed` as (combo, expiration) for retry_missed."""
    recorded = {(c.symbol, c.root): exp for c, exp in legs}
    notes = []
    # A slow source (Connector.max_expirations: IBKR's 4) records that many
    # in all: its time & sales lines can't cover more, and reading every
    # chain first kept the recorder from starting (SPX's ~60, 2026-11-24).
    cap = getattr(chains, "max_expirations", None)
    for c in all_combos:
        after = recorded.get((c.symbol, c.root), day)
        try:
            later = later_expirations(chains, c, after)
        except Exception as err:  # noqa: BLE001 -- the front expiration records regardless
            notes.append(f"{c.root} expiration lookup failed ({err}); recording {after} only")
            continue
        if cap and len(later) > cap - 1:
            notes.append(f"{c.root}: all expirations is {cap} in all from this connection "
                         f"({len(later) - (cap - 1)} later ones left out)")
            later = later[:max(cap - 1, 0)]
        failed = []
        for exp in later:
            try:
                opts = chain_options(chains, c, exp)
            except Exception as err:  # noqa: BLE001 -- the others record regardless
                failed.append(f"{exp} ({err})")
                if missed is not None:
                    missed.append((c, exp))
                continue
            if opts:
                legs.append((c, exp))
                options[(c.root, exp)] = opts
        if failed:
            notes.append(f"{c.root}: couldn't fetch {len(failed)} later expirations: {'; '.join(failed[:3])}")
        if not later:
            notes.append(f"{c.root}: no expiration listed after {after}; recording {after} only")
    return notes


def retry_missed(chains, missed):
    """Another try at the later expirations add_all couldn't fetch (a vendor
    dropping one request among hundreds, 2026-10-27). Returns ([(combo,
    expiration, [option dicts])] for those that came, those still missing)."""
    got, still = [], []
    for c, exp in missed:
        try:
            opts = chain_options(chains, c, exp)
        except Exception:  # noqa: BLE001 -- tried again at the next refresh
            still.append((c, exp))
            continue
        if opts:
            got.append((c, exp, opts))
    return got, still


def trading_day(chains, day, probe="SPY"):
    """Whether the market trades on `day`, for a list where nothing expires
    that day (only stocks, on a Tuesday). SPY lists an expiration every
    trading day, so its list is the calendar."""
    return day in chains.expirations(probe)


def spot_quotes(quotes, symbols):
    """{symbol: last} for the underlyings, used to decide which far strikes to
    drop if the subscription is too big (subscription.py). Symbols without a
    usable last are left out rather than raising."""
    out = {}
    for s in sorted(symbols):
        last = quotes.quote(s).get("last")
        if last:
            out[s] = float(last)
    return out
