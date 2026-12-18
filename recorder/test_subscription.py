"""subscription.fit(): trimming a subscription the stream can't carry, nearest
strikes kept. Pure, no token. How big a subscription may be is the
connector's to say (stream_fits); these tests use a stand-in with the same
two kinds of cap Tradier has, a symbol count and a message size.

    python -m unittest test_subscription     (from inside recorder/)
"""

import json
import unittest

from subscription import fit, fits_streams, split, strike_of

ROOTS = {"SPXW": "SPX", "SPY": "SPY"}
UNDER = frozenset(ROOTS.values())


def occ(root, strike, cp="C"):
    return f"{root}260930{cp}{int(strike * 1000):08d}"


def chain(root, strikes):
    return [occ(root, k, cp) for k in strikes for cp in "CP"]


# SPXW 5000..10000 by 5 around 7700; SPY 500..1000 by 1 around 770.
CHAINS = {"SPXW": chain("SPXW", range(5000, 10001, 5)), "SPY": chain("SPY", range(500, 1001))}
SPOTS = {"SPX": 7700.0, "SPY": 770.0}


def size(syms):
    return len(json.dumps({"symbols": syms}))


def caps(limit=10**9, max_symbols=10**9):
    """A stand-in for a connector's stream_fits."""
    return lambda syms: len(syms) <= max_symbols and size(syms) <= limit


class Fit(unittest.TestCase):
    def test_strike_of(self):
        self.assertEqual(strike_of("SPXW260930C06700000"), 6700.0)
        self.assertEqual(strike_of("SPY260930P00768500"), 768.5)

    def test_everything_when_it_fits(self):
        syms, cutoff = fit(CHAINS, SPOTS, ROOTS, UNDER, caps())
        self.assertIsNone(cutoff)
        self.assertEqual(syms, sorted(set(CHAINS["SPXW"] + CHAINS["SPY"]) | UNDER))

    def test_trimmed_list_fits_and_is_maximal(self):
        limit = 30_000
        self.assertGreater(size(sorted(set(CHAINS["SPXW"] + CHAINS["SPY"]) | UNDER)), limit)
        syms, cutoff = fit(CHAINS, SPOTS, ROOTS, UNDER, caps(limit=limit))
        self.assertLessEqual(size(syms), limit)
        # Nearly full: one more symbol (~23 chars) would have tipped it over.
        self.assertGreater(size(syms), limit - 50)
        self.assertIsNotNone(cutoff)

    def test_underlyings_always_kept(self):
        syms, _ = fit(CHAINS, SPOTS, ROOTS, UNDER, caps(limit=2_000))
        self.assertTrue(UNDER <= set(syms))

    def test_keeps_nearest_by_relative_distance(self):
        syms, cutoff = fit(CHAINS, SPOTS, ROOTS, UNDER, caps(limit=30_000))
        kept = [s for s in syms if s not in UNDER]
        dist = {s: abs(strike_of(s) / SPOTS[ROOTS[s[:4] if s.startswith("SPXW") else "SPY"]] - 1) for s in kept}
        self.assertLessEqual(max(dist.values()), cutoff + 1e-12)
        # Everything strictly inside the cutoff is kept, on both roots -- which
        # a ranking by absolute points instead of relative distance would fail
        # for SPY (strikes 10x closer together in points).
        for root in ROOTS:
            inside = [s for s in CHAINS[root]
                      if abs(strike_of(s) / SPOTS[ROOTS[root]] - 1) < cutoff - 1e-9]
            self.assertTrue(inside)
            self.assertTrue(set(inside) <= set(syms), root)
        self.assertIn(occ("SPXW", 7700), syms)
        self.assertIn(occ("SPY", 770, "P"), syms)
        self.assertNotIn(occ("SPXW", 5000), syms)

    def test_symbol_count_cap(self):
        # Well under the size limit, so only the count can bind.
        syms, cutoff = fit(CHAINS, SPOTS, ROOTS, UNDER, caps(max_symbols=500))
        self.assertEqual(len(syms), 500)
        self.assertTrue(UNDER <= set(syms))
        self.assertIsNotNone(cutoff)
        self.assertIn(occ("SPXW", 7700), syms)

    def test_missing_spot_centres_on_median_strike(self):
        # No SPY spot: its chain (500..1000) centres on 750, so 750 is kept
        # and the far wing isn't.
        syms, _ = fit(CHAINS, {"SPX": 7700.0}, ROOTS, UNDER, caps(limit=30_000))
        self.assertIn(occ("SPY", 750), syms)
        self.assertNotIn(occ("SPY", 1000), syms)

    def test_front_expirations_are_kept_whole_before_later_ones(self):
        # "All expirations": SPXW's front chain (7600..7800, 82 symbols) and a
        # later one listing the same strikes, under a cap of 120. Ranked
        # alike, both would be cut to the money; the front one is kept whole
        # and the later one gets the 36 places left, nearest the money.
        front, later = ("SPXW", "2026-09-30"), ("SPXW", "2026-10-30")
        strikes = range(7600, 7801, 5)
        legs = {front: chain("SPXW", strikes),
                later: [s.replace("260930", "261030") for s in chain("SPXW", strikes)]}
        roots = {front: "SPX", later: "SPX"}
        syms, cutoff = fit(legs, SPOTS, roots, {"SPX"}, caps(max_symbols=120), front={front})
        self.assertEqual(len(syms), 120)
        self.assertLessEqual(set(legs[front]), set(syms))
        kept_later = [s for s in syms if "261030" in s]
        self.assertEqual(len(kept_later), 120 - 82 - 1)
        self.assertIn(occ("SPXW", 7700).replace("260930", "261030"), kept_later)
        self.assertNotIn(occ("SPXW", 7600).replace("260930", "261030"), kept_later)
        # Without a front, every leg is cut alike, front included.
        syms, _ = fit(legs, SPOTS, roots, {"SPX"}, caps(max_symbols=120))
        self.assertFalse(set(legs[front]) <= set(syms))

    def test_a_front_too_big_alone_is_trimmed_and_nothing_later_kept(self):
        front, later = ("SPXW", "2026-09-30"), ("SPXW", "2026-10-30")
        legs = {front: chain("SPXW", range(7600, 7801, 5)),
                later: [s.replace("260930", "261030") for s in chain("SPXW", range(7600, 7801, 5))]}
        syms, _ = fit(legs, SPOTS, {front: "SPX", later: "SPX"}, {"SPX"}, caps(max_symbols=41), front={front})
        self.assertFalse(any("261030" in s for s in syms))
        self.assertIn(occ("SPXW", 7700), syms)


    def test_front_kept_within_five_percent_when_over_the_cap(self):
        """Over the cap, a front expiration's far wings (beyond 5% of spot)
        give way to later expirations near the money."""
        front, later = ("SPXW", "2026-09-30"), ("SPXW", "2026-10-30")
        legs = {front: chain("SPXW", range(5000, 10001, 50)),
                later: [s.replace("260930", "261030") for s in chain("SPXW", range(6000, 9001, 5))]}
        roots = {front: "SPX", later: "SPX"}
        syms, _ = fit(legs, SPOTS, roots, {"SPX"}, caps(max_symbols=150), front={front})
        kept_front = [s for s in syms if "260930" in s]
        self.assertTrue(all(abs(strike_of(s) / 7700 - 1) <= 0.05 for s in kept_front))
        self.assertEqual(len(kept_front), len([s for s in legs[front] if abs(strike_of(s) / 7700 - 1) <= 0.05]))
        self.assertEqual(len(syms), 150)   # the rest went to the later one
        # With front_range=None the front is kept whole first, as before.
        syms, _ = fit(legs, SPOTS, roots, {"SPX"}, caps(max_symbols=250), front={front}, front_range=None)
        self.assertLessEqual(set(legs[front]), set(syms))



