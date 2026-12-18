"""OpenRouter (connectors/openrouter.py) against a fake OpenRouter API, plus
its quirks: the event stream's keep-alives, reasoning, an error after a 200,
and its UTF-8 without a charset.

    python -m unittest discover -s tests -t .
"""

import json
import unittest

import requests

from connectors.base import ConnectorError
from connectors.openrouter import DEFAULT_MODEL, OpenRouterConnector
from tests.contract import ConnectorContract


def sse(*chunks, done=True):
    """An event stream as OpenRouter sends it, as raw lines (bytes)."""
    lines = [b": OPENROUTER PROCESSING", b""]
    for c in chunks:
        lines += [b"data: " + json.dumps(c, ensure_ascii=False).encode("utf-8"), b""]
    if done:
        lines += [b"data: [DONE]", b""]
    return lines


def delta(content=None, reasoning=None):
    d = {}
    if content is not None:
        d["content"] = content
    if reasoning is not None:
        d["reasoning"] = reasoning
    return {"id": "gen-fake", "choices": [{"index": 0, "delta": d, "finish_reason": None}]}


REPLY = sse(delta(reasoning="The user asks about"), delta(reasoning=" a flip."),
            delta(content=""), delta(content="The gamma flip is "), delta(content="where net GEX "),
            delta(content="changes sign — “per strike”."))


class Response:
    def __init__(self, status, body=None, lines=None, fail_after=None):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)
        self._lines, self._fail_after = lines or [], fail_after
        self.closed = False

    def json(self):
        return json.loads(self.text)

    def iter_lines(self):
        for i, line in enumerate(self._lines):
            if self._fail_after is not None and i >= self._fail_after:
                raise requests.ConnectionError("fake: connection reset")
            yield line

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True


