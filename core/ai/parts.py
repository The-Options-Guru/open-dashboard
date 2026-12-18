"""What a tab offers the AI: its own data, as text.

Each tab says what it can send with a question (server/modules.py,
make_ai_parts): one Part for each thing the user can tick. The AI tab lists
whatever the tabs offer and, for a question, asks each ticked part for its
text. Nothing here names a tab: a new one that the AI should read adds its
own part in its own folder.

A part's text is market data only, read the way its own tab reads it, and
says so plainly when there is nothing to read ("Flow: nothing recorded
today"), rather than raising. It is shown to the user before it is sent.
"""

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .common import STANDARD, Detail


@dataclass(frozen=True)
class Ask:
    """One question's selection and switches, given to every part asked."""
    symbol: str
    root: str
    expiration: str              # a date, or core.snapshot.ALL_EXPIRATIONS
    plans: bool = True           # False: leave 10b5-1 plan trades out (the Insiders tab's box)
    detail: Detail = STANDARD    # how much of each part goes (common.py)

    @property
    def full(self) -> bool:
        """Whether the user asked for Full detail: for a part with no
        figures of its own in Detail."""
        return self.detail is not STANDARD

    @property
    def combo(self) -> dict:
        return {"symbol": self.symbol, "root": self.root, "expiration": self.expiration}


@dataclass
class Part:
    """One thing a tab can send with a question.

    build(ask) returns the text, or (text, reading): `reading` True while
    the data is still being read in the background, so the page asks again.
    """
    name: str                    # "gex": what a request's `include` names; letters, digits and _
    label: str                   # "Exposure": the tick box
    build: Callable[[Ask], object]
    title: str = ""              # the tick box's tooltip: what is sent, in a sentence
    default: bool = True         # ticked unless the user says otherwise
    order: int | None = None     # where its text goes; the tab's own order when None
    # Also asked about on its own tab: the ask box there (modules/ai/web/ask.js)
    # sends the tab's parts that say so, and nothing else.
    ask: bool = False
    # Questions to start from, offered as buttons in that box: (button, question)
    # pairs, the tab's own. "{symbol}" in a question is the selection's. They
    # ask what the data shows, never what to do about it.
    starters: tuple = ()
    # How the model should read this part's data, in a few sentences: sent
    # with the instructions only when the part goes with a question
    # (core/ai/prompt.py system_prompt; the bundled tabs' are PART_RULES).
    rules: str = ""
    # Read from what the recorder saved: while this copy reads another
    # computer's recordings (server/remote.py), the text is that computer's,
    # built there (modules/ai/api.py).
    recorded: bool = False
    module: str = ""             # the tab that offers it; set by the app


class Kept:
    """A part's short memory: fetch()'s answer from the last `ttl` seconds.
    The page reads the context to show it and the question reads it again,
    which should cost the provider one call. A failure isn't kept: the next
    question asks again. Key by the connection's id first, so switching
    connections never serves the old one's."""

    def __init__(self, limit: int = 200):
        self.limit = limit
        self._hits: dict[tuple, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple, ttl: float, fetch):
        with self._lock:
            hit = self._hits.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = fetch()
        with self._lock:
            if len(self._hits) > self.limit:
                self._hits.clear()
            self._hits[key] = (time.time(), value)
        return value
