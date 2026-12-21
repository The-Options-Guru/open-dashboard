"""Free or premium (server/license.py) and the signature check under it
(core/ed25519.py). Keys made up here; nothing touches the real credential
store.

    python -m unittest discover -s tests -t .
"""

import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import ed25519
from server.license import (REFUSED_RETRY_S, ROLE_CHECKS_FROM, SIGNIN_TIMEOUT_S, License, machine_id,
                            make_router, make_token, read_token, released_at)

NOW = 1_900_000_000            # 2030-03-17 17:46:40 UTC
RELEASED = "2030-03-17"        # the day NOW falls on
RELEASED_AT = 1_899_936_000    # that day's start, UTC
SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)
OTHER = ed25519.public_key(bytes(range(1, 33)))
PC = "a" * 32
SERVICE = "https://unlock.example.com"
BEFORE_CHECKS = NOW + 365 * 86400   # role checks begin after NOW: tokens work as before 0.8.92
DAY = 86400


def claims(**over):
    return {"v": 1, "tier": "premium", "sub": "123", "iat": NOW - 60, "mid": PC, **over}


class Ed25519(unittest.TestCase):
    def test_rfc_8032_test_1(self):
        secret = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555f"
                            "b8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertEqual(ed25519.public_key(secret), public)
        self.assertEqual(ed25519.sign(secret, b""), sig)
        self.assertTrue(ed25519.verify(public, b"", sig))

    def test_anything_changed_fails(self):
        sig = ed25519.sign(SECRET, b"message")
        self.assertTrue(ed25519.verify(PUBLIC, b"message", sig))
        self.assertFalse(ed25519.verify(PUBLIC, b"messagE", sig))
        self.assertFalse(ed25519.verify(OTHER, b"message", sig))
        self.assertFalse(ed25519.verify(PUBLIC, b"message", sig[:-1] + bytes([sig[-1] ^ 1])))
        self.assertFalse(ed25519.verify(PUBLIC, b"message", sig[:63]))


class Tokens(unittest.TestCase):
    def test_a_good_token_reads(self):
        self.assertEqual(read_token(make_token(SECRET, claims()), PUBLIC, NOW)["sub"], "123")

    def test_bad_tokens_read_as_none(self):
        good = make_token(SECRET, claims())
        body, sig = good.split(".")
        forged = make_token(SECRET, claims())[:-2] + "AA"
        for name, token, key in [
            ("no key yet", good, None),
            ("another key", good, OTHER),
            ("not premium", make_token(SECRET, claims(tier="free")), PUBLIC),
            ("unknown version", make_token(SECRET, claims(v=2)), PUBLIC),
            ("issued in the future", make_token(SECRET, claims(iat=NOW + 3600)), PUBLIC),
            ("no machine", make_token(SECRET, {"v": 1, "tier": "premium", "sub": "123", "iat": NOW}), PUBLIC),
            ("member not a string", make_token(SECRET, claims(sub=123)), PUBLIC),
            ("iat not a time", make_token(SECRET, claims(iat=True)), PUBLIC),
            ("exp not a time", make_token(SECRET, claims(exp="soon")), PUBLIC),
            ("payload swapped", make_token(SECRET, claims(sub="999")).split(".")[0] + "." + sig, PUBLIC),
            ("signature altered", forged, PUBLIC),
            ("not a token", "garbage", PUBLIC),
            ("not base64", "!!!.???", PUBLIC),
        ]:
            self.assertIsNone(read_token(token, key, NOW), name)

    def test_a_token_never_expires(self):
        self.assertIsNotNone(read_token(make_token(SECRET, claims()), PUBLIC, NOW + 10 * 365 * 86400))

    def test_a_little_clock_skew_is_allowed(self):
        self.assertIsNotNone(read_token(make_token(SECRET, claims(iat=NOW + 120)), PUBLIC, NOW))


class FakeSecrets:
    def __init__(self, token=None, broken=False):
        self.store = {} if token is None else {("license", "token"): token}
        self.broken = broken

    def get(self, cid, key):
        if self.broken:
            raise RuntimeError("no credential store")
        return self.store.get((cid, key))

    def set(self, cid, key, value):
        self.store[(cid, key)] = value

    def delete(self, cid, key):
        self.store.pop((cid, key), None)


