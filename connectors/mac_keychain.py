"""A Mac's Keychain through Apple's own `security` tool.

The app isn't signed, so to the Keychain each new build is a stranger: an
item the app saves itself (keyring) asks for the Mac's login password again
after every update, once per key. An item `security` saves belongs to
`security`, which is part of macOS and the same after our updates, so it is
handed back without asking. The keys stay in the login Keychain, encrypted;
what is given up is the prompt for other programs of the same user, which
can ask `security` too. That is where Windows Credential Manager already is.

Each key is a generic password: service "OpenDashboard/<connection id>/<field>"
(connectors/saved.py), account ACCOUNT. The account differs from the field
name keyring used, so an item an older build saved can sit beside the new
one until it is moved over.

The value goes on `security`'s command line: its own password question stops
at 128 characters and a login is longer. While the tool runs (a moment),
the value shows in the process list: programs of the same user can ask
`security` for the key anyway, but on a Mac with several accounts another
logged-in user's `ps` shows it too.

`security find-generic-password -w` prints a value of plain printable ASCII
as it is and anything else as hex, which can't be told from a key that is
hex. So only plain ASCII is stored as it is; the rest as B64 + base64.
"""

import base64
import subprocess

TOOL = "/usr/bin/security"
ACCOUNT = "Open Dashboard"
B64 = "b64:"
NOT_FOUND = 44      # errSecItemNotFound, as the tool's exit code
TIMEOUT_S = 120     # a locked Keychain asks to be unlocked first


CANCELLED = 128     # errSecUserCanceled: Cancel on the "unlock the login keychain" prompt
NO_PROMPT = 36      # errSecInteractionNotAllowed: locked, and nowhere to ask (an SSH login)


class KeychainError(Exception):
    """The tool failed for a reason other than "no such item"."""


# Set when the user cancelled unlocking the Keychain (or let it time out):
# from then on, until the next start, reads give up at once instead of asking
# again for each key (on the rental, five prompts in a row and more each time
# the Connections tab read the keys). A save is the user's own doing, so it
# still runs (and a removal), and once one gets through the Keychain is open again.
_gave_up = False


def _run(args: list[str]) -> subprocess.CompletedProcess:
    global _gave_up
    try:
        done = subprocess.run([TOOL, *args], capture_output=True, text=True,
                              timeout=TIMEOUT_S, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        _gave_up = True
        raise KeychainError(f"{TOOL} {args[0]}: {e}") from None
    except OSError as e:
        raise KeychainError(f"{TOOL} {args[0]}: {e}") from None
    if done.returncode in (CANCELLED, NO_PROMPT):
        _gave_up = True
    return done


def _asking_stopped(what: str) -> KeychainError:
    return KeychainError(f"{TOOL} {what}: the Keychain stayed locked; not asked again until the app restarts")


def _fail(done: subprocess.CompletedProcess, what: str) -> KeychainError:
    return KeychainError(f"{TOOL} {what}: exit {done.returncode}: {done.stderr.strip()}")


def _plain(value: str) -> bool:
    return (bool(value) and all(" " <= c <= "~" for c in value)
            and value == value.strip() and not value.startswith(B64))


def get(service: str) -> str | None:
    """The key, or None when there is none. Raises KeychainError."""
    if _gave_up:
        raise _asking_stopped("find-generic-password")
    done = _run(["find-generic-password", "-s", service, "-a", ACCOUNT, "-w"])
    if done.returncode == NOT_FOUND:
        return None
    if done.returncode:
        raise _fail(done, "find-generic-password")
    value = done.stdout[:-1] if done.stdout.endswith("\n") else done.stdout
    if value.startswith(B64):
        try:
            return base64.b64decode(value[len(B64):], validate=True).decode("utf-8")
        except ValueError as e:
            raise KeychainError(f"{service}: not a value this app saved: {e}") from None
    return value


def set(service: str, value: str) -> None:
    """Save a key, over the one there if any. Raises KeychainError."""
    global _gave_up
    stored = value if _plain(value) else B64 + base64.b64encode(value.encode("utf-8")).decode("ascii")
    done = _run(["add-generic-password", "-U", "-s", service, "-a", ACCOUNT, "-w", stored])
    if done.returncode:
        # stderr never holds the value; the arguments do, so they stay out.
        raise _fail(done, "add-generic-password")
    _gave_up = False   # it got through: the Keychain is open


def delete(service: str) -> None:
    """Remove a key; none there is fine. Raises KeychainError. Like a save,
    it runs even after the user cancelled unlocking: it's their doing."""
    done = _run(["delete-generic-password", "-s", service, "-a", ACCOUNT])
    if done.returncode not in (0, NOT_FOUND):
        raise _fail(done, "delete-generic-password")
