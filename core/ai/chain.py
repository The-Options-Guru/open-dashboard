"""The chain part: the contracts nearest spot with their quotes and Greeks."""


from .common import Detail, STANDARD, _count, _num, _strike


def context_from_chain(contracts: list[dict] | None, root: str, expiration: str,
                       spot: float | None, computed: dict | None = None,
                       detail: Detail = STANDARD) -> str:
    """The option chain for the selection (OptionChains.chain), as the Chain
    tab shows it: the strikes nearest spot. None means it couldn't be fetched.
    `computed`: IVs solved from the mid where the vendor sends none,
    {(strike, right): iv} (core.gex.computed_ivs), as the Chain tab shows."""
    computed = computed or {}
    if expiration == "ALL":
        return "Option chain: one expiration at a time; pick one to include it."
    if contracts is None:
        return "Option chain: the data provider didn't answer just now."
    rows: dict[float, dict] = {}
    for c in contracts:
        if c["root"] == root:
            rows.setdefault(c["strike"], {})[c["right"]] = c
    if not rows:
        return f"Option chain: nothing listed for {root} on {expiration}."
    centre = spot if spot is not None else sorted(rows)[len(rows) // 2]
    if detail.strikes is None:
        near = [k for k in sorted(rows) if any(c.get("open_interest") or c.get("volume")
                                               for c in rows[k].values())]
        left = len(rows) - len(near)
        which = (f"all {len(near)} strikes with open interest or volume"
                 + (f" ({left} with neither left out)" if left else "")
                 + (f", spot {_num(spot)}" if spot is not None else ""))
    else:
        near = sorted(sorted(rows, key=lambda k: abs(k - centre))[:detail.strikes])
        which = (f"the {len(near)} strikes nearest "
                 f"{'spot' if spot is not None else 'the middle strike'} ({_num(centre)})")

    def side(c):
        if c is None:
            return "not listed"
        iv = c.get("vendor_iv")
        if iv is None:
            iv = computed.get((c["strike"], c["right"]))
        return (f"bid {_num(c['bid'])}, ask {_num(c['ask'])}, last {_num(c['last'])}, "
                f"volume {_count(c['volume'] or 0)}, open interest {_count(c['open_interest'] or 0)}, "
                f"IV {'n/a' if iv is None else f'{iv * 100:.1f}%'}")

    lines = [f"Option chain (from the Chain tab), {which}; "
             + ("IV is the data provider's own figure, or solved from the bid/ask mid "
                "where it sends none:" if computed else "IV is the data provider's own figure:")]
    for k in near:
        lines.append(f"{_strike(k)}: call {side(rows[k].get('call'))} | put {side(rows[k].get('put'))}")
    return "\n".join(lines)
