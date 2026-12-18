"""The charts: timeframes (core/bars.py), and the routes the Chart and GEX
tabs share (server/charts.py), against fake connections with made-up bars.

    python -m unittest discover -s tests -t .
"""

import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from connectors import ConnectorError, Connections, NotConnected
from core import ai, bars as tfs
from server import charts
from server.license import PremiumRequired


def minute_bars(day, minutes, start="09:30"):
    """One made-up bar a minute (or `minutes` apart) through the session."""
    h, m = map(int, start.split(":"))
    t, out, i = h * 60 + m, [], 0
    while t < 16 * 60:
        out.append({"t": f"{day}T{t // 60:02d}:{t % 60:02d}:00", "o": 100.0 + i, "h": 101.0 + i,
                    "l": 99.0 + i, "c": 100.5 + i, "v": 10})
        t += minutes
        i += 1
    return out


def daily(dates):
    return [{"t": d + "T00:00:00", "o": 10.0 + i, "h": 12.0 + i, "l": 9.0 + i, "c": 11.0 + i, "v": 5}
            for i, d in enumerate(dates)]


class Timeframes(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(tfs.parse("5m"), tfs.Timeframe(5, "m"))
        self.assertEqual(tfs.parse("2h"), tfs.Timeframe(120, "m"))
        self.assertEqual(tfs.parse("2h").label, "2h")
        self.assertEqual(tfs.parse("90m").label, "90m")
        self.assertEqual(tfs.parse("1D").label, "1D")
        for bad in ("", "5", "m5", "5x", "0m", "7h", "1d", "13W", "abc"):
            with self.assertRaises(ValueError, msg=bad):
                tfs.parse(bad)

    def test_base_is_the_largest_size_that_divides(self):
        everything = ("1min", "5min", "15min", "30min", "daily")
        self.assertEqual(tfs.base_interval(tfs.parse("3m"), everything), "1min")
        self.assertEqual(tfs.base_interval(tfs.parse("10m"), everything), "5min")
        self.assertEqual(tfs.base_interval(tfs.parse("2h"), everything), "30min")
        self.assertEqual(tfs.base_interval(tfs.parse("45m"), everything), "15min")
        self.assertEqual(tfs.base_interval(tfs.parse("1W"), everything), "daily")
        # Tradier has no 30-minute bars: 1h from 15.
        self.assertEqual(tfs.base_interval(tfs.parse("1h"), ("1min", "5min", "15min", "daily")), "15min")
        self.assertIsNone(tfs.base_interval(tfs.parse("3m"), ("5min",)))
        self.assertIsNone(tfs.base_interval(tfs.parse("1D"), ("5min",)))

    def test_intraday_bars_count_from_the_open_within_each_session(self):
        bars = minute_bars("2030-01-02", 30) + minute_bars("2030-01-03", 30)
        hours = tfs.aggregate(bars, tfs.parse("1h"), "30min")
        first_day = [b["t"][11:16] for b in hours if b["t"].startswith("2030-01-02")]
        self.assertEqual(first_day, ["09:30", "10:30", "11:30", "12:30", "13:30", "14:30", "15:30"])
        self.assertEqual(len(hours), 14)   # never a bar across two sessions
        h = hours[0]
        self.assertEqual((h["o"], h["h"], h["l"], h["c"], h["v"]), (100.0, 102.0, 99.0, 101.5, 20))
        self.assertEqual(hours[6]["v"], 10)   # 15:30-16:00: one bar of 30

    def test_three_minutes_from_one(self):
        bars = minute_bars("2030-01-02", 1)
        three = tfs.aggregate(bars, tfs.parse("3m"), "1min")
        self.assertEqual(len(three), 130)
        self.assertEqual([b["t"][11:16] for b in three[:3]], ["09:30", "09:33", "09:36"])

    def test_same_size_is_passed_through(self):
        bars = minute_bars("2030-01-02", 5)
        self.assertIs(tfs.aggregate(bars, tfs.parse("5m"), "5min"), bars)

    def test_extended_hours_count_back_from_the_open(self):
        pre = [{"t": f"2030-01-02T{h}:00", "o": 1, "h": 2, "l": 0, "c": 1, "v": 1}
               for h in ("04:00", "08:15", "08:45", "09:15", "16:00", "19:45")]
        got = tfs.aggregate(pre, tfs.parse("1h"), "15min")
        self.assertEqual([b["t"][11:16] for b in got], ["03:30", "07:30", "08:30", "15:30", "19:30"])

    def test_a_futures_bar_after_midnight_starts_at_midnight(self):
        # Counted back from 09:30, 1h's 00:00 bar would start at -00:30 and
        # 4h's at -02:30: times the chart can't read, so it drew nothing.
        night = [{"t": f"2030-01-02T{h}:00", "o": 1, "h": 2, "l": 0, "c": 1, "v": 1}
                 for h in ("00:00", "00:30", "01:00", "01:30", "23:30")]
        for tf, want in (("1h", ["00:00", "00:30", "01:30", "23:30"]), ("2h", ["00:00", "01:30", "23:30"]),
                         ("4h", ["00:00", "01:30", "21:30"])):
            got = tfs.aggregate(night, tfs.parse(tf), "30min")
            self.assertEqual([b["t"][11:16] for b in got], want, tf)

    def test_weeks_and_months(self):
        days = daily(["2030-01-02", "2030-01-03", "2030-01-04", "2030-01-07", "2030-01-08",
                      "2030-02-01"])
        weeks = tfs.aggregate(days, tfs.parse("1W"), "daily")
        # 2030-01-02 is a Wednesday: its week, the next, then February's.
        self.assertEqual([w["t"] for w in weeks],
                         ["2030-01-02T00:00:00", "2030-01-07T00:00:00", "2030-02-01T00:00:00"])
        self.assertEqual((weeks[0]["o"], weeks[0]["c"], weeks[0]["v"]), (10.0, 13.0, 15))
        months = tfs.aggregate(days, tfs.parse("1M"), "daily")
        self.assertEqual([m["t"][:7] for m in months], ["2030-01", "2030-02"])
        self.assertEqual(months[0]["h"], 16.0)
        two = tfs.aggregate(days, tfs.parse("2D"), "daily")
        self.assertEqual(len(two), 3)


class FakeBars:
    name = title = "Fake"

    def __init__(self, intervals=("1min", "5min", "15min", "30min", "daily"), futures=True, fail=False):
        self.intervals, self.futures, self.fail = intervals, futures, fail
        self.asked = []

    def capabilities(self):
        return ["bars"]

    def bars(self, symbol, days, interval="5min", extended=False):
        self.asked.append((symbol, interval) + (("extended",) if extended else ()))
        if self.fail or (symbol.startswith("/") and not self.futures):
            raise ConnectorError(f"no bars for {symbol}")
        if interval == "daily":
            return daily(["2030-01-02", "2030-01-03"])
        size = int(interval[:-3])
        if extended:
            return (minute_bars("2030-01-02", size, "04:00")
                    + [{**b, "t": b["t"].replace("T04:", "T16:").replace("T05:", "T17:")
                                        .replace("T06:", "T18:").replace("T07:", "T19:")}
                       for b in minute_bars("2030-01-02", size, "04:00") if b["t"][11:13] < "08"]
                    + [{**b, "t": b["t"].replace("T04:", "T20:")}     # the overnight session
                       for b in minute_bars("2030-01-02", size, "04:00") if b["t"][11:13] == "04"])
        return minute_bars("2030-01-02", size)


class FakeLLM:
    """An AI connection with three models; each answers the next of `replies`."""
    name = title = "Fake AI"
    model, models = "m1", ("m1", "m2", "m3")

    def __init__(self, replies):
        self.replies, self.asked = list(replies), []

    def capabilities(self):
        return ["llm"]

    def chat(self, messages, model=None):
        self.asked.append((messages, model))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        yield from (reply[:5], reply[5:])


class Lic:
    def __init__(self, premium):
        self.premium = premium


class Routes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "charts"

    def client(self, conns, premium=True):
        app = FastAPI()
        app.add_exception_handler(PremiumRequired, lambda req, e: JSONResponse({"module": e.module}, 402))
        self.lic = Lic(premium)
        app.include_router(charts.make_router(conns, self.folder, self.lic))
        return TestClient(app)

    def test_bars_at_a_timeframe(self):
        fake = FakeBars()
        c = self.client(Connections({"a": fake}, {"bars": "a"}))
        body = c.get("/api/chart/bars?symbol=SPY&tf=2h").json()
        self.assertEqual((body["tf"], body["base"], body["source"], body["intraday"]), ("2h", "30min", "a", True))
        self.assertEqual([b["t"][11:16] for b in body["bars"]], ["09:30", "11:30", "13:30", "15:30"])
        self.assertFalse(body["cached"])
        self.assertTrue(c.get("/api/chart/bars?symbol=SPY&tf=4h").json()["cached"])   # the same 30m bars
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY&tf=1W").json()["intraday"], False)
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY&tf=7x").status_code, 400)

    def test_extended_hours(self):
        fake = FakeBars()
        c = self.client(Connections({"a": fake}, {"bars": "a"}))
        regular = c.get("/api/chart/bars?symbol=SPY&tf=5m").json()
        self.assertFalse(regular["extended"])
        ext = c.get("/api/chart/bars?symbol=SPY&tf=5m&ext=1").json()
        self.assertTrue(ext["extended"])
        self.assertFalse(ext["cached"])   # not the regular-hours bars from the cache
        self.assertEqual(fake.asked[-1], ("SPY", "5min", "extended"))
        self.assertEqual(ext["bars"][0]["t"][11:16], "04:00")
        self.assertEqual(ext["bars"][-1]["t"][11:16], "19:55")
        self.assertTrue(c.get("/api/chart/bars?symbol=SPY&tf=5m&ext=1").json()["cached"])
        self.assertFalse(ext["overnight"])
        # ext=2: the same bars from the cache, the overnight session kept
        night = c.get("/api/chart/bars?symbol=SPY&tf=5m&ext=2").json()
        self.assertTrue(night["extended"] and night["overnight"] and night["cached"])
        self.assertEqual(night["bars"][-1]["t"][11:16], "20:55")
        self.assertEqual(len(night["bars"]), len(ext["bars"]) + 12)
        # A daily chart is the same either way.
        self.assertFalse(c.get("/api/chart/bars?symbol=SPY&tf=1D&ext=1").json()["extended"])
        self.assertEqual(fake.asked[-1], ("SPY", "daily"))

    def test_a_symbol_the_bars_source_lacks_comes_from_another(self):
        stocks, futures = FakeBars(futures=False), FakeBars(futures=True)
        c = self.client(Connections({"tradier": stocks, "tasty": futures}, {"bars": "tradier"}))
        self.assertEqual(c.get("/api/chart/bars?symbol=SPX&tf=5m").json()["source"], "tradier")
        self.assertEqual(futures.asked, [])
        self.assertEqual(c.get("/api/chart/bars?symbol=%2FES&tf=5m").json()["source"], "tasty")
        self.assertEqual(stocks.asked[-1], ("/ES", "5min"))

    def test_a_timeframe_one_source_cant_build_comes_from_another(self):
        few, many = FakeBars(intervals=("5min",)), FakeBars()
        c = self.client(Connections({"few": few, "many": many}, {"bars": "few"}))
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY&tf=3m").json()["source"], "many")
        self.assertEqual(few.asked, [])

    def test_nobody_answers(self):
        c = self.client(Connections({"a": FakeBars(fail=True)}, {"bars": "a"}))
        res = c.get("/api/chart/bars?symbol=SPY&tf=5m")
        self.assertEqual(res.status_code, 502)
        self.assertIn("didn't answer", res.json()["error"])

    def test_a_free_copy_gets_five_minute_bars_and_no_settings(self):
        c = self.client(Connections({"a": FakeBars()}, {"bars": "a"}), premium=False)
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY&tf=5m").status_code, 200)
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY").status_code, 200)
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY&tf=1h").status_code, 402)
        self.assertEqual(c.get("/api/chart/bars?symbol=SPY&tf=5m&ext=1").status_code, 402)
        self.assertEqual(c.put("/api/chart/settings", json={"timeframe": "1h"}).status_code, 402)
        got = c.get("/api/chart/settings").json()
        self.assertEqual((got["timeframe"], got["editable"]), ("5m", False))

    def test_settings_are_kept_in_the_members_folder(self):
        c = self.client(Connections({}, {}))
        self.assertEqual(c.get("/api/chart/settings").json()["timeframe"], "5m")
        ind = {"uid": "u1", "id": "od.sma", "params": {"length": 20}, "style": {"color": "#ff0000"}}
        self.assertFalse(c.get("/api/chart/settings").json()["extended"])
        res = c.put("/api/chart/settings", json={"timeframe": "120m", "timeframes": ["3m", "3m", "2h"],
                                                "extended": True, "indicators": [ind], "junk": 1})
        self.assertEqual(res.status_code, 200)
        saved = json.loads((self.folder / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["timeframe"], saved["timeframes"]), ("2h", ["3m", "2h"]))
        self.assertTrue(saved["extended"])
        self.assertEqual(saved["indicators"][0]["params"], {"length": 20})
        self.assertNotIn("junk", saved)
        self.assertEqual(c.get("/api/chart/settings").json()["timeframes"], ["3m", "2h"])
        # Going free hides them without losing them.
        self.lic.premium = False
        self.assertEqual(c.get("/api/chart/settings").json()["timeframes"], [])
        self.lic.premium = True
        self.assertEqual(c.get("/api/chart/settings").json()["timeframes"], ["3m", "2h"])

    def test_anchors_are_kept_for_each_symbol(self):
        c = self.client(Connections({}, {}))
        anchors = {"SPY": {"anchor": "2026-11-09T10:35:00"}, "/ES": {"anchor": "2026-11-08T18:00:00"}, "QQQ": {}}
        ind = {"uid": "u1", "id": "od.avwap", "params": {}, "style": {}, "anchors": anchors}
        self.assertEqual(c.put("/api/chart/settings", json={"indicators": [ind]}).status_code, 200)
        saved = c.get("/api/chart/settings").json()["indicators"][0]["anchors"]
        self.assertEqual(saved, {"SPY": {"anchor": "2026-11-09T10:35:00"}, "/ES": {"anchor": "2026-11-08T18:00:00"}})
        # One saved before anchors existed reads as none.
        plain = {"uid": "u2", "id": "od.sma"}
        self.assertEqual(c.put("/api/chart/settings", json={"indicators": [plain]}).status_code, 200)
        self.assertEqual(c.get("/api/chart/settings").json()["indicators"][0]["anchors"], {})

    def test_bad_anchors_are_refused(self):
        c = self.client(Connections({}, {}))
        for anchors in ([], {"SPY": "2026-11-09T10:35:00"}, {"SPY": {"anchor": "yesterday"}},
                        {"SPY": {"anchor": 5}}, {f"S{i}": {"a": "2026-11-09T10:35:00"} for i in range(201)}):
            ind = {"uid": "u", "id": "od.avwap", "anchors": anchors}
            self.assertEqual(c.put("/api/chart/settings", json={"indicators": [ind]}).status_code, 400,
                             str(anchors)[:60])

    def test_drawings_are_kept_for_each_symbol(self):
        c = self.client(Connections({}, {}))
        trend = {"id": "abcd12", "type": "trend", "ext": True, "color": "#123456", "junk": 1,
                 "points": [{"t": "2026-11-09T10:35:00", "p": 680.5}, {"t": "2026-11-10T11:00:00", "p": 684}]}
        level = {"id": "efgh34", "type": "hline", "points": [{"t": "2026-11-09T10:35:00", "p": 6800}]}
        fib = {"id": "ijkl56", "type": "fib", "color": "red",
               "points": [{"t": "2026-11-03T09:30:00", "p": 670}, {"t": "2026-11-07T15:55:00", "p": 690.25}]}
        body = {"drawings": {"SPY": [trend, fib], "/ES": [level], "QQQ": []}}
        self.assertEqual(c.put("/api/chart/settings", json=body).status_code, 200)
        saved = c.get("/api/chart/settings").json()["drawings"]
        self.assertEqual(sorted(saved), ["/ES", "SPY"])
        self.assertEqual(saved["SPY"][0], {k: v for k, v in trend.items() if k != "junk"})
        self.assertNotIn("color", saved["SPY"][1])   # not a #rrggbb: the default colour
        # Settings saved before drawings existed read as none.
        self.assertEqual(c.put("/api/chart/settings", json={"timeframe": "5m"}).status_code, 200)
        self.assertEqual(c.get("/api/chart/settings").json()["drawings"], {})

    def test_bad_drawings_are_refused(self):
        c = self.client(Connections({}, {}))
        pt = {"t": "2026-11-09T10:35:00", "p": 1.0}
        for drawings in ([], {"SPY": {}}, {"SPY": [{"id": "abcd12", "type": "ray", "points": [pt, pt]}]},
                         {"SPY": [{"id": "abcd12", "type": "trend", "points": [pt]}]},
                         {"SPY": [{"id": "x", "type": "hline", "points": [pt]}]},
                         {"SPY": [{"id": "abcd12", "type": "hline", "points": [{"t": "today", "p": 1}]}]},
                         {"SPY": [{"id": "abcd12", "type": "hline", "points": [{"t": pt["t"], "p": "1"}]}]},
                         {"SPY": [{"id": "abcd12", "type": "hline", "points": [pt]}] * 101}):
            self.assertEqual(c.put("/api/chart/settings", json={"drawings": drawings}).status_code, 400,
                             str(drawings)[:80])

    def test_bad_settings_are_refused(self):
        c = self.client(Connections({}, {}))
        for body in ({"timeframe": "7q"}, {"indicators": [{"id": "x"}]},
                     {"indicators": [{"uid": "u", "id": "x", "params": {"a": [1]}}]},
                     {"timeframes": "5m"}):
            self.assertEqual(c.put("/api/chart/settings", json=body).status_code, 400, body)
        self.assertFalse((self.folder / "settings.json").exists())

    def test_built_ins_and_the_members_own(self):
        builtin = Path(self._tmp.name) / "builtin"
        builtin.mkdir()
        (builtin / "a.js").write_text("indicator({})", encoding="utf-8")
        (builtin / "index.json").write_text(json.dumps({"indicators": [
            {"id": "od.a", "file": "a.js", "version": 2, "verified": "2030-01-02"},
            {"id": "od.gone", "file": "gone.js", "version": 1}]}), encoding="utf-8")
        app = FastAPI()
        app.add_exception_handler(PremiumRequired, lambda req, e: JSONResponse({"module": e.module}, 402))
        app.include_router(charts.make_router(Connections({}, {}), self.folder, Lic(True), builtin))
        c = TestClient(app)
        got = c.get("/api/chart/indicators").json()
        self.assertEqual(got["builtin"], [{"id": "od.a", "version": 2, "verified": "2030-01-02",
                                           "code": "indicator({})"}])
        self.assertEqual(got["mine"], [])

        res = c.put("/api/chart/indicators/my.abc123", json={"name": " VWAP ", "code": "indicator({})",
                                                             "origin": "ai"})
        self.assertEqual(res.status_code, 200)
        created = res.json()["created"]
        mine = c.get("/api/chart/indicators").json()["mine"]
        self.assertEqual([(m["id"], m["name"], m["origin"]) for m in mine], [("my.abc123", "VWAP", "ai")])
        self.assertTrue((self.folder / "indicators" / "my.abc123.json").exists())
        # An edit keeps when it was first made.
        again = c.put("/api/chart/indicators/my.abc123", json={"name": "VWAP 2", "code": "x", "created": 1})
        self.assertEqual(again.json()["created"], created)

        # A built-in's id, or any other shape, can't be written or removed.
        self.assertEqual(c.put("/api/chart/indicators/od.a", json={"name": "x", "code": "x"}).status_code, 400)
        self.assertEqual(c.put("/api/chart/indicators/my.ab", json={"name": "x", "code": "x"}).status_code, 400)
        self.assertEqual(c.delete("/api/chart/indicators/od.a").status_code, 400)
        for body in ({"code": "x"}, {"name": "x"}, {"name": "x", "code": "x", "origin": "who"},
                     {"name": "x", "code": "x" * (charts.MAX_CODE_BYTES + 1)}):
            self.assertEqual(c.put("/api/chart/indicators/my.zzz999", json=body).status_code, 400, body)

        self.assertEqual(c.delete("/api/chart/indicators/my.abc123").status_code, 200)
        self.assertEqual(c.delete("/api/chart/indicators/my.abc123").status_code, 404)
        self.assertEqual(c.get("/api/chart/indicators").json()["mine"], [])

    def test_a_free_copy_has_no_indicators(self):
        c = self.client(Connections({}, {}), premium=False)
        self.assertEqual(c.get("/api/chart/indicators").status_code, 402)
        self.assertEqual(c.put("/api/chart/indicators/my.abc123", json={"name": "x", "code": "x"}).status_code, 402)
        self.assertEqual(c.delete("/api/chart/indicators/my.abc123").status_code, 402)

    def ai_client(self, replies, premium=True):
        """The routes, with an AI connection whose models answer `replies` in
        turn (an Exception is a model failing)."""
        web = Path(self._tmp.name) / "web"
        (web / "js").mkdir(parents=True)
        (web / "indicators").mkdir()
        (web / "js" / "indicator-lib.js").write_text("// THE FORMAT", encoding="utf-8")
        (web / "indicators" / "index.json").write_text('{"indicators": []}', encoding="utf-8")
        llm = FakeLLM(replies)
        app = FastAPI()
        app.add_exception_handler(PremiumRequired, lambda req, e: JSONResponse({"module": e.module}, 402))
        app.include_router(charts.make_router(Connections({"ai": llm}, {"llm": "ai"}), self.folder,
                                              Lic(premium), web / "indicators"))
        return TestClient(app), llm

    def test_the_ai_writes_an_indicator(self):
        c, llm = self.ai_client(["Here it is:\n```javascript\nindicator({ name: \"Mid\" });\n```\nEnjoy."])
        res = c.post("/api/chart/ai-indicator", json={"request": "the midpoint of each bar"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"code": 'indicator({ name: "Mid" });\n', "model": "m1", "skipped": []})
        system, user = llm.asked[0][0]
        self.assertIn("THE FORMAT", system["content"])            # the helpers, whole
        self.assertTrue(system["content"].startswith(ai.SYSTEM_PROMPT))   # the app's one prompt
        self.assertEqual(user, {"role": "user", "content": "the midpoint of each bar"})
        self.assertFalse((self.folder / "indicators").exists())  # nothing saved

    def test_changing_one_sends_its_code_and_error(self):
        c, llm = self.ai_client(["```js\nindicator({})\n```"])
        c.post("/api/chart/ai-indicator", json={"request": "make it red", "code": "indicator({old})",
                                                "problem": "calc returned no line"})
        ask = llm.asked[0][0][1]["content"]
        self.assertIn("make it red", ask)
        self.assertIn("indicator({old})", ask)
        self.assertIn("calc returned no line", ask)

    def test_a_question_gets_an_answer_and_the_talk_goes_along(self):
        c, llm = self.ai_client(["Add it from the chart's indicator list; the line is the 20 bar average."])
        talk = [{"role": "user", "content": "a 20 period SMA"},
                {"role": "assistant", "content": "(Wrote the code now in the editor.)"}]
        res = c.post("/api/chart/ai-indicator", json={"request": "how do I use it?",
                                                      "code": "indicator({old})", "talk": talk})
        self.assertEqual(res.json(), {"answer": "Add it from the chart's indicator list; "
                                                "the line is the 20 bar average.", "model": "m1", "skipped": []})
        messages = llm.asked[0][0]
        self.assertEqual(messages[1:3], talk)                       # the talk so far, before the question
        self.assertIn("how do I use it?", messages[3]["content"])
        self.assertIn("indicator({old})", messages[3]["content"])
        bad = c.post("/api/chart/ai-indicator", json={"request": "x", "talk": [{"role": "system", "content": "x"}]})
        self.assertEqual(bad.status_code, 400)

    def test_a_fix_or_conversion_always_wants_code(self):
        c, llm = self.ai_client(["I can't see the problem.", "```js\nindicator({})\n```"])
        res = c.post("/api/chart/ai-indicator", json={"request": "Fix the error.", "code": "indicator({})",
                                                      "problem": "boom"})
        self.assertEqual(res.json()["model"], "m2")

    def test_a_failing_or_advising_model_is_skipped(self):
        c, llm = self.ai_client([ConnectorError("rate limited"),
                                 "```js\nindicator({ plots: { x: { label: \"Buy here\" } } })\n```",
                                 "```js\nindicator({ name: \"Cross\" })\n```"])
        res = c.post("/api/chart/ai-indicator", json={"request": "buy signals"})
        self.assertEqual(res.json()["model"], "m3")
        self.assertEqual([m for _, m in llm.asked], ["m1", "m2", "m3"])

    def test_a_tradingview_script_is_converted_and_keeps_its_notice(self):
        pine = ("// This source code is subject to the terms of the Mozilla Public License 2.0\n"
                "// © someone\n//@version=5\nindicator(\"X\")\nplot(close)\n")
        c, llm = self.ai_client(["```js\n// Converted from TradingView Pine Script.\nindicator({ name: \"X\" });\n```"])
        res = c.post("/api/chart/ai-indicator", json={"pine": pine, "request": "thicker line"})
        code = res.json()["code"]
        self.assertTrue(code.startswith("// This source code is subject to the terms of the Mozilla Public "
                                        "License 2.0\n// © someone\n"))   # put back: the AI dropped them
        system, user = llm.asked[0][0]
        self.assertIn("Converting a TradingView Pine Script", system["content"])
        self.assertIn("plot(close)", user["content"])
        self.assertIn("thicker line", user["content"])
        self.assertEqual(c.post("/api/chart/ai-indicator", json={"pine": " "}).status_code, 400)
        self.assertEqual(c.post("/api/chart/ai-indicator", json={"pine": "x" * 40_001}).status_code, 400)

    def test_the_ai_tabs_pick_is_asked_first(self):
        c, llm = self.ai_client([ConnectorError("busy"), "```js\nindicator({})\n```"])
        res = c.post("/api/chart/ai-indicator", json={"request": "x", "model": "m3"})
        self.assertEqual(res.json()["model"], "m1")
        self.assertEqual([m for _, m in llm.asked], ["m3", "m1"])   # then the connection's, without m3 again
        # The answer says which were skipped and why, so the pick isn't silently passed over.
        self.assertEqual(res.json()["skipped"], [{"model": "m3", "error": "busy"}])
        self.assertEqual(c.post("/api/chart/ai-indicator", json={"request": "x", "model": "bad id!"}).status_code, 400)

    def test_a_pick_for_another_connection_is_left_out(self):
        # Picked on the AI tab while OpenRouter served; Ollama serves now.
        c, llm = self.ai_client(["```js\nindicator({})\n```", "```js\nindicator({})\n```"])
        res = c.post("/api/chart/ai-indicator", json={"request": "x", "model": "vendor/old:free",
                                                      "connection": "openrouter"})
        self.assertEqual((res.json()["model"], res.json()["skipped"]), ("m1", []))
        self.assertEqual([m for _, m in llm.asked], ["m1"])
        # Made for the one serving: asked first, as before.
        c.post("/api/chart/ai-indicator", json={"request": "x", "model": "m3", "connection": "ai"})
        self.assertEqual([m for _, m in llm.asked], ["m1", "m3"])

    def test_every_model_failing(self):
        c, _ = self.ai_client(["// bare code, no indicator", "```js\nindicator({ name: \"Sell zone\" })\n```",
                               ConnectorError("gone")])
        res = c.post("/api/chart/ai-indicator", json={"request": "x"})
        self.assertEqual(res.status_code, 502)
        self.assertIn("no indicator", res.json()["error"])
        self.assertIn("trade call", res.json()["error"])

    def test_bad_requests_and_free_copies(self):
        c, llm = self.ai_client(["```js\nindicator({})\n```"])
        self.assertEqual(c.post("/api/chart/ai-indicator", json={"request": " "}).status_code, 400)
        self.assertEqual(c.post("/api/chart/ai-indicator", json={"request": "x" * 2001}).status_code, 400)
        self.assertEqual(llm.asked, [])
        app = FastAPI()
        app.add_exception_handler(PremiumRequired, lambda req, e: JSONResponse({"module": e.module}, 402))
        app.include_router(charts.make_router(Connections({}, {}), self.folder, Lic(False)))
        self.assertEqual(TestClient(app).post("/api/chart/ai-indicator", json={"request": "x"}).status_code, 402)

    def test_no_ai_connected(self):
        app = FastAPI()
        app.add_exception_handler(NotConnected, lambda req, e: JSONResponse({"error": str(e)}, 503))
        app.include_router(charts.make_router(Connections({}, {}), self.folder, Lic(True)))
        self.assertEqual(TestClient(app).post("/api/chart/ai-indicator", json={"request": "x"}).status_code, 503)

    def test_a_damaged_file_starts_over(self):
        self.folder.mkdir(parents=True)
        (self.folder / "settings.json").write_text("{not json", encoding="utf-8")
        c = self.client(Connections({}, {}))
        self.assertEqual(c.get("/api/chart/settings").json()["timeframe"], "5m")


if __name__ == "__main__":
    unittest.main()