class Split(unittest.TestCase):
    """split(): one list shared over several streams, each with the
    underlyings, each contract on exactly one."""
    OPTS = chain("SPXW", range(7600, 7800, 5))     # 80 contracts

    def check(self, lists, opts, cap):
        flat = [s for lst in lists for s in lst]
        self.assertEqual(sorted(flat), sorted(opts))           # every one placed...
        self.assertEqual(len(flat), len(set(flat)))            # ...once
        self.assertTrue(all(len(lst) + len(UNDER) <= cap for lst in lists))

    def test_shares_over_the_streams(self):
        lists = split(self.OPTS, UNDER, caps(max_symbols=32), 3)
        self.assertEqual([len(x) for x in lists], [30, 30, 20])
        self.check(lists, self.OPTS, 32)

    def test_too_many_for_the_streams(self):
        self.assertIsNone(split(self.OPTS, UNDER, caps(max_symbols=32), 2))
        # fit() over the streams trims to what they carry together: 2 x 30.
        syms, _ = fit({"SPXW": self.OPTS}, SPOTS, ROOTS, UNDER,
                      fits_streams(UNDER, caps(max_symbols=32), 2))
        self.assertEqual(len(set(syms) - UNDER), 60)

    def test_a_contract_stays_on_its_stream(self):
        """A refresh that adds strikes leaves the others where they were;
        the new ones go where there is room."""
        first = split(self.OPTS[:50], UNDER, caps(max_symbols=32), 3)
        grown = self.OPTS[:50] + self.OPTS[60:70]
        again = split(grown, UNDER, caps(max_symbols=32), 3, keep=first)
        for old, new in zip(first, again):
            self.assertLessEqual(set(old), set(new))
        self.check(again, grown, 32)
        # Dropped ones leave; the rest don't move.
        fewer = split(self.OPTS[10:50], UNDER, caps(max_symbols=32), 3, keep=first)
        for old, new in zip(first, fewer):
            self.assertEqual(set(new), set(old) & set(self.OPTS[10:50]))

    def test_kept_places_that_no_longer_fit_are_split_afresh(self):
        first = split(self.OPTS, UNDER, caps(max_symbols=32), 3)
        lists = split(self.OPTS, UNDER, caps(max_symbols=27), 4, keep=first)
        self.check(lists, self.OPTS, 27)

    def test_the_size_cap_too(self):
        lists = split(self.OPTS, UNDER, caps(limit=size(self.OPTS[:20] + sorted(UNDER))), 5)
        self.assertIsNotNone(lists)
        self.assertEqual(sorted(s for lst in lists for s in lst), sorted(self.OPTS))


if __name__ == "__main__":
    unittest.main()
