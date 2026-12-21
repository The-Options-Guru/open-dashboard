"""The connections saved from the app's Connections page.

    connections.json         each connection's id, connector and ordinary
    (core/paths.py)          values (an address, say), and which connection
                             serves each capability
    the credential store     its secret values (API keys): Windows Credential
                             Manager, or the OS's own store elsewhere. Never
                             in a file.

Once the page has saved, this list is the one used, by the dashboard and the
recorder alike, and settings.toml's [[connections]] and [capabilities] are
left alone; the page says so. Until then settings.toml's are used, and the
first save starts from them. The environment still wins over either for a
key (connectors/__init__.py).

In Credential Manager each key is a generic credential named
"OpenDashboard/<connection id>/<field>", so the user can see and remove them.
A Mac's Keychain has the same names, saved through Apple's `security` tool
(mac_keychain.py) so that an update doesn't ask for each key again.
A copy run from source names its own "OpenDashboard-source/...": it has a
connections.json of its own, and with shared names removing a connection,
or uninstalling with the user's things, in one copy took the other's key.
The source copy starts from the installed app's keys (adopt_keys).
"""

import json
import logging
import os
import sys
from pathlib import Path

from . import connection_settings, connector_class, mac_keychain

log = logging.getLogger("open-dashboard")

SERVICE = "OpenDashboard"   # never change it, or every saved key is lost
SOURCE_SERVICE = "OpenDashboard-source"   # a copy run from source

# A Mac's older-build items this run was refused (Deny): not asked for again
# until the next start. A key saved anew replaces it and leaves the set.
_REFUSED: set[str] = set()


def default_service() -> str:
    """The installed app's names, or a source copy's own."""
    return SERVICE if getattr(sys, "frozen", False) else SOURCE_SERVICE


