"""The GEX math (core/blackscholes.py, gex.py, levels.py, snapshot.py) and the
session clock (core/sessions.py), on made-up chains priced by the model itself,
so every expected number can be worked out by hand.

    python -m unittest discover -s tests -t .
"""

import math
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from core import snapshot
from connectors.base import Quotes
from core.blackscholes import (bs_charm, bs_delta, bs_gamma, bs_price, bs_vanna, implied_volatility,
                               norm_cdf)
from core.gex import (ET, SECONDS_PER_YEAR, compute_gex, estimate_effective_spot,
                      merge_across_expirations, mid_price, years_to_expiry)
from core.levels import find_gamma_flip, find_walls, find_zero_gamma, gamma_legs, net_gex_at
from core.moves import atm_terms, expected_moves, next_weekly_expiration, weekly_expiration
from core.sessions import in_extended_session, in_overnight, is_market_hours, session_date_of
from core.snapshot import RefreshError, build_snapshot

R = 0.05
EXP = "2030-01-18"
NOW = datetime(2030, 1, 18, 12, 0, tzinfo=ET)  # 0DTE, four hours to the close
T = 4 * 3600 / SECONDS_PER_YEAR


def contract(strike, right, sigma=0.2, spot=100.0, oi=100, volume=0, root="XYZW",
             t=T, spread=0.0, **extra):
    """A contract whose mid is exactly the model price at `sigma`."""
    price = bs_price(spot, strike, t, R, sigma, right)
    c = {"symbol": f"{root}{right[0].upper()}{strike}", "root": root, "expiration": EXP,
         "strike": strike, "right": right, "bid": price - spread, "ask": price + spread,
         "last": None, "volume": volume, "open_interest": oi,
         "vendor_gamma": None, "vendor_iv": None}
    c.update(extra)
    return c


def row(strike, gex=0.0, call=0.0, put=0.0):
    return {"strike": strike, "gexComputed": gex, "callGexComputed": call, "putGexComputed": put}


class BlackScholes(unittest.TestCase):
    def test_textbook_prices(self):
        # Hull's standard example: S=K=100, T=1, r=5%, vol 20%.
        self.assertAlmostEqual(bs_price(100, 100, 1, R, 0.2, "call"), 10.4506, places=4)
        self.assertAlmostEqual(bs_price(100, 100, 1, R, 0.2, "put"), 5.5735, places=4)

    def test_put_call_parity(self):
        for k in (80, 100, 125):
            c = bs_price(100, k, 0.5, R, 0.3, "call")
            p = bs_price(100, k, 0.5, R, 0.3, "put")
            self.assertAlmostEqual(c - p, 100 - k * math.exp(-R * 0.5), places=10)

    def test_gamma_is_the_second_derivative(self):
        h = 0.01
        for s in (90, 100, 112):
            fd = (bs_price(s + h, 100, 0.25, R, 0.25, "call") - 2 * bs_price(s, 100, 0.25, R, 0.25, "call")
                  + bs_price(s - h, 100, 0.25, R, 0.25, "call")) / (h * h)
            self.assertAlmostEqual(bs_gamma(s, 100, 0.25, R, 0.25), fd, places=5)

    def test_expired_or_zero_vol_is_intrinsic_with_no_gamma(self):
        self.assertEqual(bs_price(105, 100, 0, R, 0.2, "call"), 5)
        self.assertEqual(bs_price(105, 100, 0.1, R, 0, "put"), 0)
        self.assertEqual(bs_gamma(100, 100, 0, R, 0.2), 0)

    def test_implied_vol_round_trips(self):
        for right in ("call", "put"):
            for k in (95, 100, 104):
                for sigma in (0.08, 0.2, 0.9):
                    price = bs_price(100, k, T, R, sigma, right)
                    if price < max(k - 100, 0):
                        # A deep in-the-money European put can be worth less than
                        # intrinsic; the solver leaves those unpriced on purpose.
                        continue
                    iv = implied_volatility(price, 100, k, T, R, right)
                    self.assertAlmostEqual(bs_price(100, k, T, R, iv, right), price, places=4)

    def test_delta_vanna_and_charm_are_the_derivatives(self):
        s, k, t, sig, h = 100.0, 104.0, 30 / 365, 0.25, 1e-4
        for right in ("call", "put"):
            fd = (bs_price(s + h, k, t, R, sig, right) - bs_price(s - h, k, t, R, sig, right)) / (2 * h)
            self.assertAlmostEqual(bs_delta(s, k, t, R, sig, right), fd, places=6)
            fd = (bs_delta(s, k, t, R, sig + h, right) - bs_delta(s, k, t, R, sig - h, right)) / (2 * h)
            self.assertAlmostEqual(bs_vanna(s, k, t, R, sig), fd, places=5)
            # Charm: delta's change as the time left shrinks.
            fd = (bs_delta(s, k, t - h, R, sig, right) - bs_delta(s, k, t + h, R, sig, right)) / (2 * h)
            self.assertAlmostEqual(bs_charm(s, k, t, R, sig), fd, places=4)
        self.assertEqual(bs_delta(s, k, 0, R, sig, "call"), 0.0)

    def test_unexplainable_quotes_have_no_vol(self):
        self.assertIsNone(implied_volatility(4.0, 105, 100, T, R, "call"))   # below intrinsic
        self.assertIsNone(implied_volatility(99.0, 100, 100, T, R, "call"))  # above max vol
        self.assertIsNone(implied_volatility(1.0, 100, 100, 0, R, "call"))   # expired
        # At or below the min-vol price is the floor, not a failure.
        self.assertEqual(implied_volatility(0.0, 100, 120, T, R, "call"), 0.001)


