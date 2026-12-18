"""The Map tab's route, at /api/m/map/.

    board   GET: every company on the list (companies.json: the S&P 500's
            members, each with its sector and rough size) with its price and
            the day's change, from the connection serving quote_board

The list ships with the app and is rebuilt before a release
(tools/map_list/build.py); only the prices are asked for, all at once. A
reply is kept for as long as its source says is worth it
(QuoteBoard.board_refresh_s: a minute), so the page asking again, or
several windows, cost nothing, and
one reading at a time is made however many ask. Nothing is stored.
"""

import json
import logging
import threading
import time
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from connectors import ConnectorError, NotConnected

log = logging.getLogger("open-dashboard")

LIST = Path(__file__).with_name("companies.json")


def load_companies(path: Path = LIST) -> tuple[str, list[dict]]:
    """(the date the list was built, [{"symbol", "name", "sector", "size"}]),
    `size` the company's market value in billions of dollars, roughly."""
    body = json.loads(path.read_text(encoding="utf-8"))
    return body["as_of"], [{"symbol": s, "name": n, "sector": sec, "size": float(size)}
                           for s, n, sec, size in body["companies"]]


def make_router(ctx):
    router = APIRouter()
    connections = ctx.connections
    as_of, companies = load_companies()
    symbols = [c["symbol"] for c in companies]
    kept: dict = {}                 # "reply": (source, connector, when, body)
    reading = threading.Lock()      # one reading at a time

    def fresh(source, board):
        hit = kept.get("reply")
        if hit and hit[0] == source and hit[1] is board and time.time() - hit[2] < board.board_refresh_s:
            return hit[3]
        return None

    @router.get("/board")
    def board_route():
        source = connections.serving("quote_board")
        if source is None:
            raise NotConnected("quote_board")   # the app answers 503, naming it
        board = connections.get("quote_board")
        body = fresh(source, board)
        if body is not None:
            return body
        with reading:
            body = fresh(source, board)     # read by another window while this one waited
            if body is not None:
                return body
            try:
                rows = board.quote_board(symbols)
            except ConnectorError as e:
                log.warning("map: %s", e)
                return JSONResponse({"error": "prices unavailable (the reason is in the log)"}, 502)
            out = []
            for c in companies:
                row = rows.get(c["symbol"])
                change = round((row["last"] / row["prevclose"] - 1) * 100, 2) if row else None
                out.append({**c, "last": row["last"] if row else None, "change": change})
            now = time.time()
            body = {"source": source, "at": int(now * 1000), "refresh_s": board.board_refresh_s,
                    "delayed": bool(board.board_delayed), "as_of": as_of,
                    "unpriced": sum(1 for c in out if c["change"] is None), "companies": out}
            kept["reply"] = (source, board, now, body)
            return body

    return router
