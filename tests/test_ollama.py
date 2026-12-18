"""Ollama (connectors/ollama.py) against a fake Ollama API, plus its quirks:
one JSON object a line, thinking ignored, an error after a 200, the context
asked for each request, and the app vs the cloud.

    python -m unittest discover -s tests -t .
"""

import json
import unittest

import requests

from connectors.base import ConnectorError
from connectors.ollama import CLOUD_BASE_URL, CLOUD_GROUP, LOCAL_GROUP, MIN_CONTEXT, OllamaConnector
from tests.contract import ConnectorContract

MODEL = "made-up:8b"


def ndjson(*chunks, done=True):
    """A reply stream as Ollama sends it, as raw lines (bytes)."""
    lines = [json.dumps({"model": MODEL, "message": {"role": "assistant", **c}, "done": False},
                        ensure_ascii=False).encode("utf-8") for c in chunks]
    if done:
        lines.append(json.dumps({"model": MODEL, "message": {"role": "assistant", "content": ""},
                                 "done": True, "done_reason": "stop"}).encode("utf-8"))
    return lines


REPLY = ndjson({"content": "", "thinking": "The user asks"}, {"content": "", "thinking": " about a flip."},
               {"content": "The gamma flip is "}, {"content": "where net GEX "},
               {"content": "changes sign — “per strike”."})

TAGS = {"models": [
    {"name": MODEL, "model": MODEL, "details": {"context_length": 40960},
     "capabilities": ["completion", "thinking"]},
    {"name": "small:latest", "model": "small:latest", "details": {"context_length": 8192}},
    {"name": "big:cloud", "model": "big:cloud", "remote_host": "https://ollama.com:443",
     "details": {"context_length": 262144}, "capabilities": ["completion"]},
    {"name": "embed:v1", "model": "embed:v1", "capabilities": ["embedding"]},
]}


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


class FakeOllama:
    """Stands in for requests.Session."""

    def __init__(self, fail=None, lines=None):
        self.fail, self.lines = fail, lines or REPLY
        self.headers, self.posts, self.gets, self.shows, self.responses = {}, [], [], [], []

    def show(self, model):
        if self.fail == "401":
            return Response(401, {"error": "unauthorized"})
        if model.startswith("retired"):
            return Response(410, {"error": f"{model} was retired on July 31, 2026. Try newer:cloud."})
        listed = {m["name"] for m in TAGS["models"]} | {m["name"].removesuffix(":latest") for m in TAGS["models"]}
        if model in listed or model.endswith(":cloud"):
            return Response(200, {"details": {}, "capabilities": ["completion"]})
        return Response(404, {"error": f"model '{model}' not found"})

    def get(self, url, timeout=None):
        path = "/api" + url.split("/api", 1)[1]
        self.gets.append(path)
        if self.fail == "network":
            raise requests.ConnectionError("fake: refused")
        if self.fail == "401":
            return Response(401, {"error": "unauthorized"})
        if path == "/api/tags":
            return Response(200, TAGS)
        raise AssertionError(f"unexpected GET {path}")

    def post(self, url, json=None, stream=False, timeout=None):
        path = "/api" + url.split("/api", 1)[1]
        if self.fail == "network":
            raise requests.ConnectionError("fake: refused")
        if path == "/api/show":
            self.shows.append(json["model"])
            return self.show(json["model"])
        assert path == "/api/chat", f"unexpected POST {path}"
        self.posts.append(json)
        if self.fail == "401":
            r = Response(401, {"error": "unauthorized", "signin_url": "https://ollama.com/connect?x"})
        elif self.fail == "404":
            r = Response(404, {"error": f"model '{json['model']}' not found"})
        elif self.fail == "html":
            r = Response(502, "<html>Bad gateway</html>")
        elif self.fail == "reset":
            r = Response(200, lines=self.lines, fail_after=3)
        else:
            r = Response(200, lines=self.lines)
        self.responses.append(r)
        return r