class ContractGreeks(unittest.TestCase):
    """core.gex.contract_greeks against the price itself, nudged: delta and
    gamma by the underlying, theta by a slice of a day, vega by the IV, for
    a stock's options and a future's (Black-76)."""

    def test_each_greek_is_the_price_moving(self):
        from core.gex import contract_greeks
        f, k, t, r, iv = 100.0, 104.0, 30 / 365, 0.05, 0.22
        for futures in (False, True):
            for right in ("call", "put"):
                def price(fwd=f, tt=t, sigma=iv):
                    s = fwd * math.exp(-r * tt) if futures else fwd
                    return bs_price(s, k, tt, r, sigma, right)
                g = contract_greeks(f, k, t, r, iv, right, futures)
                h, day = 1e-3, 1 / 365
                with self.subTest(futures=futures, right=right):
                    self.assertAlmostEqual(g["delta"], (price(f + h) - price(f - h)) / (2 * h), places=6)
                    self.assertAlmostEqual(g["gamma"], (price(f + h) - 2 * price() + price(f - h)) / h / h, places=4)
                    self.assertAlmostEqual(g["theta"], (price(tt=t - day / 100) - price()) * 100, places=4)
                    self.assertAlmostEqual(g["vega"], (price(sigma=iv + 1e-4) - price(sigma=iv - 1e-4)) / 2e-4 / 100,
                                           places=6)

    def test_nothing_without_an_iv_or_after_expiry(self):
        from core.gex import contract_greeks
        none = {"delta": None, "gamma": None, "theta": None, "vega": None}
        self.assertEqual(contract_greeks(100.0, 100.0, 0.1, 0.05, None, "call"), none)
        self.assertEqual(contract_greeks(100.0, 100.0, 0.0, 0.05, 0.2, "put"), none)


class Clock(unittest.TestCase):
    def test_years_to_expiry_counts_hours_to_the_close(self):
        self.assertAlmostEqual(years_to_expiry(EXP, NOW), T, places=15)
        self.assertEqual(years_to_expiry(EXP, NOW.replace(hour=16, minute=1)), 0.0)
        self.assertEqual(years_to_expiry("2030-01-17", NOW), 0.0)

    def test_years_to_expiry_across_a_clock_change(self):
        # 2030-03-10 is the spring-forward Sunday: Friday noon to Monday 4pm is 75 real hours.
        friday = datetime(2030, 3, 8, 12, 0, tzinfo=ET)
        self.assertAlmostEqual(years_to_expiry("2030-03-11", friday) * SECONDS_PER_YEAR, 75 * 3600)

    def test_session_date_rolls_at_the_open(self):
        self.assertEqual(session_date_of(datetime(2030, 1, 15, 9, 29, tzinfo=ET)), "2030-01-14")
        self.assertEqual(session_date_of(datetime(2030, 1, 15, 9, 30, tzinfo=ET)), "2030-01-15")
        # Sunday evening stays Sunday; it doesn't fold into Friday.
        self.assertEqual(session_date_of(datetime(2030, 1, 13, 20, 0, tzinfo=ET)), "2030-01-13")
        # A UTC time is read in Eastern.
        utc = datetime(2030, 1, 15, 14, 0, tzinfo=timezone.utc)  # 09:00 ET
        self.assertEqual(session_date_of(utc), "2030-01-14")

    def test_market_hours(self):
        tue = datetime(2030, 1, 15, tzinfo=ET)
        # Around the clock on a weekday: stocks trade overnight now.
        for hh, mm in ((0, 0), (9, 29), (9, 30), (16, 1), (23, 59)):
            self.assertTrue(is_market_hours(tue.replace(hour=hh, minute=mm)), (hh, mm))
        self.assertFalse(is_market_hours(datetime(2030, 1, 19, 12, tzinfo=ET)))  # Saturday


class Spot(unittest.TestCase):
    def test_mid_price(self):
        self.assertEqual(mid_price(1.0, 1.2, 9.0), 1.1)
        self.assertEqual(mid_price(1.2, 1.0, 0.9), 0.9)  # crossed: fall back to last
        self.assertEqual(mid_price(0, 1.0, 0.7), 0.7)    # no bid
        self.assertIsNone(mid_price(None, None, None))
        self.assertIsNone(mid_price(0, 0, 0))

    def test_parity_reads_the_spot_the_chain_trades_off(self):
        # The quote is stale at 100; the options are priced off 101.
        chain = [contract(k, r, spot=101.0) for k in (98, 100, 102, 104) for r in ("call", "put")]
        # F = K + C - P = S + K(1 - e^-rT), a hair above spot on 0DTE.
        self.assertAlmostEqual(estimate_effective_spot(chain, 100.0), 101.0, delta=0.005)

    def test_parity_ignores_strikes_far_off_the_quote(self):
        chain = [contract(k, r, spot=101.0) for k in (98, 100, 102) for r in ("call", "put")]
        # Four stale pairs whose parity says ~210 or more: too many for the median alone.
        for k in (150, 160, 170, 180):
            chain += [contract(k, "call", spot=101.0, bid=60.0, ask=60.0),
                      contract(k, "put", spot=101.0, bid=0.0, ask=0.0, last=0.01)]
        self.assertAlmostEqual(estimate_effective_spot(chain, 100.0), 101.0, delta=0.005)

    def test_no_pairs_falls_back_to_the_quote(self):
        self.assertEqual(estimate_effective_spot([contract(100, "call")], 99.5), 99.5)
        self.assertEqual(estimate_effective_spot([], 99.5), 99.5)