class FakeOpenRouter:
    """Stands in for requests.Session."""

    def __init__(self, fail=None, lines=None, models=(DEFAULT_MODEL, "other/model")):
        self.fail, self.lines, self.models = fail, lines or REPLY, list(models)
        self.headers, self.posts, self.gets, self.responses = {}, [], [], []

    def get(self, url, timeout=None):
        path = url.split("/api/v1", 1)[1]
        self.gets.append(path)
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "401":
            return Response(401, {"error": {"code": 401, "message": "No auth credentials found"}})
        if path == "/key":
            return Response(200, {"data": {"label": "sk-or-v1-abc...xyz", "usage": 0.25,
                                           "limit": 5.0, "is_free_tier": False}})
        if path == "/models":
            return Response(200, {"data": [
                {"id": m, "name": m.split("/")[-1].title(),
                 "pricing": {"prompt": "0" if m.endswith(":free") else "0.000001", "completion": "0"}}
                for m in self.models] + [{"id": "zero/priced", "name": "Also free",
                                          "pricing": {"prompt": "0", "completion": "0"}},
                                         {"id": "music/preview", "name": "Music", "pricing": {"prompt": "0", "completion": "0"},
                                          "architecture": {"output_modalities": ["text", "audio"]}},
                                         {"id": "some/router", "name": "Router", "pricing": {"prompt": "-1", "completion": "-1"}}]})
        raise AssertionError(f"unexpected GET {path}")

    def post(self, url, json=None, stream=False, timeout=None):
        path = url.split("/api/v1", 1)[1]
        assert path == "/chat/completions", f"unexpected POST {path}"
        self.posts.append(json)
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "401":
            r = Response(401, {"error": {"code": 401, "message": "No auth credentials found"}})
        elif self.fail == "429":
            r = Response(429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-day"}})
        elif self.fail == "upstream":
            r = Response(429, {"error": {"code": 429, "message": "Provider returned error", "metadata": {
                "raw": "made-up/model:free is temporarily rate-limited upstream. Please retry shortly.",
                "provider_name": "Made-up"}}})
        elif self.fail == "html":
            r = Response(502, "<html>Bad gateway</html>")
        elif self.fail == "reset":
            r = Response(200, lines=self.lines, fail_after=4)
        else:
            r = Response(200, lines=self.lines)
        self.responses.append(r)
        return r


def openrouter(fail=None, lines=None, **settings):
    c = OpenRouterConnector({"api_key": "sk-or-made-up", "model": DEFAULT_MODEL,
                             "base_url": "https://fake.invalid/api/v1", **settings})
    fake = FakeOpenRouter(fail, lines)
    fake.headers = c._http.headers
    c._http = fake
    return c, fake


class OpenRouterContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return openrouter()[0]

    def failing_connector(self):
        return openrouter("401")[0]


class Quirks(unittest.TestCase):
    MESSAGES = [{"role": "user", "content": "What is a gamma flip?"}]

    def test_reply_is_the_content_only(self):
        c, fake = openrouter()
        self.assertEqual("".join(c.chat(self.MESSAGES)),
                         "The gamma flip is where net GEX changes sign — “per strike”.")
        sent = fake.posts[0]
        self.assertEqual(sent["model"], DEFAULT_MODEL)
        self.assertEqual(sent["messages"], self.MESSAGES)
        self.assertTrue(sent["stream"])
        self.assertEqual(sent["reasoning"], {"exclude": True})
        self.assertEqual(sent["transforms"], [], "never cut a request short without saying so")
        self.assertEqual(fake.headers["Authorization"], "Bearer sk-or-made-up")
        self.assertTrue(fake.responses[0].closed)

    def test_the_model_is_the_users_choice(self):
        c, fake = openrouter(model="  other/model ")
        list(c.chat(self.MESSAGES))
        self.assertEqual((c.model, fake.posts[0]["model"]), ("other/model", "other/model"))
        self.assertEqual(OpenRouterConnector({"api_key": "k", "model": ""}).model, DEFAULT_MODEL)

    def test_backup_models_in_the_setting(self):
        c, fake = openrouter(model=" a/one:free, b/two:free,\nc/three  a/one:free")
        self.assertEqual(c.models, ("a/one:free", "b/two:free", "c/three"))
        self.assertEqual(c.model, "a/one:free")
        list(c.chat(self.MESSAGES))
        list(c.chat(self.MESSAGES, model="b/two:free"))
        self.assertEqual([p["model"] for p in fake.posts], ["a/one:free", "b/two:free"])
        self.assertNotIn("models", fake.posts[0], "the fallback is the AI tab's, one model a request")

    def test_check_names_every_model(self):
        c, _ = openrouter(model=f"{DEFAULT_MODEL}, other/model")
        self.assertEqual(c.check(), f"key works; models {DEFAULT_MODEL}, other/model; $0.25 of $5.00 used")
        c, _ = openrouter(model=f"{DEFAULT_MODEL}, gone/one, gone/two")
        with self.assertRaisesRegex(ConnectorError, "no model called 'gone/one', 'gone/two'"):
            c.check()

    def test_the_catalog_for_the_picker(self):
        c, fake = openrouter()
        self.assertEqual(c.model_catalog(), [
            {"id": "zero/priced", "name": "Also free", "free": True, "prompt": 0.0, "completion": 0.0},
            {"id": "other/model", "name": "Model", "free": False, "prompt": 1.0, "completion": 0.0},
            {"id": DEFAULT_MODEL, "name": DEFAULT_MODEL.split("/")[-1].title(), "free": True,
             "prompt": 0.0, "completion": 0.0}])   # no music model, no router without a price
        c.model_catalog()
        self.assertEqual(fake.gets, ["/models"], "kept for a while, not read on every look")

    def test_no_key_no_connection(self):
        with self.assertRaisesRegex(ValueError, "key is empty"):
            OpenRouterConnector({"api_key": ""})

    def test_refusals_say_why(self):
        for fail, expect in (("401", r"\(401\): No auth credentials"),
                             ("429", r"\(429\): Rate limit exceeded: free-models-per-day"),
                             ("upstream", r"\(429\): made-up/model:free is temporarily rate-limited upstream"),
                             ("html", r"\(502\): <html>Bad gateway"),
                             ("network", "unreachable")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(openrouter(fail)[0].chat(self.MESSAGES))

    def test_an_error_after_the_reply_began(self):
        lines = sse(delta(content="Half a"), {"error": {"code": 502, "message": "Provider disconnected"}},
                    done=False)
        got = []
        with self.assertRaisesRegex(ConnectorError, "Provider disconnected"):
            for piece in openrouter(lines=lines)[0].chat(self.MESSAGES):
                got.append(piece)
        self.assertEqual(got, ["Half a"])

    def test_a_dropped_connection_mid_reply(self):
        with self.assertRaisesRegex(ConnectorError, "stopped answering"):
            list(openrouter("reset")[0].chat(self.MESSAGES))

    def test_junk_in_the_stream(self):
        with self.assertRaisesRegex(ConnectorError, "isn't JSON"):
            list(openrouter(lines=[b"data: {not json"])[0].chat(self.MESSAGES))

    def test_stream_without_done_still_ends(self):
        self.assertEqual("".join(openrouter(lines=sse(delta(content="ok"), done=False))[0]
                                 .chat(self.MESSAGES)), "ok")

    def test_check(self):
        c, fake = openrouter()
        self.assertEqual(c.check(), f"key works; model {DEFAULT_MODEL}; $0.25 of $5.00 used")
        self.assertEqual(fake.gets, ["/key", "/models"])
        self.assertEqual(fake.posts, [], "a test must not spend a request on the model")

    def test_check_names_a_model_that_isnt_there(self):
        c, _ = openrouter(model="nobody/nothing")
        with self.assertRaisesRegex(ConnectorError, "no model called 'nobody/nothing'"):
            c.check()

    def test_check_with_a_bad_key(self):
        with self.assertRaisesRegex(ConnectorError, "401"):
            openrouter("401")[0].check()

    def test_the_key_never_appears_in_an_error(self):
        for fail in ("401", "429", "network", "reset", "html"):
            try:
                list(openrouter(fail)[0].chat(self.MESSAGES))
            except ConnectorError as e:
                self.assertNotIn("sk-or-made-up", str(e))


if __name__ == "__main__":
    unittest.main()
