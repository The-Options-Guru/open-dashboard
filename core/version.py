"""The app's version: shown on the About tab, and given to the installer
(packaging/build.py). Raise it for each build handed to anyone.

RELEASED is the day this version is handed out (YYYY-MM-DD); raise it with
VERSION. A member's unlock covers the versions released on or before the day
it was issued (server/license.py), so a newer RELEASED has the app renew the
unlock at startup, which checks the member role again."""

VERSION = "0.9.76"
RELEASED = "2026-10-16"