class Gex(unittest.TestCase):
    def test_dex_vanna_and_charm_signs_and_scaling(self):
        t = years_to_expiry("2030-01-25", NOW)
        rows = compute_gex([contract(100, "call", oi=10, t=t), contract(100, "put", oi=30, t=t)],
                           100.0, "2030-01-25", R, NOW)
        (r,) = rows
        self.assertGreater(r["callDex"], 0)
        self.assertLess(r["putDex"], 0)
        self.assertAlmostEqual(r["callDex"], r["callDelta"] * 10 * 100 * 100.0)
        self.assertAlmostEqual(r["dex"], r["callDex"] + r["putDex"])          # each its own sign
        self.assertAlmostEqual(r["dexAbs"], r["callDex"] - r["putDex"])
        sigma = r["callIvComputed"]
        self.assertAlmostEqual(r["callVanna"], bs_vanna(100.0, 100, t, R, sigma) * 0.01 * 10 * 100 * 100.0)
        self.assertAlmostEqual(r["callCharm"], bs_charm(100.0, 100, t, R, sigma) / 365 * 10 * 100 * 100.0)
        for x in ("vanna", "charm"):                                          # signed like GEX
            c, p = r["call" + x.capitalize()], r["put" + x.capitalize()]
            self.assertAlmostEqual(r[x], c - p)
            self.assertAlmostEqual(r[x + "Abs"], abs(c) + abs(p))

    def test_volume_weighted_exposures_use_the_same_greeks(self):
        t = years_to_expiry("2030-01-25", NOW)
        (r,) = compute_gex([contract(100, "call", oi=10, volume=40, t=t), contract(100, "put", oi=0, volume=5, t=t)],
                           100.0, "2030-01-25", R, NOW)
        for x in ("Dex", "Vanna", "Charm"):
            self.assertAlmostEqual(r[f"call{x}Volume"], r[f"call{x}"] * 4)
            self.assertEqual(r[f"put{x}"], 0.0)          # traded today, nothing held yet
        sigma = r["putIvComputed"]
        self.assertAlmostEqual(r["putDexVolume"], r["putDelta"] * 5 * 100 * 100.0)
        self.assertAlmostEqual(r["putVannaVolume"], bs_vanna(100.0, 100, t, R, sigma) * 0.01 * 5 * 100 * 100.0)
        self.assertAlmostEqual(r["putCharmVolume"], bs_charm(100.0, 100, t, R, sigma) / 365 * 5 * 100 * 100.0)

    def test_unpriced_contracts_add_no_exposure(self):
        (r,) = compute_gex([contract(100, "call", oi=10, bid=None, ask=None)], 100.0, EXP, R, NOW)
        self.assertEqual((r["dex"], r["vanna"], r["charm"], r["callDelta"]), (0.0, 0.0, 0.0, None))

    def test_sign_and_dollar_scaling(self):
        rows = compute_gex([contract(100, "call", oi=10), contract(100, "put", oi=30)],
                           100.0, EXP, R, NOW)
        (r,) = rows
        gamma = bs_gamma(100, 100, T, R, 0.2)
        dollar = 100 * 100 * 100 * 0.01  # 100 shares x spot^2 x 1%
        self.assertAlmostEqual(r["callIvComputed"], 0.2, places=4)
        self.assertAlmostEqual(r["callGexComputed"], gamma * 10 * dollar, delta=gamma * 10 * dollar * 1e-3)
        self.assertAlmostEqual(r["putGexComputed"], gamma * 30 * dollar, delta=gamma * 30 * dollar * 1e-3)
        self.assertAlmostEqual(r["gexComputed"], r["callGexComputed"] - r["putGexComputed"])
        self.assertAlmostEqual(r["gexComputedAbs"], r["callGexComputed"] + r["putGexComputed"])
        self.assertLess(r["gexComputed"], 0)  # more put OI: dealers short gamma here

    def test_rows_ascend_and_both_sides_share_a_row(self):
        rows = compute_gex([contract(k, r) for k in (105, 95, 100) for r in ("put", "call")],
                           100.0, EXP, R, NOW)
        self.assertEqual([r["strike"] for r in rows], [95, 100, 105])

    def test_untouched_contracts_are_not_solved(self):
        (r,) = compute_gex([contract(100, "call", oi=0, volume=0)], 100.0, EXP, R, NOW)
        self.assertIsNone(r["callIvComputed"])
        self.assertEqual(r["gexComputed"], 0.0)

    def test_traded_today_with_no_open_interest_counts_as_flow_only(self):
        (r,) = compute_gex([contract(100, "call", oi=0, volume=50)], 100.0, EXP, R, NOW)
        self.assertIsNotNone(r["callGammaComputed"])
        self.assertEqual(r["callGexComputed"], 0.0)
        self.assertAlmostEqual(r["callGexVolume"], r["callGammaComputed"] * 50 * 10000)

    def test_unpriceable_and_expired_contribute_nothing(self):
        below = contract(90, "call", oi=500)
        below["bid"] = below["ask"] = 1.0  # under the 10 of intrinsic
        (r,) = compute_gex([below], 100.0, EXP, R, NOW)
        self.assertIsNone(r["callIvComputed"])
        self.assertEqual(r["gexComputed"], 0.0)
        (r,) = compute_gex([contract(100, "call")], 100.0, EXP, R, NOW + timedelta(hours=5))
        self.assertEqual((r["callOi"], r["gexComputed"]), (100, 0.0))

    def test_vendor_gex_needs_both_sides(self):
        rows = compute_gex([contract(100, "call", vendor_gamma=0.05), contract(100, "put"),
                            contract(105, "call", vendor_gamma=0.04, oi=10),
                            contract(105, "put", vendor_gamma=0.01, oi=20)],
                           100.0, EXP, R, NOW)
        self.assertIsNone(rows[0]["gexVendor"])
        self.assertAlmostEqual(rows[1]["gexVendor"], (0.04 * 10 - 0.01 * 20) * 10000)
        self.assertAlmostEqual(rows[1]["gexVendorAbs"], (0.04 * 10 + 0.01 * 20) * 10000)

    def test_merge_adds_dollars_and_drops_per_contract_greeks(self):
        a = compute_gex([contract(100, "call", oi=10), contract(105, "put", oi=5)], 100.0, EXP, R, NOW)
        b = compute_gex([contract(100, "call", oi=7, volume=3)], 100.0, EXP, R, NOW)
        merged = merge_across_expirations([a, b])
        self.assertEqual([m["strike"] for m in merged], [100, 105])
        self.assertEqual((merged[0]["callOi"], merged[0]["callVolume"]), (17, 3))
        self.assertAlmostEqual(merged[0]["gexComputed"], a[0]["gexComputed"] + b[0]["gexComputed"])
        self.assertIsNone(merged[0]["callGammaComputed"])
        self.assertIsNone(merged[0]["gexVendor"])