def lic(settings=None, frozen=True, token=None, secrets=None, now=NOW, machine=PC,
        released=RELEASED, service=SERVICE, post=None, checks_from=BEFORE_CHECKS):
    clock = now if callable(now) else (lambda: now)
    return License(settings or {}, secrets or FakeSecrets(token), PUBLIC, frozen, clock,
                   machine, released, service, post, checks_from)


class Licenses(unittest.TestCase):
    def test_released_at_is_the_start_of_that_day(self):
        self.assertEqual(released_at(RELEASED), RELEASED_AT)
        released_at()   # core/version.py's own date reads

    def test_a_source_copy_signs_in_like_any_other(self):
        # No developer bypass: the chat's service takes only a token it signed.
        self.assertEqual(lic(frozen=False).status()["tier"], "free")
        self.assertFalse(lic(frozen=False).premium)

    def test_the_installed_app_ignores_settings(self):
        self.assertEqual(lic({"license": {"preview": "premium"}}).status(),
                         {"tier": "free", "source": "none", "signIn": True})

    def test_a_valid_token_makes_it_premium_until_the_role_checks(self):
        token = make_token(SECRET, claims())
        self.assertEqual(lic(token=token).status(), {"tier": "premium", "source": "license", "since": NOW - 60,
                                                     "until": None, "checks": False, "supporter": False})
        self.assertTrue(lic(token=token, now=BEFORE_CHECKS - 1).premium)

    def test_only_a_token_marked_supporter_says_so(self):
        # A Patreon role (the service's ROLE_IDS) hides the support strip; signing in alone doesn't.
        def supporter(**kw):
            return lic(token=make_token(SECRET, claims(**kw))).status()["supporter"]
        self.assertTrue(supporter(supporter=True))
        self.assertFalse(supporter(supporter=False))
        self.assertFalse(supporter(supporter="yes"))
        self.assertFalse(supporter())

    def test_a_token_unlocks_only_its_own_pc(self):
        license = lic(token=make_token(SECRET, claims()), machine="b" * 32)
        self.assertEqual(license.status()["source"], "other_pc")
        self.assertFalse(license.premium)
        self.assertEqual(lic(token=make_token(SECRET, claims()), machine="").status()["source"], "other_pc")

    def test_a_token_unlocks_versions_released_by_the_day_it_was_issued(self):
        token = make_token(SECRET, claims(iat=RELEASED_AT + 3600))   # the morning it came out
        self.assertTrue(lic(token=token, released=RELEASED).premium)
        self.assertTrue(lic(token=token, released="2030-03-01").premium)    # an older version
        newer = lic(token=token, released="2030-03-18")                     # out the next day
        self.assertEqual(newer.status(), {"tier": "free", "source": "newer_version", "signIn": True})

    def test_a_bad_token_reads_invalid(self):
        self.assertEqual(lic(token="garbage").status()["source"], "invalid")

    def test_no_credential_store_means_free(self):
        self.assertFalse(lic(secrets=FakeSecrets(broken=True)).premium)

    def test_no_service_or_machine_means_no_signing_in(self):
        self.assertFalse(lic(service="").status()["signIn"])
        self.assertFalse(lic(machine="").status()["signIn"])
        with self.assertRaises(ValueError):
            lic(service="").start_signin("http://127.0.0.1:8787/api/license/callback")


class FakeService:
    """The license service's /renew: answers `token` or `error`."""

    def __init__(self, token=None, error=None, down=False):
        self.token, self.error, self.down, self.calls = token, error, down, []

    def __call__(self, url, json, timeout):
        self.calls.append((url, json))
        if self.down:
            raise OSError("offline")
        body = {"token": self.token} if self.token else {"error": self.error}
        return type("Res", (), {"status_code": 200 if self.token else 403, "json": lambda _: body})()


