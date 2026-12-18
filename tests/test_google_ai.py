"""Google AI Studio (connectors/google_ai.py) against a fake Gemini API, plus
its quirks: roles and the system instruction, thought parts, a reply stopped
by the safety filters, Gemma's refusal of a system instruction, and the
model list's paging and non-text models.

    python -m unittest discover -s tests -t .
"""

import json
import unittest

import requests

from connectors.base import ConnectorError
from connectors.google_ai import DEFAULT_MODEL, GoogleAIConnector
from tests.contract import ConnectorContract

BASE = "https://fake.invalid/v1beta"


def sse(*chunks):
    """An event stream as the Gemini API sends it with ?alt=sse."""
    lines = []
    for c in chunks:
        lines += [b"data: " + json.dumps(c, ensure_ascii=False).encode("utf-8"), b""]
    return lines


def part(text, thought=False, finish=None):
    p = {"text": text}
    if thought:
        p["thought"] = True
    cand = {"content": {"role": "model", "parts": [p]}, "index": 0}
    if finish:
        cand["finishReason"] = finish
    return {"candidates": [cand], "modelVersion": "made-up"}


REPLY = sse(part("Weighing the question", thought=True), part("The gamma flip is "),
            part("where net GEX changes sign — “per strike”.", finish="STOP"))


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

    def close(self):
        self.closed = True


BAD_KEY = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                     "status": "INVALID_ARGUMENT"}}


class FakeGemini:
    """Stands in for requests.Session."""

    def __init__(self, fail=None, lines=None):
        self.fail, self.lines = fail, lines or REPLY
        self.headers, self.posts, self.gets, self.responses = {}, [], [], []

    def get(self, url, params=None, timeout=None):
        assert url == BASE + "/models", url
        self.gets.append(dict(params or {}))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "400":
            return Response(400, BAD_KEY)
        text = ["generateContent", "countTokens"]
        if not params.get("pageToken"):
            return Response(200, {"models": [
                {"name": "models/gemini-made-up-flash", "displayName": "Gemini Made-up Flash", "supportedGenerationMethods": text},
                {"name": "models/gemini-made-up-pro", "displayName": "Gemini Made-up Pro", "supportedGenerationMethods": text},
                {"name": "models/text-embedding-made-up", "displayName": "Embedding", "supportedGenerationMethods": ["embedContent"]},
                {"name": "models/gemini-made-up-flash-image", "displayName": "Image", "supportedGenerationMethods": text},
                {"name": "models/gemini-made-up-tts", "displayName": "Speech", "supportedGenerationMethods": text},
            ], "nextPageToken": "page-2"})
        return Response(200, {"models": [
            {"name": "models/gemma-made-up-27b-it", "displayName": "Gemma Made-up 27B", "supportedGenerationMethods": text},
            {"name": f"models/{DEFAULT_MODEL}", "displayName": "Gemma 4 26B A4B IT", "supportedGenerationMethods": text}]})

    def post(self, url, json=None, stream=False, timeout=None):
        self.posts.append((url, json))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "400":
            r = Response(400, BAD_KEY)
        elif self.fail == "429":
            r = Response(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message":
                                         "You exceeded your current quota, please check your plan and billing details."}})
        elif self.fail == "listed":
            r = Response(503, [{"error": {"code": 503, "message": "The model is overloaded. Please try again later."}}])
        elif self.fail == "html":
            r = Response(502, "<html>Bad gateway</html>")
        elif self.fail == "reset":
            r = Response(200, lines=self.lines, fail_after=2)
        else:
            r = Response(200, lines=self.lines)
        self.responses.append(r)
        return r


def google(fail=None, lines=None, **settings):
    c = GoogleAIConnector({"api_key": "AIza-made-up", "model": DEFAULT_MODEL, "base_url": BASE, **settings})
    fake = FakeGemini(fail, lines)
    fake.headers = c._http.headers
    c._http = fake
    return c, fake


class GoogleAIContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return google()[0]

    def failing_connector(self):
        return google("400")[0]