class Levels(unittest.TestCase):
    def test_flip_is_interpolated_between_strikes(self):
        rows = [row(95, -300), row(100, -100), row(105, 300), row(110, 400)]
        # -100 at 100 and +300 at 105: zero a quarter of the way across.
        self.assertEqual(find_gamma_flip(rows, 101), 101.25)

    def test_flip_nearest_spot_wins(self):
        rows = [row(90, 5), row(95, -5), row(100, -5), row(105, 5)]
        self.assertEqual(find_gamma_flip(rows, 104), 102.5)
        self.assertEqual(find_gamma_flip(rows, 91), 92.5)

    def test_no_crossing_no_flip(self):
        self.assertIsNone(find_gamma_flip([row(95, -1), row(100, -2)], 100))
        self.assertIsNone(find_gamma_flip([row(100, 1)], 100))
        self.assertIsNone(find_gamma_flip([], 100))


class ZeroGamma(unittest.TestCase):
    """The gamma profile: total net GEX repriced at other underlying prices."""

    T_WEEK = 7 / 365

    def legs(self, contracts, spot=100.0, t=None, futures=False, multiplier=100.0):
        t = self.T_WEEK if t is None else t
        now = datetime(2030, 1, 18, 16, 0, tzinfo=ET) - timedelta(seconds=t * SECONDS_PER_YEAR)
        rows = compute_gex(contracts, spot, EXP, R, now, multiplier, futures)
        return rows, gamma_legs([(rows, spot, t)], spot, R, futures)

    def test_net_gex_at_spot_is_the_rows_total(self):
        chain = [contract(k, right, spot=100, t=self.T_WEEK, oi=50 + k)
                 for k in range(90, 111, 5) for right in ("call", "put")]
        rows, legs = self.legs(chain)
        self.assertAlmostEqual(net_gex_at(legs, 100.0, 100.0), sum(r["gexComputed"] for r in rows),
                               delta=1e-6 * sum(r["gexComputedAbs"] for r in rows))

    def test_futures_net_gex_at_spot_is_the_rows_total(self):
        # Options on a future: Black-76, priced off F e^(-rT).
        f, t = 6000.0, 30 / 365
        model = f * math.exp(-R * t)
        chain = [contract(k, right, spot=model, t=t, oi=10) for k in (5800, 6000, 6200)
                 for right in ("call", "put")]
        rows, legs = self.legs(chain, spot=f, t=t, futures=True, multiplier=50.0)
        self.assertAlmostEqual(net_gex_at(legs, f, 50.0), sum(r["gexComputed"] for r in rows),
                               delta=1e-6 * sum(r["gexComputedAbs"] for r in rows))

    def test_crosses_between_put_heavy_below_and_call_heavy_above(self):
        chain = [contract(95, "put", t=self.T_WEEK, oi=1000), contract(95, "call", t=self.T_WEEK, oi=0),
                 contract(105, "call", t=self.T_WEEK, oi=1000), contract(105, "put", t=self.T_WEEK, oi=0)]
        _, legs = self.legs(chain)
        z = find_zero_gamma(legs, 100.0, 100.0)
        # Equal OI, equal vol, symmetric strikes: the balance sits at the middle
        # (a touch under it: gamma at a fixed distance is larger at lower prices).
        self.assertAlmostEqual(z, 100.0, delta=0.5)
        self.assertLess(net_gex_at(legs, z - 1, 100.0), 0)
        self.assertGreater(net_gex_at(legs, z + 1, 100.0), 0)
        self.assertAlmostEqual(net_gex_at(legs, z, 100.0) / net_gex_at(legs, z + 1, 100.0), 0, places=4)

    def test_whole_chain_not_one_strike(self):
        # A small put strike just under spot makes the per-strike flip land
        # there, between 99 and 100; the whole chain only turns negative lower,
        # where the big 95 puts outweigh the calls.
        chain = [contract(95, "put", t=self.T_WEEK, oi=5000), contract(99, "put", t=self.T_WEEK, oi=300),
                 contract(100, "call", t=self.T_WEEK, oi=2000), contract(101, "call", t=self.T_WEEK, oi=100),
                 contract(103, "call", t=self.T_WEEK, oi=2000)]
        rows, legs = self.legs(chain)
        flip, z = find_gamma_flip(rows, 100.0), find_zero_gamma(legs, 100.0, 100.0)
        self.assertGreater(flip, 99)
        self.assertGreater(net_gex_at(legs, 100.0, 100.0), 0)
        self.assertIsNotNone(z)
        self.assertLess(z, 99)

    def test_one_sign_everywhere_is_none(self):
        _, legs = self.legs([contract(k, "call", t=self.T_WEEK) for k in (95, 100, 105)])
        self.assertIsNone(find_zero_gamma(legs, 100.0, 100.0))
        self.assertIsNone(find_zero_gamma([], 100.0, 100.0))

    def test_no_iv_or_no_oi_is_left_out(self):
        rows = [{"strike": 100, "callIvComputed": None, "callOi": 50, "putIvComputed": 0.2, "putOi": 0}]
        self.assertEqual(gamma_legs([(rows, 100.0, self.T_WEEK)], 100.0, R), [])
        self.assertEqual(gamma_legs([(rows, 100.0, 0.0)], 100.0, R), [])

    def test_walls_stay_on_their_side_of_spot(self):
        # The biggest call and put gamma both sit at the money, below spot.
        rows = [row(95, put=50), row(100, call=900, put=900), row(105, call=200), row(110, call=300)]
        self.assertEqual(find_walls(rows, 100.5), (110, 100))
        self.assertEqual(find_walls(rows, 100), (100, 100))

    def test_no_gamma_no_walls(self):
        self.assertEqual(find_walls([row(100)], 100), (None, None))