class RoleChecks(unittest.TestCase):
    """From ROLE_CHECKS_FROM, a token unlocks until its `exp`, and renewing
    keeps it current."""

    def test_checks_begin_on_new_years_day_in_new_york(self):
        self.assertEqual(ROLE_CHECKS_FROM, 1_798_779_600)   # 2027-01-01 05:00 UTC

    def test_before_the_checks_exp_doesnt_matter(self):
        token = make_token(SECRET, claims(exp=NOW - DAY))
        self.assertTrue(lic(token=token).premium)

    def test_from_then_a_token_unlocks_until_its_exp(self):
        token = make_token(SECRET, claims(exp=NOW + DAY))
        self.assertTrue(lic(token=token, checks_from=NOW).premium)
        self.assertEqual(lic(token=token, checks_from=NOW).status()["until"], NOW + DAY)
        self.assertEqual(lic(token=token, checks_from=NOW, now=NOW + 2 * DAY).status()["source"], "expired")

    def test_an_old_token_without_exp_stops_when_the_checks_begin(self):
        token = make_token(SECRET, claims())
        self.assertTrue(lic(token=token, checks_from=NOW + 1).premium)
        self.assertEqual(lic(token=token, checks_from=NOW).status()["source"], "expired")

    def test_renewing_is_due_without_exp_near_it_or_for_a_newer_version(self):
        def due(token, **kw):
            return lic(token=make_token(SECRET, token), **kw).renew_due()
        self.assertTrue(due(claims()))
        self.assertFalse(due(claims(exp=NOW + 10 * DAY, supporter=False)))
        self.assertTrue(due(claims(exp=NOW + 6 * DAY, supporter=True)))
        self.assertTrue(due(claims(exp=NOW + 10 * DAY)))   # from before tokens said `supporter`
        self.assertTrue(due(claims(exp=NOW - DAY), checks_from=NOW))
        self.assertTrue(due(claims(exp=NOW + 10 * DAY), released="2030-03-18"))
        self.assertFalse(due(claims(), machine="b" * 32))   # another PC's
        self.assertFalse(lic(token="garbage").renew_due())
        self.assertFalse(lic().renew_due())
        self.assertFalse(due(claims(), service=""))

    def test_a_renewed_token_is_kept(self):
        secrets = FakeSecrets(make_token(SECRET, claims()))
        fresh = make_token(SECRET, claims(iat=NOW, exp=NOW + 14 * DAY, supporter=True))
        service = FakeService(token=fresh)
        license = lic(secrets=secrets, post=service, checks_from=NOW)
        changed = []
        license.on_change(lambda: changed.append(1))
        self.assertFalse(license.premium)
        self.assertEqual(license.renew(), "")
        self.assertEqual(service.calls[0][0], SERVICE + "/renew")
        self.assertEqual(secrets.store[("license", "token")], fresh)
        self.assertTrue(license.premium)
        self.assertEqual(changed, [1])          # the recorders restart
        self.assertFalse(license.renew_due())

    def test_a_no_runs_the_token_out_and_waits_before_asking_again(self):
        now = [NOW]
        old = make_token(SECRET, claims(exp=NOW + DAY))
        license = lic(token=old, post=FakeService(error="not_member"), checks_from=NOW, now=lambda: now[0])
        self.assertEqual(license.renew(), "not_member")
        self.assertTrue(license.premium)               # until its exp
        self.assertFalse(license.renew_due())
        now[0] += REFUSED_RETRY_S
        self.assertTrue(license.renew_due())
        now[0] = NOW + 2 * DAY
        self.assertEqual(license.status()["source"], "not_member")
        self.assertEqual(license.token, old)

    def test_offline_or_a_bad_answer_changes_nothing(self):
        token = make_token(SECRET, claims())
        for service, why in [(FakeService(down=True), "unreachable"),
                             (FakeService(error="discord"), "discord"),
                             (FakeService(token="garbage"), "invalid"),
                             (FakeService(token=make_token(SECRET, claims(mid="b" * 32))), "other_pc")]:
            secrets = FakeSecrets(token)
            license = lic(secrets=secrets, post=service)
            self.assertEqual(license.renew(), why)
            self.assertEqual(secrets.store[("license", "token")], token)
            self.assertTrue(license.renew_due())