class Quirks(unittest.TestCase):
    MESSAGES = [{"role": "system", "content": "Explain; never advise."},
                {"role": "user", "content": "What is a gamma flip?"},
                {"role": "assistant", "content": "Where net GEX changes sign."},
                {"role": "user", "content": "And the call wall?"}]

    def test_reply_is_the_text_without_thoughts(self):
        c, fake = google(model="gemini-made-up-flash")
        self.assertEqual("".join(c.chat(self.MESSAGES)),
                         "The gamma flip is where net GEX changes sign — “per strike”.")
        url, body = fake.posts[0]
        self.assertEqual(url, f"{BASE}/models/gemini-made-up-flash:streamGenerateContent?alt=sse")
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "Explain; never advise."}]})
        self.assertEqual([(t["role"], t["parts"][0]["text"]) for t in body["contents"]],
                         [("user", "What is a gamma flip?"), ("model", "Where net GEX changes sign."),
                          ("user", "And the call wall?")])
        self.assertNotIn("generationConfig", body, "older models refuse a thinkingConfig")
        self.assertEqual(fake.headers["x-goog-api-key"], "AIza-made-up")
        self.assertNotIn("key=", url, "the key never goes in the address")
        self.assertTrue(fake.responses[0].closed)

    def test_gemma_gets_the_system_text_in_the_first_question(self):
        c, fake = google()   # the default is a Gemma
        list(c.chat(self.MESSAGES))
        body = fake.posts[0][1]
        self.assertNotIn("systemInstruction", body)
        self.assertEqual(body["contents"][0]["parts"][0]["text"], "Explain; never advise.\n\nWhat is a gamma flip?")

    def test_models_and_backups(self):
        c, fake = google(model=" models/gemini-made-up-pro, gemma-made-up-27b-it,\ngemini-made-up-pro")
        self.assertEqual(c.models, ("gemini-made-up-pro", "gemma-made-up-27b-it"))
        list(c.chat(self.MESSAGES, model="gemma-made-up-27b-it"))
        self.assertIn("/models/gemma-made-up-27b-it:", fake.posts[0][0])
        self.assertEqual(GoogleAIConnector({"api_key": "k", "model": ""}).model, DEFAULT_MODEL)

    def test_check_and_the_catalog(self):
        c, fake = google(model=f"{DEFAULT_MODEL}, gemma-made-up-27b-it")
        self.assertEqual(c.check(), f"key works; models {DEFAULT_MODEL}, gemma-made-up-27b-it")
        self.assertEqual([g.get("pageToken") for g in fake.gets], ["", "page-2"], "every page read")
        c, _ = google(model="gemini-gone")
        with self.assertRaisesRegex(ConnectorError, "no model called 'gemini-gone'"):
            c.check()
        c, _ = google(model="gemini-pro-latest")
        self.assertEqual(c.check(), "key works; model gemini-pro-latest", "an alias may not be listed")
        c, fake = google()
        self.assertEqual(c.model_catalog(), [
            {"id": "gemini-made-up-flash", "name": "Gemini Made-up Flash", "free": False, "group": "Google AI Studio"},
            {"id": "gemini-made-up-pro", "name": "Gemini Made-up Pro", "free": False, "group": "Google AI Studio"},
            {"id": DEFAULT_MODEL, "name": "Gemma 4 26B A4B IT", "free": False, "group": "Google AI Studio"},
            {"id": "gemma-made-up-27b-it", "name": "Gemma Made-up 27B", "free": False, "group": "Google AI Studio"},
        ])   # no embedding, image or speech model
        c.model_catalog()
        self.assertEqual(len(fake.gets), 2, "kept for a while, not read on every look")

    def test_no_key_no_connection(self):
        with self.assertRaisesRegex(ValueError, "key is empty"):
            GoogleAIConnector({"api_key": ""})

    def test_refusals_say_why(self):
        for fail, expect in (("400", r"\(400\): API key not valid"),
                             ("429", r"\(429\): You exceeded your current quota"),
                             ("listed", r"\(503\): The model is overloaded"),
                             ("html", r"\(502\): <html>Bad gateway"),
                             ("network", "unreachable"),
                             ("reset", "stopped answering")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(google(fail)[0].chat(self.MESSAGES))

    def test_a_reply_stopped_by_the_filters(self):
        for lines, expect in ((sse(part("Half a", finish="SAFETY")), r"safety filters \(SAFETY\)"),
                              (sse({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}),
                               r"question was refused \(PROHIBITED_CONTENT\)"),
                              (sse({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}),
                               "empty reply"),
                              (sse(part("Half a"), {"error": {"code": 500, "message": "Internal error"}}),
                               "Internal error")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(google(lines=lines)[0].chat(self.MESSAGES))
        # A reply cut by its length limit is still a reply.
        self.assertEqual("".join(google(lines=sse(part("All of it", finish="MAX_TOKENS")))[0].chat(self.MESSAGES)),
                         "All of it")


if __name__ == "__main__":
    unittest.main()