class FakeVendor:
    """OptionChains and Quotes from made-up contracts: spot 101 in the chain,
    a stale 100 in the quote, an SPX-style monthly root mixed in."""

    def __init__(self, strikes=range(90, 112, 2), quote=None):
        self.quote_answer = quote if quote is not None else {"last": None, "close": 100.0, "prevclose": 99.0}
        self.chains = {}
        for exp, t, sigma in ((EXP, T, 0.2), ("2030-01-25", T + 7 / 365, 0.18)):
            self.chains[exp] = [contract(k, r, sigma=sigma, spot=101.0, t=t,
                                         oi=100 + (k - 100) * (8 if r == "call" else -8))
                                for k in strikes for r in ("call", "put")]
            self.chains[exp].append(contract(100, "call", root="XYZ", spot=101.0, t=t, oi=10**6))

    def quote(self, symbol):
        return self.quote_answer

    def expirations(self, symbol):
        return list(self.chains)

    def chain(self, symbol, expiration):
        return self.chains[expiration]


class Moves(unittest.TestCase):
    """The ATM straddle and IV, and the daily and weekly expected moves.
    EXP (2030-01-18) is a Friday; NOW is noon on it."""

    def chain(self, spot=100.0, sigma=0.2, strikes=(96, 98, 100, 102, 104)):
        return [contract(k, r, sigma=sigma, spot=spot) for k in strikes for r in ("call", "put")]

    def test_straddle_and_iv_at_the_money(self):
        chain = self.chain(spot=100.4)
        rows = compute_gex(chain, 100.4, EXP, R, NOW)
        m = atm_terms(EXP, chain, rows, 100.4, NOW)
        call, put = bs_price(100.4, 100, T, R, 0.2, "call"), bs_price(100.4, 100, T, R, 0.2, "put")
        self.assertEqual(m["strike"], 100)
        self.assertAlmostEqual(m["straddle"], call + put)
        self.assertAlmostEqual(m["iv"], 0.2, places=4)
        self.assertAlmostEqual(m["ivMove"], 100.4 * 0.2 * math.sqrt(T), places=3)

    def test_the_nearest_strike_needs_both_sides(self):
        chain = [c for c in self.chain() if not (c["strike"] == 100 and c["right"] == "put")]
        m = atm_terms(EXP, chain, compute_gex(chain, 100.0, EXP, R, NOW), 100.0, NOW)
        self.assertEqual(m["strike"], 98)

    def test_an_expired_or_unquoted_expiration_has_none(self):
        chain = self.chain()
        after = datetime(2030, 1, 18, 16, 30, tzinfo=ET)
        self.assertIsNone(atm_terms(EXP, chain, [], 100.0, after))
        unquoted = [dict(c, bid=None, ask=None) for c in chain]
        self.assertIsNone(atm_terms(EXP, unquoted, [], 100.0, NOW))

    def test_weekly_is_this_fridays(self):
        exps = ["2030-01-14", "2030-01-16", "2030-01-18", "2030-01-25"]
        wed = datetime(2030, 1, 16, 10, 0, tzinfo=ET)
        self.assertEqual(weekly_expiration(exps, wed), "2030-01-18")
        # Friday after the close its expiration isn't live: next Friday's.
        self.assertEqual(weekly_expiration(exps[3:], datetime(2030, 1, 18, 17, 0, tzinfo=ET)), "2030-01-25")
        # Saturday: next week's.
        self.assertEqual(weekly_expiration(exps[3:], datetime(2030, 1, 19, 10, 0, tzinfo=ET)), "2030-01-25")
        # A Friday holiday: that week's Thursday.
        self.assertEqual(weekly_expiration(["2030-01-16", "2030-01-17", "2030-01-25"], wed), "2030-01-17")
        self.assertIsNone(weekly_expiration(["2030-03-15"], wed))

    def test_expected_moves_pick_their_expirations(self):
        terms = {"2030-01-18": {"expiration": "2030-01-18"}, "2030-01-25": {"expiration": "2030-01-25"},
                 "2030-01-17": None}
        m = expected_moves(terms, "2030-01-25", NOW)
        self.assertEqual((m["atm"]["expiration"], m["daily"]["expiration"], m["weekly"]["expiration"]),
                         ("2030-01-25", "2030-01-18", "2030-01-18"))
        self.assertEqual(expected_moves(terms, None, NOW)["atm"]["expiration"], "2030-01-18")
        self.assertIsNone(expected_moves(terms, "2030-01-17", NOW)["atm"])
        self.assertEqual(m["nextWeekly"]["expiration"], "2030-01-25")
        self.assertEqual(expected_moves({}, None, NOW),
                         {"atm": None, "daily": None, "weekly": None, "nextWeekly": None})

    def test_next_weekly_is_the_week_aheads(self):
        exps = ["2030-01-16", "2030-01-18", "2030-01-21", "2030-01-25", "2030-02-01"]
        fri = datetime(2030, 1, 18, 15, 55, tzinfo=ET)
        self.assertEqual(next_weekly_expiration(exps, fri), "2030-01-25")
        # A Friday holiday the week after: its Thursday.
        self.assertEqual(next_weekly_expiration(["2030-01-18", "2030-01-24", "2030-02-01"], fri), "2030-01-24")
        # This week's on Thursday (a Friday holiday): next week's Friday.
        thu = datetime(2030, 1, 17, 15, 55, tzinfo=ET)
        self.assertEqual(next_weekly_expiration(["2030-01-17", "2030-01-25"], thu), "2030-01-25")
        self.assertIsNone(next_weekly_expiration(["2030-01-18"], fri))


