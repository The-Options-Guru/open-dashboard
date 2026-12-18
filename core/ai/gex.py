"""The GEX part: the strikes nearest spot, levels and totals from a snapshot."""


from datetime import datetime

from core.sessions import ET

from .common import Detail, STANDARD, _money, _num, _strike


def _as_et(as_of) -> str:
    """" That is 12:00 ET on 2030-01-18." for the snapshot's UTC stamp, so
    the model can set it against the time of the question; "" when it can't
    be read."""
    try:
        when = datetime.fromisoformat(str(as_of).replace("Z", "+00:00")).astimezone(ET)
    except ValueError:
        return ""
    return f" That is {when:%H:%M} ET on {when:%Y-%m-%d}."


def context_from_snapshot(snap: dict | None, symbol: str, root: str, expiration: str,
                          detail: Detail = STANDARD) -> str:
    """The GEX tab's stored snapshot for the selection, as text for the model.
    `snap` is core/snapshot.py's payload, or None when there isn't one yet."""
    if not snap:
        return "GEX: no snapshot for this selection yet (open the Exposure tab to make one)."
    spot = snap.get("spot")
    lines = [
        f"GEX (from the Exposure tab), snapshot as of {snap.get('asOf')} (UTC).{_as_et(snap.get('asOf'))}",
        f"Spot (from put-call parity): {_num(spot)}; quoted spot: {_num(snap.get('quoteSpot'))}.",
        f"Gamma flip: {_num(snap.get('gammaFlip'))}. Call wall: {_num(snap.get('callWall'))}. "
        f"Put wall: {_num(snap.get('putWall'))}.",
        f"Net GEX, all strikes: {_money(snap.get('totalGexComputed'))} "
        f"(gross {_money(snap.get('totalGexComputedAbs'))}). "
        f"Net GEX weighted by today's volume instead of open interest: "
        f"{_money(snap.get('totalGexVolume'))}.",
    ]
    ex = snap.get("exposures")
    if ex:
        # Snapshots stored before these were added have none.
        lines.append(
            "In dollars of the underlying's delta, all strikes: "
            f"net DEX {_money(ex['dex']['net'])} (calls {_money(ex['dex']['call'])}, "
            f"puts {_money(ex['dex']['put'])}; each option's own delta, puts negative); "
            f"net vanna {_money(ex['vanna']['net'])} per point of IV and "
            f"net charm {_money(ex['charm']['net'])} per day (both calls minus puts, as GEX).")
    moves = snap.get("moves") or {}
    said = [f"{label} {_num(m['ivMove'])} (spot ± that: {_num(m['spot'] - m['ivMove'])} to "
            f"{_num(m['spot'] + m['ivMove'])}; {m['expiration']}, ATM straddle {_num(m['straddle'])})"
            for label, m in (("daily", moves.get("daily")), ("weekly", moves.get("weekly")))
            if m and m.get("ivMove")]
    if said:
        # Snapshots stored before 0.8.80 have none.
        lines.append("Expected moves from ATM implied volatility: " + "; ".join(said) + ".")
    if expiration == "ALL":
        lines.append("Expirations combined: " + ", ".join(snap.get("expirationsIncluded") or []) + ".")
    strikes = snap.get("strikes") or []
    if detail.strikes is None and strikes:
        near = [r for r in sorted(strikes, key=lambda r: r["strike"])
                if r.get("callOi") or r.get("putOi") or r.get("callVolume") or r.get("putVolume")]
        left = len(strikes) - len(near)
        lines.append(f"All {len(near)} strikes with open interest or volume"
                     + (f" ({left} with neither left out)" if left else "")
                     + " (GEX in dollars per 1% move; positive net = calls dominate):")
    elif spot is not None and strikes:
        near = sorted(sorted(strikes, key=lambda r: abs(r["strike"] - spot))[:detail.strikes],
                      key=lambda r: r["strike"])
        lines.append(f"The {len(near)} strikes nearest spot (GEX in dollars per 1% move; "
                     "positive net = calls dominate):")
    else:
        near = []
    if near:
        # One labelled line per strike: a bare table of eight numbers gets its
        # columns mixed up (a model read volume as open interest).
        for r in near:
            lines.append(
                f"{_strike(r['strike'])}: "
                f"net GEX {_money(r.get('gexComputed'))} (calls {_money(r.get('callGexComputed'))}, "
                f"puts {_money(r.get('putGexComputed'))}); open interest calls {r.get('callOi', 0):,}, "
                f"puts {r.get('putOi', 0):,}; volume today calls {r.get('callVolume', 0):,}, "
                f"puts {r.get('putVolume', 0):,}"
                + (f"; net DEX {_money(r['dex'])}, vanna {_money(r['vanna'])}, charm {_money(r['charm'])}"
                   if "dex" in r else ""))
    return "\n".join(lines)
