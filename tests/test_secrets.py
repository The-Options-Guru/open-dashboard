"""The credential store itself (connectors/saved.py Secrets), against a fake
keyring backend that behaves like Windows Credential Manager: saving over a
key keeps the old value as a second credential, "<user>@<service>".

    python -m unittest discover -s tests -t .
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import keyring
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError, PasswordSetError

from connectors import mac_keychain, saved
from connectors.saved import SERVICE, SOURCE_SERVICE, Secrets, adopt_keys


def on(test, platform):
    """Run `test` by `platform`'s rules whatever it runs on: on a Mac the
    real path would write to the Keychain of whoever runs the tests."""
    patch = mock.patch.object(sys, "platform", platform)
    patch.start()
    test.addCleanup(patch.stop)


class WinVaultLike(KeyringBackend):
    """keyring's WinVaultKeyring rules, in a dict: {target: (user, password)}."""
    priority = 1

    def __init__(self):
        super().__init__()
        self.store: dict[str, tuple[str, str]] = {}
        self.fail_next_set = False

    def get_password(self, service, username):
        for target in (service, f"{username}@{service}"):
            if target in self.store and self.store[target][0] == username:
                return self.store[target][1]
        return None

    def set_password(self, service, username, password):
        if self.fail_next_set:
            self.fail_next_set = False
            raise PasswordSetError("fake: the store refused")
        if service in self.store:
            old_user, old_password = self.store[service]
            self.store[f"{old_user}@{service}"] = (old_user, old_password)
        self.store[service] = (username, password)

    def delete_password(self, service, username):
        found = False
        for target in (service, f"{username}@{service}"):
            if target in self.store and self.store[target][0] == username:
                del self.store[target]
                found = True
        if not found:
            raise PasswordDeleteError("fake: not there")


class OneCopyPerKey(unittest.TestCase):
    def setUp(self):
        on(self, "win32")
        self.backend = WinVaultLike()
        previous = keyring.get_keyring()
        keyring.set_keyring(self.backend)
        self.addCleanup(keyring.set_keyring, previous)
        self.secrets = Secrets(SERVICE)   # the installed app's names

    def test_the_fake_keeps_old_copies_as_windows_does(self):
        # The behaviour being guarded against, seen on this machine 2026-10-11.
        keyring.set_password("svc", "token", "first")
        keyring.set_password("svc", "token", "second")
        self.assertEqual(sorted(self.backend.store), ["svc", "token@svc"])

    def test_saving_over_a_key_leaves_only_the_new_one(self):
        self.secrets.set("tradier", "token", "first-made-up")
        self.secrets.set("tradier", "token", "second-made-up")
        self.assertEqual(self.backend.store, {"OpenDashboard/tradier/token": ("token", "second-made-up")})
        self.assertEqual(self.secrets.get("tradier", "token"), "second-made-up")

    def test_an_old_copy_already_there_is_cleared_on_the_next_save(self):
        keyring.set_password("OpenDashboard/tradier/token", "token", "older")
        keyring.set_password("OpenDashboard/tradier/token", "token", "current")
        self.secrets.set("tradier", "token", "current")
        self.assertEqual(list(self.backend.store), ["OpenDashboard/tradier/token"])

    def test_a_failed_save_puts_the_old_key_back(self):
        self.secrets.set("tradier", "token", "working-made-up")
        self.backend.fail_next_set = True
        with self.assertRaises(PasswordSetError):
            self.secrets.set("tradier", "token", "new-made-up")
        self.assertEqual(self.secrets.get("tradier", "token"), "working-made-up")
        self.assertEqual(list(self.backend.store), ["OpenDashboard/tradier/token"])

    def test_a_first_save_that_fails_leaves_nothing(self):
        self.backend.fail_next_set = True
        with self.assertRaises(PasswordSetError):
            self.secrets.set("tradier", "token", "new-made-up")
        self.assertEqual(self.backend.store, {})

    def test_delete_removes_every_copy_and_tolerates_none(self):
        keyring.set_password("OpenDashboard/tradier/token", "token", "older")
        keyring.set_password("OpenDashboard/tradier/token", "token", "current")
        self.secrets.delete("tradier", "token")
        self.assertEqual(self.backend.store, {})
        self.secrets.delete("tradier", "token")   # already gone: no error

    def test_connections_keep_their_own_keys(self):
        self.secrets.set("tradier", "token", "a-made-up")
        self.secrets.set("tradier2", "token", "b-made-up")
        self.secrets.set("tradier", "token", "c-made-up")
        self.assertEqual(self.secrets.get("tradier2", "token"), "b-made-up")
        self.assertEqual(len(self.backend.store), 2)