class FuturesSessions(unittest.TestCase):
    """A future's session: 18:00 ET the evening before to 17:00 ET."""

    def at(self, day, hh, mm=0):
        return datetime(2026, 10, day, hh, mm, tzinfo=ET)   # Oct 2026: the 9th a Friday

    def test_session_date_rolls_at_six_pm(self):
        self.assertEqual(session_date_of(self.at(11, 20), futures=True), "2026-10-12")   # Sun evening
        self.assertEqual(session_date_of(self.at(12, 9), futures=True), "2026-10-12")
        self.assertEqual(session_date_of(self.at(12, 17, 59), futures=True), "2026-10-12")
        self.assertEqual(session_date_of(self.at(12, 18), futures=True), "2026-10-13")
        self.assertEqual(session_date_of(self.at(11, 20)), "2026-10-11")   # stocks: unchanged

    def test_hours(self):
        open_ = {(11, 18): True, (11, 17): False, (12, 3): True, (12, 17): False,
                 (12, 18): True, (9, 16): True, (9, 17): False, (10, 12): False}
        for (day, hh), want in open_.items():
            self.assertEqual(is_market_hours(self.at(day, hh, 30 if hh == 17 else 0), futures=True),
                             want, (day, hh))
        self.assertTrue(is_market_hours(self.at(12, 3)))    # stocks: any weekday hour
        self.assertFalse(is_market_hours(self.at(11, 19)))  # stocks: not Sunday before 20:00
        self.assertTrue(is_market_hours(self.at(11, 20)))   # stocks: Sunday's overnight session
        self.assertFalse(is_market_hours(self.at(10, 21)))  # stocks: not Saturday

    def test_stock_overnight_bars(self):
        # 2026-10-09 Fri, 10 Sat, 11 Sun, 12 Mon
        self.assertTrue(in_overnight(self.at(12, 23)) and in_overnight(self.at(12, 3)))
        self.assertFalse(in_overnight(self.at(12, 4)) or in_overnight(self.at(12, 19, 59)))
        keep = {(11, 19): False, (11, 20): True, (12, 0): True, (12, 22): True,
                (9, 19): True, (9, 20): False, (10, 12): False}
        for (day, hh), want in keep.items():
            self.assertEqual(in_extended_session(self.at(day, hh, 0 if (day, hh) != (9, 19) else 59)),
                             want, (day, hh))


class FuturesVendor(FakeVendor, Quotes):
    """FakeVendor's chains as options on a future: 50 per contract."""

    def option_terms(self, symbol):
        return {"multiplier": 50.0, "futures": True}


class NoQuotes:
    def quote(self, symbol):
        raise AssertionError("a future is quoted by the connection with its options")


class Futures(unittest.TestCase):
    """Options on a future priced off it (Black-76), at their own multiplier."""
    EXP = "2030-03-19"   # two months: long enough for the rate to matter

    def black76(self, f, k, t, sigma, right):
        d1 = (math.log(f / k) + sigma * sigma * t / 2) / (sigma * math.sqrt(t))
        d2 = d1 - sigma * math.sqrt(t)
        df = math.exp(-R * t)
        if right == "call":
            return df * (f * norm_cdf(d1) - k * norm_cdf(d2))
        return df * (k * norm_cdf(-d2) - f * norm_cdf(-d1))

    def test_iv_and_gamma_are_black76(self):
        t = years_to_expiry(self.EXP, NOW)
        f, k, sigma = 5000.0, 5100.0, 0.18
        c = contract(k, "call", oi=10)
        c["bid"] = c["ask"] = self.black76(f, k, t, sigma, "call")
        (r,) = compute_gex([c], f, self.EXP, R, NOW, multiplier=50.0, futures=True)
        self.assertAlmostEqual(r["callIvComputed"], sigma, places=4)
        h = 0.5   # gamma per point of the future, by finite difference
        fd = (self.black76(f + h, k, t, sigma, "call") - 2 * self.black76(f, k, t, sigma, "call")
              + self.black76(f - h, k, t, sigma, "call")) / (h * h)
        self.assertAlmostEqual(r["callGammaComputed"] / fd, 1.0, places=3)
        self.assertAlmostEqual(r["callGexComputed"] / (fd * 10 * 50 * f * f * 0.01), 1.0, places=3)

    def test_delta_vanna_and_charm_are_black76(self):
        t = years_to_expiry(self.EXP, NOW)
        f, k, sigma, h = 5000.0, 5100.0, 0.18, 1e-3
        for right in ("call", "put"):
            c = contract(k, right, oi=10)
            c["bid"] = c["ask"] = self.black76(f, k, t, sigma, right)
            (r,) = compute_gex([c], f, self.EXP, R, NOW, multiplier=50.0, futures=True)

            def delta(ff=f, tt=t, ss=sigma):
                return (self.black76(ff + 0.01, k, tt, ss, right) - self.black76(ff - 0.01, k, tt, ss, right)) / 0.02

            self.assertAlmostEqual(r[f"{right}Delta"], delta(), places=4)
            self.assertAlmostEqual(r[f"{right}Dex"], delta() * 10 * 50 * f, delta=abs(r[f"{right}Dex"]) * 1e-3)
            vanna = (delta(ss=sigma + h) - delta(ss=sigma - h)) / (2 * h)
            self.assertAlmostEqual(r[f"{right}Vanna"] / (vanna * 0.01 * 10 * 50 * f), 1.0, places=2)
            charm = (delta(tt=t - h) - delta(tt=t + h)) / (2 * h)
            self.assertAlmostEqual(r[f"{right}Charm"] / (charm / 365 * 10 * 50 * f), 1.0, places=2)

    def test_stock_options_are_unchanged(self):
        a = compute_gex([contract(100, "call", oi=10)], 100.0, EXP, R, NOW)
        b = compute_gex([contract(100, "call", oi=10)], 100.0, EXP, R, NOW, 100.0, False)
        self.assertEqual(a, b)

    def test_snapshot_uses_the_terms_and_the_chains_quote(self):
        stock = build_snapshot(FakeVendor(), FakeVendor(), "XYZ", "XYZW", EXP, NOW, R)
        fut = FuturesVendor()
        s = build_snapshot(fut, NoQuotes(), "/XYZ", "XYZW", EXP, NOW, R)
        self.assertEqual(s["quoteSpot"], 100.0)
        self.assertEqual((s["callWall"], s["putWall"]), (stock["callWall"], stock["putWall"]))