class SigningIn(unittest.TestCase):
    CALLBACK = "http://127.0.0.1:8787/api/license/callback"

    def start(self, license):
        url = urlsplit(license.start_signin(self.CALLBACK))
        self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", SERVICE + "/login")
        return parse_qs(url.query)

    def test_the_service_gets_the_pc_state_and_return_address(self):
        q = self.start(lic())
        self.assertEqual((q["mid"], q["return"]), ([PC], [self.CALLBACK]))
        self.assertTrue(q["state"][0] and q["v"][0])

    def test_a_good_token_with_its_state_is_kept(self):
        secrets = FakeSecrets()
        license = lic(secrets=secrets)
        state = self.start(license)["state"][0]
        token = make_token(SECRET, claims(iat=NOW))
        self.assertEqual(license.finish_signin(state, token), "")
        self.assertTrue(license.premium)
        self.assertEqual(secrets.store, {("license", "token"): token})
        self.assertNotEqual(license.finish_signin(state, token), "")   # each state once
        license.clear()
        self.assertEqual((license.premium, secrets.store), (False, {}))

    def test_nothing_is_kept_without_its_state_or_a_good_token(self):
        secrets = FakeSecrets()
        license = lic(secrets=secrets)
        state = self.start(license)["state"][0]
        good = make_token(SECRET, claims(iat=NOW))
        self.assertIn("wasn't started here", license.finish_signin("made-up", good))
        self.assertIn("another computer", license.finish_signin(state, make_token(SECRET, claims(mid="b" * 32))))
        self.assertIn("isn't valid", license.finish_signin(state, "garbage"))
        self.assertIn("sent nothing", license.finish_signin(state, ""))
        self.assertEqual(secrets.store, {})

    def test_a_sign_in_left_too_long_is_refused(self):
        now = [NOW]
        license = lic(now=lambda: now[0])
        state = self.start(license)["state"][0]
        now[0] += SIGNIN_TIMEOUT_S
        self.assertIn("took too long", license.finish_signin(state, make_token(SECRET, claims(iat=NOW))))


class Routes(unittest.TestCase):
    def setUp(self):
        self.secrets = FakeSecrets()
        app = FastAPI()
        app.include_router(make_router(lic(secrets=self.secrets)))
        self.client = TestClient(app, base_url="http://127.0.0.1:8787")

    def test_signing_in_round_trip(self):
        self.assertEqual(self.client.get("/api/license").json()["tier"], "free")
        url = self.client.post("/api/license/signin").json()["url"]
        q = parse_qs(urlsplit(url).query)
        self.assertEqual(q["return"], ["http://127.0.0.1:8787/api/license/callback"])
        res = self.client.get("/api/license/callback",
                              params={"state": q["state"][0], "token": make_token(SECRET, claims(iat=NOW))})
        self.assertEqual(res.status_code, 200)
        self.assertIn("Signed in", res.text)
        self.assertEqual(self.client.get("/api/license").json()["tier"], "premium")
        self.assertEqual(self.client.post("/api/license/signout").json()["tier"], "free")
        self.assertEqual(self.secrets.store, {})

    def test_a_store_that_wont_save_the_unlock_still_unlocks_for_now(self):
        # Cancel on the Mac's Keychain prompt gave "Internal Server Error" (rental, 2026-11-15).
        url = self.client.post("/api/license/signin").json()["url"]
        state = parse_qs(urlsplit(url).query)["state"][0]
        with mock.patch.object(self.secrets, "set", side_effect=RuntimeError("cancelled")), \
                self.assertLogs("open-dashboard", "WARNING"):
            res = self.client.get("/api/license/callback",
                                  params={"state": state, "token": make_token(SECRET, claims(iat=NOW))})
        self.assertEqual(res.status_code, 200)
        self.assertIn("Signed in for now", res.text)
        self.assertEqual(self.client.get("/api/license").json()["tier"], "premium")
        self.assertEqual(self.secrets.store, {})

    def test_the_service_can_say_no(self):
        res = self.client.get("/api/license/callback", params={"error": "not_member"})
        self.assertEqual(res.status_code, 403)
        self.assertIn("member role", res.text)
        self.assertEqual(self.secrets.store, {})

    def test_nothing_from_the_address_reaches_the_page_as_markup(self):
        res = self.client.get("/api/license/callback", params={"error": "<script>"})
        self.assertNotIn("<script>", res.text)


class Machine(unittest.TestCase):
    def test_this_pc_has_a_steady_hashed_id(self):
        mid = machine_id()
        if mid is None:
            self.skipTest("no machine id on this system")
        self.assertRegex(mid, r"^[0-9a-f]{32}$")
        self.assertEqual(mid, machine_id())


if __name__ == "__main__":
    unittest.main()