class SourceCopyNames(unittest.TestCase):
    """A source copy and the installed app keep their keys apart."""

    def setUp(self):
        on(self, "win32")
        self.backend = WinVaultLike()
        previous = keyring.get_keyring()
        keyring.set_keyring(self.backend)
        self.addCleanup(keyring.set_keyring, previous)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "connections.json"
        self.path.write_text(json.dumps({"connections": [
            {"id": "tradier", "connector": "tradier", "values": {}},
            {"id": "schwab", "connector": "schwab", "values": {}},
            {"id": "someday", "connector": "a_connector_from_a_later_version", "values": {}}],
            "capabilities": {}}), encoding="utf-8")
        self.installed, self.source = Secrets(SERVICE), Secrets(SOURCE_SERVICE)

    def test_each_copy_has_its_own_names(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(Secrets().service, "OpenDashboard")
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertEqual(Secrets().service, "OpenDashboard-source")
        self.installed.set("tradier", "token", "installed-made-up")
        self.source.set("tradier", "token", "source-made-up")
        self.source.delete("tradier", "token")
        self.assertEqual(self.installed.get("tradier", "token"), "installed-made-up",
                         "removing a key in the source copy leaves the installed app's")
        self.assertEqual(list(self.backend.store), ["OpenDashboard/tradier/token"])

    def test_a_source_copy_starts_from_the_installed_keys(self):
        self.installed.set("tradier", "token", "installed-made-up")
        self.installed.set("schwab", "app_key", "key-made-up")
        self.installed.set("schwab", "login", "login-made-up")   # a login field
        self.installed.set("elsewhere", "token", "not-this-copys")
        self.source.set("schwab", "app_key", "the-source-copys-own")
        self.assertEqual(adopt_keys(self.path, self.source, self.installed), 2)
        self.assertEqual(self.source.get("tradier", "token"), "installed-made-up")
        self.assertEqual(self.source.get("schwab", "login"), "login-made-up")
        self.assertEqual(self.source.get("schwab", "app_key"), "the-source-copys-own", "its own key stays")
        self.assertIsNone(self.source.get("elsewhere", "token"), "only its own connections")
        self.assertEqual(self.installed.get("tradier", "token"), "installed-made-up", "copied, not moved")
        self.assertEqual(adopt_keys(self.path, self.source, self.installed), 0, "once is enough")

    def test_nothing_to_adopt(self):
        self.installed.set("tradier", "token", "installed-made-up")
        self.assertEqual(adopt_keys(self.path, self.installed, Secrets(SERVICE)), 0, "the installed app itself")
        self.path.unlink()
        self.assertEqual(adopt_keys(self.path, self.source, self.installed), 0, "never saved from the page")


REAL_RUN = mac_keychain._run


class FakeSecurity:
    """Apple's `security` tool, in a dict: {(service, account): value}."""

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}
        self.refuse = False

    def __call__(self, args):
        command, rest = args[0], args[1:]
        opts = {rest[i]: rest[i + 1] for i in range(len(rest) - 1) if rest[i] in ("-s", "-a")}
        item = (opts["-s"], opts["-a"])
        if self.refuse:
            return subprocess.CompletedProcess(args, 36, "", "User interaction is not allowed.")
        if command == "add-generic-password":
            assert "-U" in rest
            self.items[item] = rest[rest.index("-w") + 1]
            return subprocess.CompletedProcess(args, 0, "", "")
        if item not in self.items:
            return subprocess.CompletedProcess(args, 44, "", "The specified item could not be found in the keychain.")
        if command == "find-generic-password":
            value = self.items[item]
            # As the tool does: plain printable ASCII as it is, the rest as hex.
            out = value if all(" " <= c <= "~" for c in value) else value.encode("utf-8").hex()
            return subprocess.CompletedProcess(args, 0, out + "\n", "")
        if command == "delete-generic-password":
            del self.items[item]
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(command)


