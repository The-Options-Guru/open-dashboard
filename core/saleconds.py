"""A stock print's sale conditions: what kind of trade it says it is.

The recorder keeps them raw (recorder/store.py stock_prints.cond). The feeds
spell the same US trade-reporting codes two ways:

  - tastytrade: four fixed positions, "@F  ", "@7 V", "@4 W", "@ T ", with
    "o" for an odd lot (the others use "I").
  - IBKR: the codes run together, "F", "7 V", "4 W", "UB", "F I".
  - Tradier: none.

Seen together on 2026-12-21 they agree print for print (SPY's 475,889-share
block at 11:24:35 is "@F  " from tastytrade and "F" from IBKR; IBKR's "B" is
tastytrade's "W": 1,195,900 NVDA as "UB" and "@ UW"). So a code is read by
the letter, wherever it sits.

The codes that matter here, and the kind each gives:

  package 7 (qualified contingent trade), V (contingent trade): one part of
          a deal done with a trade in something else, neither without the
          other, at the deal's price. The other part may be options (a delta
          hedge: SPY 86,000 at 10:08:07, 41c over the ask, with 2,000 Sep
          2027 780 calls in the same second), another stock (merger arb, a
          pair), an ETF against its basket, a future, a swap or a bond: the
          condition doesn't say which.
  avg     W, B (average price): a broker's fills over time, booked to the
          client at their average. Those fills printed on their own already.
  priced  4 (derivatively priced), P (prior reference price): priced off
          something else, a benchmark or an earlier time.
  late    Z (sold out of sequence), U (the same, extended hours): reported
          after the fact.
  auction O (opening print), Q (official open), 6 (closing print), M
          (official close): an auction's cross, one price for everyone, no
          side (NVDA's open 2026-12-21: 3,187,967 shares, "O X" / "@  Q").
          tastytrade's odd lot is a lower-case "o", not this.
  sweep   F (intermarket sweep): a real trade, now, that may print through
          the quote, because the sender cleared the better prices on every
          exchange at the same moment (a block printing under the bid).

The first four are not trades at that moment and price, so they get no side
and no footprint level whatever their distance from the quote. An auction's
cross is a real price with no side. A sweep is a trade now, so the distance
rules never make it a late report. Any other print (regular, odd lot,
extended hours, cash) is left to those rules.
"""

NOT_NOW = ("package", "avg", "priced", "late")

# Checked in this order: "UB" is an average-price booking reported late, and
# average price says more about its price than lateness does.
_KINDS = (("package", "7V"), ("avg", "WB"), ("priced", "4P"), ("late", "ZU"), ("auction", "OQ6M"),
          ("sweep", "F"))


def kind(cond: str | None) -> str | None:
    """package, avg, priced, late, auction or sweep; None for any other
    print, and when the feed sent no conditions."""
    if not cond:
        return None
    for name, letters in _KINDS:
        if any(c in cond for c in letters):
            return name
    return None