class RootedVendor(FakeVendor):
    """A root whose only expiration is past the other root's ten nearest,
    like SPX's monthly or an E-mini's quarterly."""
    FAR = "2030-03-15"

    def __init__(self):
        super().__init__()
        for i in range(12):   # twelve XYZW dailies before it
            self.chains[f"2030-02-{i + 1:02d}"] = []
        self.chains[self.FAR] = [dict(c, root="XYZ", expiration=self.FAR) for c in self.chains[EXP]]

    def root_expirations(self, symbol):
        return {"XYZW": sorted(e for e in self.chains if e != self.FAR), "XYZ": [self.FAR]}


class Snapshot(unittest.TestCase):
    def test_a_roots_far_expiration_is_reached(self):
        v = RootedVendor()
        s = build_snapshot(v, v, "XYZ", "XYZ", RootedVendor.FAR, NOW, R)
        self.assertEqual(s["expirationsIncluded"], [RootedVendor.FAR])
        s = build_snapshot(v, v, "XYZ", "XYZ", "ALL", NOW, R)
        self.assertEqual(s["expirationsIncluded"], [RootedVendor.FAR])

    def test_only_expiration_fetches_one_chain_with_the_same_levels(self):
        # A background reading (server/gex_watch.py): one chain call, not ten.
        asked = []

        class Counting(FakeVendor):
            def chain(self, symbol, expiration):
                asked.append(expiration)
                return super().chain(symbol, expiration)

        v = Counting()
        full = build_snapshot(v, v, "XYZ", "XYZW", EXP, NOW, R)
        asked.clear()
        light = build_snapshot(v, v, "XYZ", "XYZW", EXP, NOW, R, only_expiration=True)
        self.assertEqual(asked, [EXP])
        for k in ("spot", "gammaFlip", "callWall", "putWall", "totalGexComputed", "strikes"):
            self.assertEqual(light[k], full[k], k)
        self.assertEqual([e["expiration"] for e in light["byExpiration"]], [EXP])

    def test_a_slow_source_reads_fewer_one_at_a_time_and_always_the_one_asked(self):
        # IBKR (Connector.max_expirations / fetch_workers), 2026-11-24.
        import threading
        import time as _time
        asked, live, most = [], [0], [0]
        guard = threading.Lock()
        WANT = "2030-02-05"

        class Slow(RootedVendor):
            max_expirations, fetch_workers = 4, 1

            def __init__(self):
                super().__init__()
                self.chains[WANT] = [dict(c, expiration=WANT) for c in self.chains[EXP]]

            def chain(self, symbol, expiration):
                with guard:
                    asked.append(expiration)
                    live[0] += 1
                    most[0] = max(most[0], live[0])
                _time.sleep(0.01)
                with guard:
                    live[0] -= 1
                return super().chain(symbol, expiration)

        v = Slow()
        s = build_snapshot(v, v, "XYZ", "XYZW", WANT, NOW, R)
        nearest = sorted(v.root_expirations("XYZ")["XYZW"])[:3]
        self.assertEqual(sorted(asked), sorted(nearest + [WANT]))
        self.assertEqual(most[0], 1)
        self.assertEqual(s["expirationsIncluded"], [WANT])
        # Other sources: unchanged, ten side by side.
        asked.clear()
        v2 = RootedVendor()
        v2.chain = lambda symbol, e, _c=v2.chain: (asked.append(e), _c(symbol, e))[1]
        build_snapshot(v2, v2, "XYZ", "XYZW", EXP, NOW, R)
        self.assertEqual(len(asked), 10)

    def test_each_expirations_contracts_are_handed_on(self):
        seen = {}
        snap = build_snapshot(FakeVendor(), FakeVendor(), "XYZ", "XYZW", "ALL", NOW, R,
                              on_chain=lambda exp, chain: seen.setdefault(exp, chain))
        self.assertEqual(sorted(seen), sorted(e["expiration"] for e in snap["byExpiration"]))
        self.assertTrue(all(c["root"] == "XYZW" for chain in seen.values() for c in chain))

    def build(self, vendor=None, expiration=EXP):
        vendor = vendor or FakeVendor()
        return build_snapshot(vendor, vendor, "XYZ", "XYZW", expiration, NOW, R)

    def test_one_expiration(self):
        s = self.build()
        self.assertEqual((s["underlying"], s["optionRoot"], s["expirationsIncluded"]), ("XYZ", "XYZW", [EXP]))
        self.assertEqual(s["asOf"], "2030-01-18T17:00:00.000Z")
        self.assertEqual(s["quoteSpot"], 100.0)
        self.assertEqual(s["prevClose"], 99.0)
        self.assertAlmostEqual(s["spot"], 101.0, delta=0.005)
        self.assertEqual(s["strikesAvailable"], 11)
        # The other root's million contracts never reach the 100 strike.
        self.assertLess(next(r for r in s["strikes"] if r["strike"] == 100)["callOi"], 1000)
        self.assertEqual([e["expiration"] for e in s["byExpiration"]], [EXP, "2030-01-25"])
        self.assertNotIn("gexVendor", s["strikes"][0])

    def test_levels_match_the_rows(self):
        s = self.build()
        rows = s["strikes"]
        self.assertEqual(s["gammaFlip"], find_gamma_flip(rows, s["spot"]))
        self.assertIn("zeroGamma", s)
        self.assertEqual((s["callWall"], s["putWall"]), find_walls(rows, s["spot"]))
        self.assertGreater(s["callWall"], s["spot"])
        self.assertLess(s["putWall"], s["spot"])

    def test_totals_and_levels_come_from_the_whole_chain_not_the_trim(self):
        # The weekly: on 0DTE nothing two strikes out has any gamma left to lose.
        full = self.build(expiration="2030-01-25")
        with mock.patch.object(snapshot, "STORED_STRIKE_WINDOW", 4):
            trimmed = self.build(expiration="2030-01-25")
        self.assertEqual(len(trimmed["strikes"]), 4)
        self.assertEqual(trimmed["strikesAvailable"], 11)
        self.assertEqual([r["strike"] for r in trimmed["strikes"]], [98, 100, 102, 104])
        for k in ("totalGexComputed", "totalGexComputedAbs", "totalGexVolume",
                  "gammaFlip", "callWall", "putWall"):
            self.assertEqual(trimmed[k], full[k], k)
        self.assertNotAlmostEqual(trimmed["totalGexComputedAbs"],
                                  sum(r["gexComputedAbs"] for r in trimmed["strikes"]))
        self.assertAlmostEqual(full["totalGexComputed"], sum(r["gexComputed"] for r in full["strikes"]))

    def test_all_expirations_adds_them_up(self):
        one = self.build()
        both = self.build(expiration="ALL")
        nxt = self.build(expiration="2030-01-25")
        self.assertEqual(both["expirationsIncluded"], [EXP, "2030-01-25"])
        self.assertEqual(both["spot"], one["spot"])  # the nearest expiration's
        self.assertAlmostEqual(both["totalGexComputed"],
                               one["totalGexComputed"] + nxt["totalGexComputed"])

    def test_volume_exposures_match_open_interests_when_the_counts_do(self):
        # Volume set to each contract's open interest: every total must come
        # out the same, signs included, for one expiration and for all.
        class Same(FakeVendor):
            def chain(self, symbol, expiration):
                return [{**c, "volume": c["open_interest"]} for c in super().chain(symbol, expiration)]

        v = Same()
        for expiration in (EXP, "2030-01-25", "ALL"):
            s = build_snapshot(v, v, "XYZ", "XYZW", expiration, NOW, R)
            for x, e in s["exposures"].items():
                self.assertNotEqual(e["net"], 0)
                for k, value in e.items():
                    self.assertAlmostEqual(s["exposuresVolume"][x][k], value, delta=abs(e["abs"]) * 1e-9)
            self.assertNotIn("callDexVolume", s["strikes"][0])

    def test_top_volume_is_each_sides_five_busiest_strikes(self):
        traded = {EXP: {("call", 110): 900, ("call", 100): 50, ("call", 102): 50, ("call", 104): 70,
                        ("call", 106): 60, ("call", 98): 10, ("put", 90): 30},
                  "2030-01-25": {("call", 98): 500, ("put", 92): 40}}

        class Traded(FakeVendor):
            def chain(self, symbol, expiration):
                return [{**c, "volume": traded[expiration].get((c["right"], c["strike"]), 0)}
                        for c in super().chain(symbol, expiration)]

        def top(expiration):
            t = build_snapshot(v, v, "XYZ", "XYZW", expiration, NOW, R)["topVolume"]
            return {side: [(r["strike"], r["volume"]) for r in t[side]] for side in t}

        v = Traded()
        with mock.patch.object(snapshot, "STORED_STRIKE_WINDOW", 4):   # 110 is outside it, and still first
            self.assertEqual(top(EXP), {"call": [(110, 900), (104, 70), (106, 60), (100, 50), (102, 50)],
                                        "put": [(90, 30)]})
            # All expirations: a strike's volume adds up across them.
            self.assertEqual(top("ALL")["call"][:2], [(110, 900), (98, 510)])
            self.assertEqual(top("ALL")["put"], [(92, 40), (90, 30)])

    def test_exposure_totals_come_from_the_whole_chain(self):
        full = self.build(expiration="2030-01-25")
        with mock.patch.object(snapshot, "STORED_STRIKE_WINDOW", 4):
            trimmed = self.build(expiration="2030-01-25")
        self.assertEqual(trimmed["exposures"], full["exposures"])
        self.assertEqual(trimmed["exposuresVolume"], full["exposuresVolume"])
        for x, e in full["exposures"].items():
            self.assertAlmostEqual(e["net"], sum(r[x] for r in full["strikes"]))
            self.assertAlmostEqual(e["call"], sum(r["call" + x.capitalize()] for r in full["strikes"]))
        both = self.build(expiration="ALL")
        one = self.build()
        self.assertAlmostEqual(both["exposures"]["dex"]["net"],
                               one["exposures"]["dex"]["net"] + full["exposures"]["dex"]["net"])
        point = both["byExpiration"][1]["points"][0]
        row = next(r for r in full["strikes"] if r["strike"] == point["strike"])
        self.assertEqual((point["dex"], point["vannaAbs"]), (row["dex"], row["vannaAbs"]))

    def test_moves_are_in_the_snapshot(self):
        s = self.build(expiration="2030-01-25")
        m = s["moves"]
        self.assertEqual((m["atm"]["expiration"], m["daily"]["expiration"], m["weekly"]["expiration"]),
                         ("2030-01-25", EXP, EXP))
        row = next(r for r in s["strikes"] if r["strike"] == m["atm"]["strike"])
        self.assertAlmostEqual(m["atm"]["iv"], (row["callIvComputed"] + row["putIvComputed"]) / 2)
        self.assertAlmostEqual(m["atm"]["iv"], 0.18, places=2)
        self.assertEqual(self.build(expiration="ALL")["moves"]["atm"]["expiration"], EXP)

    def test_refresh_errors(self):
        with self.assertRaises(RefreshError) as e:
            self.build(FakeVendor(quote={"last": None, "close": None, "prevclose": None}))
        self.assertFalse(e.exception.structural)
        with self.assertRaises(RefreshError) as e:
            self.build(expiration="2030-02-01")
        self.assertTrue(e.exception.structural)
        empty = FakeVendor()
        empty.chains = {EXP: [c for c in empty.chains[EXP] if c["root"] == "XYZ"]}
        with self.assertRaisesRegex(RefreshError, "no XYZW contracts"):
            self.build(empty)


if __name__ == "__main__":
    unittest.main()