class MacKeys(unittest.TestCase):
    """On a Mac the keys go through `security`, and a key an older build
    saved through keyring (here the fake backend) is moved over once."""

    def setUp(self):
        on(self, "darwin")
        self.tool = FakeSecurity()
        patch = mock.patch.object(mac_keychain, "_run", self.tool)
        patch.start()
        self.addCleanup(patch.stop)
        self.older = WinVaultLike()   # stands in for the Keychain through keyring
        previous = keyring.get_keyring()
        keyring.set_keyring(self.older)
        self.addCleanup(keyring.set_keyring, previous)
        self.secrets = Secrets(SERVICE)
        self.item = ("OpenDashboard/tradier/token", mac_keychain.ACCOUNT)
        saved._REFUSED.clear()
        self.addCleanup(saved._REFUSED.clear)
        mac_keychain._gave_up = False
        self.addCleanup(setattr, mac_keychain, "_gave_up", False)

    def test_save_read_replace_remove(self):
        self.assertIsNone(self.secrets.get("tradier", "token"))
        self.secrets.set("tradier", "token", "first-made-up")
        self.secrets.set("tradier", "token", "second-made-up")
        self.assertEqual(self.tool.items, {self.item: "second-made-up"})
        self.assertEqual(self.secrets.get("tradier", "token"), "second-made-up")
        self.assertEqual(self.older.store, {}, "nothing goes through keyring")
        self.secrets.delete("tradier", "token")
        self.assertEqual(self.tool.items, {})
        self.secrets.delete("tradier", "token")   # already gone: no error

    def test_values_come_back_as_saved(self):
        login = '{"issued": 100, "refresh": "a b\\"c"}'
        for value in ("abc123DEF", "deadbeef", login, " padded ", "b64:looks-encoded", "clé-é\n2", "x" * 5000):
            self.secrets.set("schwab", "login", value)
            self.assertEqual(self.secrets.get("schwab", "login"), value)
        self.secrets.set("tradier", "token", "abc123DEF")
        self.assertEqual(self.tool.items[self.item], "abc123DEF", "an ordinary key is stored as it is")

    def test_an_older_builds_key_is_moved_over_once(self):
        keyring.set_password("OpenDashboard/tradier/token", "token", "older-made-up")
        with self.assertLogs("open-dashboard", "INFO"):
            self.assertEqual(self.secrets.get("tradier", "token"), "older-made-up")
        self.assertEqual(self.tool.items, {self.item: "older-made-up"})
        self.assertEqual(self.older.store, {}, "the older item is gone")
        with mock.patch("keyring.get_password", side_effect=AssertionError("asked again")):
            self.assertEqual(self.secrets.get("tradier", "token"), "older-made-up")

    def test_a_denied_older_key_reads_as_missing_and_stays(self):
        from keyring.errors import KeyringLocked
        keyring.set_password("OpenDashboard/tradier/token", "token", "older-made-up")
        with mock.patch("keyring.get_password", side_effect=KeyringLocked("denied")), \
                self.assertLogs("open-dashboard", "WARNING"):
            self.assertIsNone(self.secrets.get("tradier", "token"))
        self.assertEqual(self.tool.items, {})
        self.assertEqual(len(self.older.store), 1, "still there for the next start")
        # Not asked again in this run (on the rental each read prompted).
        with mock.patch("keyring.get_password", side_effect=AssertionError("asked again")):
            self.assertIsNone(self.secrets.get("tradier", "token"))
        # Typed in again: saved, and read from the new item.
        self.secrets.set("tradier", "token", "typed-again")
        self.assertEqual(self.secrets.get("tradier", "token"), "typed-again")

    def test_typing_a_key_in_again_replaces_the_older_one(self):
        keyring.set_password("OpenDashboard/tradier/token", "token", "older-made-up")
        self.secrets.set("tradier", "token", "typed-again")
        self.assertEqual(self.older.store, {})
        self.assertEqual(self.secrets.get("tradier", "token"), "typed-again")

    def test_an_older_item_the_keychain_wont_remove_is_left(self):
        keyring.set_password("OpenDashboard/tradier/token", "token", "older-made-up")
        with mock.patch("keyring.delete_password", side_effect=RuntimeError("refused")), \
                self.assertLogs("open-dashboard", "WARNING"):
            self.secrets.set("tradier", "token", "typed-again")
        self.assertEqual(self.secrets.get("tradier", "token"), "typed-again", "the new item is the one read")

    def test_removing_takes_the_older_item_too(self):
        keyring.set_password("OpenDashboard/tradier/token", "token", "older-made-up")
        self.secrets.delete("tradier", "token")
        self.assertEqual(self.older.store, {})
        self.assertIsNone(self.secrets.get("tradier", "token"))

    def test_a_tool_failure(self):
        self.secrets.set("tradier", "token", "made-up")
        self.tool.refuse = True
        with self.assertLogs("open-dashboard", "WARNING") as logs:
            self.assertIsNone(self.secrets.get("tradier", "token"), "reads as missing")
        self.assertNotIn("made-up", logs.output[0])
        with self.assertRaises(mac_keychain.KeychainError) as raised:
            self.secrets.set("tradier", "token", "new-made-up")
        self.assertNotIn("new-made-up", str(raised.exception), "the key stays out of the error")
        with self.assertRaises(mac_keychain.KeychainError):
            self.secrets.delete("tradier", "token")

    def test_cancel_on_unlocking_stops_the_asking_until_a_save(self):
        # On the rental a locked Keychain gave a prompt per key, then more each
        # time the Connections tab read them.
        def tool(code):
            return mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, "", ""))
        with mock.patch.object(mac_keychain, "_run", REAL_RUN):
            for code in (mac_keychain.CANCELLED, mac_keychain.NO_PROMPT):
                mac_keychain._gave_up = False
                with tool(code), self.assertRaises(mac_keychain.KeychainError):
                    mac_keychain.get("OpenDashboard/tradier/token")
                with tool(0) as run, self.assertRaisesRegex(mac_keychain.KeychainError, "stayed locked"):
                    mac_keychain.get("OpenDashboard/openrouter/api_key")
                run.assert_not_called()
            with tool(0) as run:
                mac_keychain.delete("OpenDashboard/tradier/token")   # the user's doing: runs
                mac_keychain.set("OpenDashboard/tradier/token", "typed-again")
            with tool(44):
                self.assertIsNone(mac_keychain.get("OpenDashboard/openrouter/api_key"), "asks again")
            mac_keychain._gave_up = False
            with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("security", 120)), \
                    self.assertRaises(mac_keychain.KeychainError):
                mac_keychain.get("OpenDashboard/tradier/token")
            self.assertTrue(mac_keychain._gave_up, "a prompt left unanswered counts as a cancel")

    def test_the_tool_is_run_without_a_shell(self):
        with mock.patch.object(mac_keychain, "_run", REAL_RUN), \
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 44, "", "")) as run:
            self.assertIsNone(mac_keychain.get("OpenDashboard/tradier/token"))
        self.assertEqual(run.call_args.args[0][:2], ["/usr/bin/security", "find-generic-password"])
        self.assertNotIn("shell", run.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