class Secrets:
    """The OS's credential store. `service` is the names' first part: the
    installed app's or a source copy's (default_service).

    Through keyring on Windows and Linux. On a Mac through Apple's
    `security` tool (mac_keychain.py), so an update doesn't ask for the
    login password once per key; a key an older build saved through keyring
    is moved over the first time it is read, which asks one last time."""

    def __init__(self, service: str | None = None):
        self.service = service or default_service()

    def _service(self, cid: str, key: str) -> str:
        return f"{self.service}/{cid}/{key}"

    def get(self, cid: str, key: str) -> str | None:
        """The key, or None when there's none or the store won't give it
        (Deny on a Mac's Keychain prompt): the app still opens, and that
        connection says its key is missing."""
        if sys.platform == "darwin":
            return self._mac_get(cid, key)
        return self._keyring_get(cid, key)

    def set(self, cid: str, key: str, value: str) -> None:
        """Save a key as the only copy. Saving over an existing one with
        keyring on Windows keeps the old value as a second credential
        ("token@OpenDashboard/..."), so a replaced key would linger; the old
        one is deleted first instead, and put back if the new one can't be
        written."""
        if sys.platform == "darwin":
            mac_keychain.set(self._service(cid, key), value)
            _REFUSED.discard(self._service(cid, key))
            self._drop_older_builds(cid, key)
            return
        import keyring
        old = self.get(cid, key)
        self.delete(cid, key)
        try:
            keyring.set_password(self._service(cid, key), key, value)
        except Exception:
            if old is not None:
                keyring.set_password(self._service(cid, key), key, old)
            raise

    def delete(self, cid: str, key: str) -> None:
        if sys.platform == "darwin":
            mac_keychain.delete(self._service(cid, key))
            self._drop_older_builds(cid, key)
            return
        self._keyring_delete(cid, key)

    def _keyring_get(self, cid: str, key: str) -> str | None:
        import keyring
        from keyring.errors import KeyringError
        try:
            return keyring.get_password(self._service(cid, key), key)
        except KeyringError as e:
            log.warning("couldn't read %s from the key store: %s", self._service(cid, key), e)
            return None

    def _keyring_delete(self, cid: str, key: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError
        try:
            keyring.delete_password(self._service(cid, key), key)
        except PasswordDeleteError:
            pass   # wasn't there

    def _mac_get(self, cid: str, key: str) -> str | None:
        name = self._service(cid, key)
        try:
            value = mac_keychain.get(name)
        except mac_keychain.KeychainError as e:
            log.warning("couldn't read %s from the key store: %s", name, e)
            return None
        if value is not None:
            return value
        # A key from a build before this one: its item is the app's own, so
        # this read is the one that asks. Deny leaves it where it is, to be
        # asked for again at the next start, not at each read in this one.
        if name in _REFUSED:
            return None
        import keyring
        from keyring.errors import KeyringError
        try:
            value = keyring.get_password(name, key)
        except KeyringError as e:
            _REFUSED.add(name)
            log.warning("couldn't read %s from the key store: %s (asks again at the next start)", name, e)
            return None
        if value:
            try:
                mac_keychain.set(name, value)
            except mac_keychain.KeychainError as e:
                log.warning("couldn't move %s over in the key store: %s", name, e)
                return value
            log.info("moved %s over in the key store: updates no longer ask for it", name,
                     extra={"keep": True})
            self._drop_older_builds(cid, key)
        return value

    def _drop_older_builds(self, cid: str, key: str) -> None:
        """Remove the item an older Mac build saved through keyring, if it
        is still there. Left in place when the Keychain refuses: the new
        item is the one read."""
        try:
            self._keyring_delete(cid, key)
        except Exception as e:
            log.warning("couldn't remove the older %s from the key store: %s", self._service(cid, key), e)


class MemorySecrets(Secrets):
    """A credential store in a dict, for tests."""

    def __init__(self, service: str = "memory"):
        self.service = service
        self.values: dict[tuple[str, str], str] = {}

    def get(self, cid, key):
        return self.values.get((cid, key))

    def set(self, cid, key, value):
        self.values[(cid, key)] = value

    def delete(self, cid, key):
        self.values.pop((cid, key), None)


def store_refused(err: Exception) -> str:
    """What to tell the user when the credential store won't save a key."""
    log.warning("couldn't save a key in the key store: %s", err)
    return ("The key couldn't be saved: the computer's key store said no (on a Mac, the Keychain "
            "prompt was cancelled). Try again and allow it.")


def _secret_keys(connector: str) -> set[str]:
    return {f.key for f in connector_class(connector).fields if f.secret}


def _login_keys(connector: str) -> set[str]:
    return {f.key for f in connector_class(connector).fields if f.login}


def read(path: Path) -> dict | None:
    """The saved list, {"connections": [{id, connector, values}],
    "capabilities": {...}}, or None when the page has never saved."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"can't read {path}: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("connections"), list):
        raise ValueError(f"{path} isn't a saved connections list")
    # A removed connector's connection, and the routes to it, are left out
    # (connectors RETIRED); the page's next save writes the list without it.
    from . import RETIRED
    gone = {e.get("id") for e in data["connections"] if isinstance(e, dict) and e.get("connector") in RETIRED}
    if gone:
        data = {**data, "connections": [e for e in data["connections"] if e.get("id") not in gone],
                "capabilities": {k: v for k, v in (data.get("capabilities") or {}).items() if v not in gone}}
    return data


def effective(settings: dict, path: Path, secrets: Secrets | None) -> dict:
    """settings with its connections replaced by the saved ones, when there
    are any, keys filled in from `secrets` (None: leave them out, for when
    only the routing matters). Raises ValueError."""
    data = read(path)
    if data is None:
        return _with_logins(settings, secrets)
    out = {k: v for k, v in settings.items() if k not in ("connections", "capabilities", "provider")}
    out["connections"] = []
    for entry in data["connections"]:
        values = dict(entry.get("values", {}))
        for key in _secret_keys(entry["connector"]):
            # Still in the file when the field was made secret after it was
            # saved (tastytrade's client id): until move_keys has run.
            plain = values.pop(key, "")
            if secrets is not None:
                values[key] = secrets.get(entry["id"], key) or plain
        out["connections"].append({**values, "connector": entry["connector"], "id": entry["id"]})
    out["capabilities"] = dict(data.get("capabilities", {}))
    return out


def _with_logins(settings: dict, secrets: Secrets | None) -> dict:
    """settings.toml's connections with their browser logins filled in. A
    login is never typed, so even a connection from settings.toml keeps it in
    the credential store (the Connections page's Log in puts it there)."""
    entries = connection_settings(settings)
    if secrets is None or not any(_login_keys(e["connector"]) for e in entries):
        return settings
    out = {k: v for k, v in settings.items() if k not in ("connections", "provider")}
    out["connections"] = [{**e, **{k: secrets.get(e["id"], k) or "" for k in _login_keys(e["connector"])
                                  if not e.get(k)}}
                          for e in entries]
    return out


def save(path: Path, secrets: Secrets, entries: list[dict], capabilities: dict,
         previous: list[dict]) -> None:
    """Save `entries` ([{id, connector, values}], values holding every field,
    secret ones included) and `capabilities`. Keys go to `secrets`; a key
    left over from `previous` (the connections saved before, same shape) that
    is no longer used is removed from it."""
    keep = set()
    plain = []
    for e in entries:
        secret = _secret_keys(e["connector"])
        for key in secret:
            value = e["values"].get(key) or ""
            if value:
                try:
                    secrets.set(e["id"], key, value)
                except ValueError:
                    raise
                except Exception as err:   # Cancel on a Mac's Keychain prompt, say
                    raise ValueError(store_refused(err)) from None
                keep.add((e["id"], key))
        plain.append({"id": e["id"], "connector": e["connector"],
                      "values": {k: v for k, v in e["values"].items() if k not in secret}})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"connections": plain, "capabilities": capabilities}, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    for e in previous:
        for key in _secret_keys(e["connector"]):
            if (e["id"], key) not in keep:
                secrets.delete(e["id"], key)


def move_keys(path: Path, secrets: Secrets) -> int:
    """Move into `secrets` any value the file still holds for a field that is
    secret now but wasn't when it was saved, and rewrite the file without it.
    A key already in `secrets` is the newer one and stays. Returns how many
    were moved."""
    data = read(path)
    if data is None:
        return 0
    moved = 0
    for e in data["connections"]:
        try:
            keys = _secret_keys(e["connector"])
        except ValueError:
            continue   # a connector this version doesn't know
        values = e.get("values", {})
        for key in keys & values.keys():
            value = values.pop(key)
            if value and not secrets.get(e["id"], key):
                secrets.set(e["id"], key, value)
            moved += 1
    if moved:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    return moved


def adopt_keys(path: Path, secrets: Secrets, installed: Secrets) -> int:
    """Copy into a source copy's `secrets` the installed app's key for each
    of its saved connections' secret and login fields it has none of yet:
    before source copies had names of their own, both used the installed
    app's, so that is where a source copy's keys were. Copied, never moved:
    the installed app keeps its own. Returns how many were copied."""
    if secrets.service == installed.service:
        return 0
    data = read(path)
    if data is None:
        return 0
    copied = 0
    for e in data["connections"]:
        try:
            keys = _secret_keys(e["connector"]) | _login_keys(e["connector"])
        except ValueError:
            continue   # a connector this version doesn't know
        for key in keys:
            if secrets.get(e["id"], key):
                continue
            value = installed.get(e["id"], key)
            if value:
                secrets.set(e["id"], key, value)
                copied += 1
    return copied


def forget(path: Path, secrets: Secrets) -> int:
    """Remove the saved list and every key it put in `secrets` (uninstalling
    with the user's data). Returns how many connections it had."""
    data = read(path)
    if data is None:
        return 0
    for e in data["connections"]:
        try:
            keys = _secret_keys(e["connector"])
        except ValueError:
            continue   # a connector this version doesn't know has no fields to go by
        for key in keys:
            try:
                secrets.delete(e["id"], key)
            except Exception as err:   # refused (Deny on a Mac): the rest still go
                log.warning("couldn't remove %s/%s from the key store: %s", e["id"], key, err)
    path.unlink()
    return len(data["connections"])
