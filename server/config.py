"""Settings from settings.toml (where it lives: core/paths.py). The file is
optional: without it the app starts with no connections and its defaults."""

import logging
import sys
import tomllib

from core.paths import PATHS

log = logging.getLogger("open-dashboard")


def read_toml(path) -> dict:
    """A TOML file, also when saved with a UTF-8 byte-order mark (PowerShell
    5.1 and some editors add one; tomllib rejects it)."""
    return tomllib.loads(path.read_bytes().decode("utf-8-sig"))


def read_settings() -> dict:
    """settings.toml, or {} when there is none. Raises ValueError, with a
    message for the user, when it can't be read."""
    if not PATHS.settings.exists():
        return {}
    try:
        return read_toml(PATHS.settings)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as e:
        raise ValueError(f"Can't read {PATHS.settings}: {e}") from None


def load_settings() -> dict:
    """read_settings() for startup: a file that can't be read stops the app."""
    try:
        settings = read_settings()
    except ValueError as e:
        sys.exit(str(e))
    if not settings and not PATHS.settings.exists():
        log.info("no settings at %s: starting with no connections (example: %s)",
                 PATHS.settings, PATHS.example_settings)
    return settings