def ollama(fail=None, lines=None, **settings):
    c = OllamaConnector({"model": MODEL, "base_url": "http://localhost:11434", "api_key": "", **settings})
    fake = FakeOllama(fail, lines)
    fake.headers = c._http.headers
    c._http = fake
    return c, fake


class OllamaContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return ollama()[0]

    def failing_connector(self):
        return ollama("404")[0]


class Quirks(unittest.TestCase):
    MESSAGES = [{"role": "user", "content": "What is a gamma flip?"}]

    def test_reply_is_the_content_only(self):
        c, fake = ollama()
        self.assertEqual("".join(c.chat(self.MESSAGES)),
                         "The gamma flip is where net GEX changes sign — “per strike”.")
        sent = fake.posts[0]
        self.assertEqual((sent["model"], sent["messages"], sent["stream"]), (MODEL, self.MESSAGES, True))
        self.assertNotIn("think", sent, "some models refuse think: false")
        self.assertNotIn("Authorization", fake.headers, "no key for the app on this computer")
        self.assertTrue(fake.responses[0].closed)

    def test_a_context_that_fits_the_request(self):
        c, fake = ollama()
        list(c.chat(self.MESSAGES))
        self.assertEqual(fake.posts[0]["options"], {"num_ctx": MIN_CONTEXT})
        long = [{"role": "system", "content": "x" * 60_000}, *self.MESSAGES]
        list(c.chat(long))
        self.assertEqual(fake.posts[1]["options"], {"num_ctx": 32768}, "a power of two above ~24k")
        list(c.chat([{"role": "user", "content": "x" * 140_000}]))
        self.assertEqual(fake.posts[2]["options"], {"num_ctx": 40960}, "never past the model's own")
        self.assertEqual(fake.gets, ["/api/tags"], "the model list is kept a while")

    def test_too_long_for_the_model_fails_rather_than_losing_the_start(self):
        c, fake = ollama(model="small")
        with self.assertRaisesRegex(ConnectorError, "small reads at most 8,192 tokens .* untick some data"):
            list(c.chat([{"role": "user", "content": "x" * 40_000}]))
        self.assertEqual(fake.posts, [], "never sent")

    def test_a_model_ollama_doesnt_have(self):
        c, fake = ollama("404", model="nowhere:1b")
        with self.assertRaisesRegex(ConnectorError, r"\(404\): model 'nowhere:1b' not found: "
                                                    r"fetch it with `ollama pull nowhere:1b`"):
            list(c.chat(self.MESSAGES))
        self.assertEqual(fake.posts[0]["options"], {"num_ctx": MIN_CONTEXT})

    def test_backup_models_in_the_setting(self):
        c, fake = ollama(model=" a:1b, b:2b,\nc  a:1b")
        self.assertEqual((c.models, c.model), (("a:1b", "b:2b", "c"), "a:1b"))
        list(c.chat(self.MESSAGES, model="b:2b"))
        self.assertEqual(fake.posts[0]["model"], "b:2b")

    def test_settings_that_cant_work(self):
        with self.assertRaisesRegex(ValueError, "enter a model"):
            OllamaConnector({"model": " ", "base_url": ""})
        with self.assertRaisesRegex(ValueError, "must start with http"):
            OllamaConnector({"model": MODEL, "base_url": "localhost:11434"})
        with self.assertRaisesRegex(ValueError, "cloud needs an API key"):
            OllamaConnector({"model": MODEL, "base_url": CLOUD_BASE_URL})

    def test_the_address_is_forgiving(self):
        self.assertEqual(OllamaConnector({"model": MODEL, "base_url": " http://box:11434/api/ "})._base,
                         "http://box:11434")
        self.assertEqual(OllamaConnector({"model": MODEL, "base_url": ""})._base, "http://localhost:11434")

    def test_the_cloud_directly(self):
        c, fake = ollama(base_url=CLOUD_BASE_URL, api_key=" ol-made-up ", model="big")
        list(c.chat(self.MESSAGES))
        self.assertEqual(fake.headers["Authorization"], "Bearer ol-made-up")
        self.assertNotIn("options", fake.posts[0], "the cloud picks its own context")
        self.assertEqual(fake.gets, [], "nothing read before the question")

    def test_check(self):
        c, fake = ollama(model=f"{MODEL}, small, never-pulled:cloud")
        self.assertEqual(c.check(), f"Ollama answers; models {MODEL}, small, never-pulled:cloud")
        self.assertEqual(fake.shows, [MODEL, "small", "never-pulled:cloud"])
        self.assertEqual(fake.posts, [], "a test must not spend a request on the model")

    def test_check_names_missing_and_retired_models(self):
        c, _ = ollama(model=f"{MODEL}, gone:1b, retired-x:cloud")
        with self.assertRaises(ConnectorError) as e:
            c.check()
        self.assertIn("gone:1b: Ollama refused (404): model 'gone:1b' not found: fetch it with "
                      "`ollama pull gone:1b`", str(e.exception))
        self.assertIn("retired-x:cloud: Ollama refused (410): retired-x:cloud was retired on July 31, "
                      "2026. Try newer:cloud.", str(e.exception))
        self.assertNotIn(MODEL, str(e.exception))

    def test_check_when_signed_out(self):
        with self.assertRaisesRegex(ConnectorError, r"\(401\).*ollama signin"):
            ollama("401", model="x:cloud")[0].check()

    def test_check_when_ollama_isnt_running(self):
        with self.assertRaisesRegex(ConnectorError, "unreachable at http://localhost:11434: "
                                                    "nothing answers there; is the Ollama app running"):
            ollama("network")[0].check()

    def test_the_catalog_for_the_picker(self):
        c, _ = ollama()
        self.assertEqual([(m["id"], m["group"]) for m in c.model_catalog()],
                         [(MODEL, LOCAL_GROUP), ("small:latest", LOCAL_GROUP), ("big:cloud", CLOUD_GROUP)])
        self.assertTrue(all(m["free"] and m["prompt"] == m["completion"] == 0 for m in c.model_catalog()))
        c, _ = ollama(base_url=CLOUD_BASE_URL, api_key="k")
        self.assertEqual({m["group"] for m in c.model_catalog()}, {CLOUD_GROUP}, "everything there is cloud")

    def test_refusals_say_why(self):
        for fail, expect in (("401", r"\(401\): unauthorized: sign the Ollama app in \(`ollama signin`\)"),
                             ("html", r"\(502\): <html>Bad gateway"),
                             ("network", "is the Ollama app running")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(ollama(fail)[0].chat(self.MESSAGES))

    def test_an_error_after_the_reply_began(self):
        lines = [*ndjson({"content": "Half a"}, done=False), b'{"error": "model runner has unexpectedly stopped"}']
        got = []
        with self.assertRaisesRegex(ConnectorError, "unexpectedly stopped"):
            for piece in ollama(lines=lines)[0].chat(self.MESSAGES):
                got.append(piece)
        self.assertEqual(got, ["Half a"])

    def test_a_dropped_connection_mid_reply(self):
        with self.assertRaisesRegex(ConnectorError, "stopped answering"):
            list(ollama("reset")[0].chat(self.MESSAGES))

    def test_junk_in_the_stream(self):
        with self.assertRaisesRegex(ConnectorError, "isn't JSON"):
            list(ollama(lines=[b"{not json"])[0].chat(self.MESSAGES))

    def test_stream_without_done_still_ends(self):
        self.assertEqual("".join(ollama(lines=ndjson({"content": "ok"}, done=False))[0]
                                 .chat(self.MESSAGES)), "ok")

    def test_the_key_never_appears_in_an_error(self):
        for fail in ("401", "404", "network", "reset", "html"):
            try:
                list(ollama(fail, base_url=CLOUD_BASE_URL, api_key="ol-made-up")[0].chat(self.MESSAGES))
            except ConnectorError as e:
                self.assertNotIn("ol-made-up", str(e))


if __name__ == "__main__":
    unittest.main()
