"""OpenAI (connectors/openai.py) against a fake Responses API, plus its
quirks: instructions and input turns, store off, a refusal streamed instead
of text, failed and incomplete replies, and which listed models reach the
picker.

    python -m unittest discover -s tests -t .
"""

import json
import unittest

import requests

from connectors.base import ConnectorError
from connectors.openai import DEFAULT_MODEL, OpenAIConnector
from tests.contract import ConnectorContract
from tests.test_google_ai import Response

BASE = "https://fake.invalid/v1"


def sse(*events):
    """An event stream as the Responses API sends it."""
    lines = []
    for e in events:
        lines += [f"event: {e['type']}".encode(), b"data: " + json.dumps(e, ensure_ascii=False).encode("utf-8"), b""]
    return lines


def text(t):
    return {"type": "response.output_text.delta", "item_id": "msg_made_up", "output_index": 0,
            "content_index": 0, "delta": t}


CREATED = {"type": "response.created", "response": {"id": "resp_made_up", "status": "in_progress"}}
DONE = {"type": "response.completed", "response": {"id": "resp_made_up", "status": "completed"}}
REPLY = sse(CREATED, {"type": "response.reasoning_summary_text.delta", "delta": "Thinking"},
            text("The gamma flip is "), text("where net GEX changes sign — “per strike”."), DONE)
BAD_KEY = {"error": {"message": "Incorrect API key provided: sk-made***.", "type": "invalid_request_error",
                     "param": None, "code": "invalid_api_key"}}
IDS = [DEFAULT_MODEL, "gpt-6-luna", "gpt-6-luna-2026-09-01", "o4-made-up", "gpt-made-up-audio",
       "gpt-made-up-realtime", "gpt-image-made-up", "text-embedding-made-up", "omni-moderation-made-up",
       "whisper-1", "tts-made-up", "gpt-made-up-transcribe", "dall-e-3"]


class FakeOpenAI:
    """Stands in for requests.Session."""

    def __init__(self, fail=None, lines=None):
        self.fail, self.lines = fail, lines or REPLY
        self.headers, self.posts, self.gets, self.responses = {}, [], [], []

    def get(self, url, timeout=None):
        assert url == BASE + "/models", url
        self.gets.append(url)
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "401":
            return Response(401, BAD_KEY)
        return Response(200, {"object": "list", "data": [{"id": i, "object": "model", "owned_by": "openai"}
                                                         for i in IDS]})

    def post(self, url, json=None, stream=False, timeout=None):
        assert url == BASE + "/responses", url
        self.posts.append(json)
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "401":
            r = Response(401, BAD_KEY)
        elif self.fail == "429":
            r = Response(429, {"error": {"message": "You exceeded your current quota.", "code": "insufficient_quota"}})
        elif self.fail == "html":
            r = Response(502, "<html>Bad gateway</html>")
        elif self.fail == "reset":
            r = Response(200, lines=self.lines, fail_after=4)
        else:
            r = Response(200, lines=self.lines)
        self.responses.append(r)
        return r


def openai(fail=None, lines=None, **settings):
    c = OpenAIConnector({"api_key": "sk-made-up", "model": DEFAULT_MODEL, "base_url": BASE, **settings})
    fake = FakeOpenAI(fail, lines)
    fake.headers = c._http.headers
    c._http = fake
    return c, fake


class OpenAIContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return openai()[0]

    def failing_connector(self):
        return openai("401")[0]


class Quirks(unittest.TestCase):
    MESSAGES = [{"role": "system", "content": "Explain; never advise."},
                {"role": "user", "content": "What is a gamma flip?"},
                {"role": "assistant", "content": "Where net GEX changes sign."},
                {"role": "user", "content": "And the call wall?"}]

    def test_reply_is_the_text(self):
        c, fake = openai()
        self.assertEqual("".join(c.chat(self.MESSAGES)),
                         "The gamma flip is where net GEX changes sign — “per strike”.")
        body = fake.posts[0]
        self.assertEqual(body["instructions"], "Explain; never advise.")
        self.assertEqual([(t["role"], t["content"]) for t in body["input"]],
                         [("user", "What is a gamma flip?"), ("assistant", "Where net GEX changes sign."),
                          ("user", "And the call wall?")])
        self.assertIs(body["store"], False)
        self.assertEqual(body["model"], DEFAULT_MODEL)
        self.assertEqual(fake.headers["Authorization"], "Bearer sk-made-up")
        self.assertTrue(fake.responses[0].closed)

    def test_models_and_backups(self):
        c, fake = openai(model=" gpt-6-luna, o4-made-up,\ngpt-6-luna")
        self.assertEqual(c.models, ("gpt-6-luna", "o4-made-up"))
        list(c.chat(self.MESSAGES, model="o4-made-up"))
        self.assertEqual(fake.posts[0]["model"], "o4-made-up")
        self.assertEqual(OpenAIConnector({"api_key": "k", "model": ""}).model, DEFAULT_MODEL)

    def test_check_and_the_catalog(self):
        c, _ = openai(model=f"{DEFAULT_MODEL}, gpt-6-luna-2026-09-01")
        self.assertEqual(c.check(), f"key works; models {DEFAULT_MODEL}, gpt-6-luna-2026-09-01")
        c, _ = openai(model="gpt-gone")
        with self.assertRaisesRegex(ConnectorError, "no model called 'gpt-gone'"):
            c.check()
        c, fake = openai()
        self.assertEqual([m["id"] for m in c.model_catalog()], ["gpt-6-luna", DEFAULT_MODEL, "o4-made-up"])
        self.assertEqual(c.model_catalog()[0], {"id": "gpt-6-luna", "name": "gpt-6-luna", "free": False,
                                                "group": "OpenAI"})
        self.assertEqual(len(fake.gets), 1, "kept for a while, not read on every look")

    def test_no_key_no_connection(self):
        with self.assertRaisesRegex(ValueError, "key is empty"):
            OpenAIConnector({"api_key": ""})

    def test_refusals_say_why(self):
        for fail, expect in (("401", r"\(401\): Incorrect API key"),
                             ("429", r"\(429\): You exceeded your current quota"),
                             ("html", r"\(502\): <html>Bad gateway"),
                             ("network", "unreachable"),
                             ("reset", "stopped answering")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(openai(fail)[0].chat(self.MESSAGES))

    def test_declined_failed_and_cut_replies(self):
        refusal = {"type": "response.refusal.delta", "delta": "I can't help with that."}
        failed = {"type": "response.failed", "response": {"status": "failed",
                                                         "error": {"code": "server_error", "message": "Server broke"}}}
        filtered = {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "content_filter"}}}
        for lines, expect in ((sse(CREATED, refusal, DONE), "declined to answer: I can't help with that."),
                              (sse(CREATED, text("Half a"), failed), "OpenAI: Server broke"),
                              (sse(CREATED, text("Half a"), filtered), r"stopped the reply \(content_filter\)"),
                              (sse(CREATED, {"type": "error", "code": "rate_limit_exceeded", "message": "Slow down"}),
                               "OpenAI: Slow down"),
                              (sse(CREATED, DONE), "empty reply")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(openai(lines=lines)[0].chat(self.MESSAGES))
        cut = {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}}
        self.assertEqual("".join(openai(lines=sse(CREATED, text("All of it"), cut))[0].chat(self.MESSAGES)),
                         "All of it")


if __name__ == "__main__":
    unittest.main()
