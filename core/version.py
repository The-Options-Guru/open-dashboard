"""The app's version: shown on the About tab, and given to the installer
(packaging/build.py). Raise it for each build handed to anyone.

RELEASED is the day this version is handed out (YYYY-MM-DD); raise it with
VERSION. A member's Discord sign-in (for the members' chat) covers the
versions released on or before the day it was issued (server/license.py), so
a newer RELEASED has the app renew it quietly at startup, which checks the
member role again: nobody signs in again for a new version."""

VERSION = "0.9.94"
RELEASED = "2026-12-26"
