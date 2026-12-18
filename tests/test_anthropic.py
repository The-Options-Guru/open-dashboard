"""Anthropic (connectors/anthropic.py) against a fake Claude API, plus its
quirks: the system field, thinking deltas, a refusal after a 200, the
server-side fallback and its retry when refused, and the model list's
paging and reply ceilings.

    python -m unittest discover -s tests -t .
"""

import json
import unittest

import requests

from connectors.anthropic import DEFAULT_MODEL, FALLBACK_BETA, MAX_TOKENS, AnthropicConnector
from connectors.base import ConnectorError
from tests.contract import ConnectorContract
from tests.test_google_ai import Response

BASE = "https://fake.invalid/v1"


def sse(*events):
    """An event stream as the Messages API sends it."""
    lines = []
    for e in events:
        lines += [f"event: {e['type']}".encode(), b"data: " + json.dumps(e, ensure_ascii=False).encode("utf-8"), b""]
    return lines


def text(t):
    return {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": t}}


START = {"type": "message_start", "message": {"id": "msg_made_up", "model": DEFAULT_MODEL, "content": []}}
STOP = [{"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"}]
REPLY = sse(START, {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Hmm"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "x"}},
            {"type": "ping"}, text("The gamma flip is "), text("where net GEX changes sign — “per strike”."), *STOP)
BAD_KEY = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}


class FakeClaude:
    """Stands in for requests.Session."""

    def __init__(self, fail=None, lines=None):
        self.fail, self.lines = fail, lines or REPLY
        self.headers, self.posts, self.gets, self.responses = {}, [], [], []

    def get(self, url, params=None, timeout=None):
        assert url == BASE + "/models", url
        self.gets.append(dict(params or {}))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "401":
            return Response(401, BAD_KEY)
        if not params.get("after_id"):
            return Response(200, {"data": [
                {"type": "model", "id": DEFAULT_MODEL, "display_name": "Claude Sonnet 5", "max_tokens": 128000},
                {"type": "model", "id": "claude-opus-5", "display_name": "Claude Opus 5", "max_tokens": 128000},
                {"type": "model", "id": "claude-made-up-haiku", "display_name": "Claude Made-up Haiku",
                 "max_tokens": 8192}], "has_more": True, "last_id": "claude-made-up-haiku"})
        return Response(200, {"data": [{"type": "model", "id": "claude-made-up-sonnet",
                                        "display_name": "Claude Made-up Sonnet"}],
                              "has_more": False, "last_id": "claude-made-up-sonnet"})

    def post(self, url, json=None, headers=None, stream=False, timeout=None):
        assert url == BASE + "/messages", url
        self.posts.append((json, dict(headers or {})))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "401":
            r = Response(401, BAD_KEY)
        elif self.fail == "529":
            r = Response(529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
        elif self.fail == "html":
            r = Response(502, "<html>Bad gateway</html>")
        elif self.fail == "reset":
            r = Response(200, lines=self.lines, fail_after=4)
        elif self.fail == "no-fallback" and "fallbacks" in json:
            r = Response(400, {"type": "error", "error": {"type": "invalid_request_error",
                                                          "message": "fallbacks: Extra inputs are not permitted"}})
        else:
            r = Response(200, lines=self.lines)
        self.responses.append(r)
        return r


def claude(fail=None, lines=None, **settings):
    c = AnthropicConnector({"api_key": "sk-ant-made-up", "model": DEFAULT_MODEL, "base_url": BASE, **settings})
    fake = FakeClaude(fail, lines)
    fake.headers = c._http.headers
    c._http = fake
    return c, fake


class AnthropicContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return claude()[0]

    def failing_connector(self):
        return claude("401")[0]


class Quirks(unittest.TestCase):
    MESSAGES = [{"role": "system", "content": "Explain; never advise."},
                {"role": "user", "content": "What is a gamma flip?"},
                {"role": "assistant", "content": "Where net GEX changes sign."},
                {"role": "user", "content": "And the call wall?"}]

    def test_reply_is_the_text_without_thinking(self):
        c, fake = claude()
        self.assertEqual("".join(c.chat(self.MESSAGES)),
                         "The gamma flip is where net GEX changes sign — “per strike”.")
        body, headers = fake.posts[0]
        self.assertEqual(body["system"], "Explain; never advise.")
        self.assertEqual([(t["role"], t["content"]) for t in body["messages"]],
                         [("user", "What is a gamma flip?"), ("assistant", "Where net GEX changes sign."),
                          ("user", "And the call wall?")])
        self.assertEqual(body["max_tokens"], MAX_TOKENS)
        self.assertNotIn("fallbacks", body, "only the models that decline fall back")
        self.assertEqual(headers, {})
        self.assertEqual(fake.headers["x-api-key"], "sk-ant-made-up")
        self.assertEqual(fake.headers["anthropic-version"], "2023-06-01")
        self.assertTrue(fake.responses[0].closed)

    def test_opus_falls_back_server_side(self):
        c, fake = claude(model="claude-opus-5")
        list(c.chat(self.MESSAGES))
        body, headers = fake.posts[0]
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(headers, {"anthropic-beta": FALLBACK_BETA})
        self.assertEqual(body["max_tokens"], MAX_TOKENS)
        c, fake = claude("no-fallback", model="claude-opus-5")
        self.assertTrue("".join(c.chat(self.MESSAGES)).startswith("The gamma flip"))
        self.assertEqual(len(fake.posts), 2, "asked again without the fallback")
        self.assertNotIn("fallbacks", fake.posts[1][0])
        self.assertEqual(fake.posts[1][1], {})

    def test_models_and_backups(self):
        c, fake = claude(model=" claude-made-up-sonnet, claude-made-up-haiku,\nclaude-made-up-sonnet")
        self.assertEqual(c.models, ("claude-made-up-sonnet", "claude-made-up-haiku"))
        list(c.chat(self.MESSAGES, model="claude-made-up-haiku"))
        self.assertEqual(fake.posts[0][0]["model"], "claude-made-up-haiku")
        self.assertEqual(fake.posts[0][0]["max_tokens"], 8192, "the model's own ceiling when it's lower")
        self.assertEqual(AnthropicConnector({"api_key": "k", "model": ""}).model, DEFAULT_MODEL)

    def test_check_and_the_catalog(self):
        c, fake = claude(model=f"{DEFAULT_MODEL}, claude-made-up-sonnet")
        self.assertEqual(c.check(), f"key works; models {DEFAULT_MODEL}, claude-made-up-sonnet")
        self.assertEqual([g.get("after_id") for g in fake.gets], [None, "claude-made-up-haiku"], "every page read")
        c, _ = claude(model="claude-gone")
        with self.assertRaisesRegex(ConnectorError, "no model called 'claude-gone'"):
            c.check()
        c, fake = claude()
        self.assertEqual(c.model_catalog(), [
            {"id": "claude-made-up-haiku", "name": "Claude Made-up Haiku", "free": False, "group": "Anthropic"},
            {"id": "claude-made-up-sonnet", "name": "Claude Made-up Sonnet", "free": False, "group": "Anthropic"},
            {"id": "claude-opus-5", "name": "Claude Opus 5", "free": False, "group": "Anthropic"},
            {"id": DEFAULT_MODEL, "name": "Claude Sonnet 5", "free": False, "group": "Anthropic"},
        ])
        c.model_catalog()
        list(c.chat(self.MESSAGES))
        self.assertEqual(len(fake.gets), 2, "kept for a while, not read on every look")

    def test_an_unreadable_model_list_still_lets_it_answer(self):
        c, fake = claude()
        fake.get = lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("fake: list down"))
        self.assertTrue("".join(c.chat(self.MESSAGES)))
        self.assertEqual(fake.posts[0][0]["max_tokens"], 16000)

    def test_no_key_no_connection(self):
        with self.assertRaisesRegex(ValueError, "key is empty"):
            AnthropicConnector({"api_key": ""})

    def test_refusals_say_why(self):
        for fail, expect in (("401", r"\(401\): invalid x-api-key"),
                             ("529", r"\(529\): Overloaded"),
                             ("html", r"\(502\): <html>Bad gateway"),
                             ("network", "unreachable"),
                             ("reset", "stopped answering")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(claude(fail)[0].chat(self.MESSAGES))

    def test_a_declined_or_broken_reply(self):
        refused = {"type": "message_delta", "delta": {"stop_reason": "refusal",
                                                      "stop_details": {"type": "refusal", "category": "cyber"}}}
        for lines, expect in ((sse(START, refused), r"declined to answer \(cyber\)"),
                              (sse(START, *STOP), "empty reply"),
                              (sse(START, text("Half a"), {"type": "error", "error": {
                                  "type": "overloaded_error", "message": "Overloaded"}}), "Anthropic: Overloaded")):
            with self.assertRaisesRegex(ConnectorError, expect):
                list(claude(lines=lines)[0].chat(self.MESSAGES))
        # A reply cut by its length limit is still a reply.
        cut = sse(START, text("All of it"), {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}})
        self.assertEqual("".join(claude(lines=cut)[0].chat(self.MESSAGES)), "All of it")


if __name__ == "__main__":
    unittest.main()
