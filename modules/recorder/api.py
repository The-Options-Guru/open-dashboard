"""The Recorder tab's routes, at /api/m/recorder/.

    status    GET: the recorder job's state and recent log, and what is recorded;
              `futures`, the futures job's too while there are futures on the list
    symbols   PUT: save a new list (data/recording.json), which restarts a
              running recorder; DELETE: go back to settings.toml's list
    hours     PUT {start, until}: "HH:MM" ET, saved to
              data/recording-hours.json; an until before start starts the
              evening before. Restarts a running recorder whose window moved
    testing   GET/PUT: the testing switches (record from every source,
              capture every source's chains) and how they're doing
              (server/source_test.py); 404, as compare does, in the
              installed app, which doesn't have them (server/app.py)
    compare/rounds   GET symbol, root, date: the days and rounds captured
    compare          GET symbol, root, ts: one round, every source side by side
    storage   GET: each tape's size and days, and how long tape is kept;
              PUT {keepDays}: change that; POST {connection, olderThanDays}
              or {connection, all: true}: delete by hand (server/tape_files.py)
    uploaded  GET: each connection's days in the dashboard's own copy of what
              the recorder uploaded (flow, large orders, open interest), which
              deleting tape leaves; POST {source, before: YYYY-MM-DD} or
              {source, all: true}: delete them (server/tape.py delete_uploaded)

A symbol is checked against the option chains before it's saved: its root
must be one the connection lists for it, so a typo can't silently record
nothing. A future ("/ES") is checked with the connection that will record
it, the futures job's, when there is one.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from connectors import ConnectorError, NotConnected
from core.recording import PRESETS, parse_combos
from server import source_test as st
from server import tape


def make_router(ctx):
    router = APIRouter()
    recording = ctx.recording
    job = ctx.jobs.get("recorder")
    futures_job = ctx.jobs.get("recorder_futures")
    stocks_job = ctx.jobs.get("recorder_stocks")
    testing = ctx.jobs.get("source_test")
    tape_files = ctx.jobs.get("tape_files")
    risk_free_rate = float(ctx.dashboard.get("risk_free_rate", 0.05))

    def status():
        every = set(recording.all_combos)
        kept = set(recording.recorded()[0])
        return {
            "job": job.status() if job else {"state": "off", "detail": "no recorder job", "log": []},
            "futures": (futures_job.status() if futures_job and any(c.future for c in recording.combos)
                        else None),
            # The stocks' own prints from their own connection: only while split.
            "stocks": (stocks_job.status() if stocks_job and stocks_job.source
                       and any(not c.future for c in recording.combos) else None),
            "combos": [{"symbol": c.symbol, "root": c.root, "all": c in every, "recorded": c in kept}
                       for c in recording.combos],
            # Symbols this copy records (a free copy: the first), None for all.
            "limit": recording.limit(),
            "hours": recording.hours_status(),
            "presets": {k: {"start": s, "until": u} for k, (s, u) in PRESETS.items()},
            "fromApp": recording.from_app,
            "inSettings": recording.in_settings,
        }

    @router.get("/status")
    def get_status():
        return status()

    @router.put("/symbols")
    async def put_symbols(request: Request):
        try:
            body = await request.json()
            rows = body.get("combos") if isinstance(body, dict) else None
            # Empty is allowed: nothing is recorded until something is added.
            if not isinstance(rows, list):
                raise ValueError("combos must be a list")
            combos, every = [], []
            for r in rows:
                if not isinstance(r, dict):
                    raise ValueError("each entry needs a symbol and a root")
                (c,) = parse_combos([f"{r.get('symbol', '')}:{r.get('root', '')}"])
                if c in combos:
                    raise ValueError(f"{c} is listed twice")
                combos.append(c)
                if r.get("all") is True:
                    every.append(c)
        except (ValueError, TypeError) as e:
            return JSONResponse({"error": str(e)}, 400)

        new = [c for c in combos if c not in recording.combos]
        if new:
            try:
                for c in new:
                    chains = ctx.connections.get("option_chains", c.symbol)
                    source = futures_job.source if c.future and futures_job else None
                    roots = (ctx.connections.by_id(source) if source else chains).option_roots(c.symbol)
                    if c.root not in roots:
                        listed = ", ".join(roots) if roots else "none"
                        return JSONResponse(
                            {"error": f"{c.symbol} has no option root {c.root} (listed: {listed})"}, 400)
            except NotConnected:
                return JSONResponse({"error": "no connection provides option chains, so a new "
                                              "symbol can't be checked"}, 503)
            except ConnectorError as e:
                return JSONResponse({"error": f"couldn't check with the data provider: {e}"}, 502)
        recording.save(combos, every)
        return status()

    @router.delete("/symbols")
    def forget_symbols():
        recording.forget()
        return status()

    @router.put("/hours")
    async def put_hours(request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or not all(isinstance(body.get(k), str) for k in ("start", "until")):
                raise ValueError("expected {start, until} as HH:MM")
            recording.set_hours(body["start"], body["until"])
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return status()

    # -- the tape on disk --------------------------------------------------------

    @router.get("/storage")
    async def get_storage():
        if tape_files is None:
            return JSONResponse({"error": "storage isn't available here"}, 404)
        return await run_in_threadpool(tape_files.status)

    @router.put("/storage")
    async def put_storage(request: Request):
        if tape_files is None:
            return JSONResponse({"error": "storage isn't available here"}, 404)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("expected {keepDays}")
            tape_files.settings.set_keep_days(body.get("keepDays"))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        # A shorter keep applies now rather than at the next check, in the
        # background: trimming a big tape can take a while.
        tape_files.clean_soon()
        return await run_in_threadpool(tape_files.status)

    @router.post("/storage/delete")
    async def delete_storage(request: Request):
        if tape_files is None:
            return JSONResponse({"error": "storage isn't available here"}, 404)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("expected {connection, olderThanDays} or {connection, all: true}")
            connection = str(body.get("connection") or "")
            if body.get("all") is True:
                freed = await run_in_threadpool(tape_files.delete_all, connection)
            else:
                freed = await run_in_threadpool(tape_files.delete_older, connection,
                                                body.get("olderThanDays"))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        status = await run_in_threadpool(tape_files.status)
        return {**status, "freedBytes": freed}

    @router.get("/uploaded")
    def get_uploaded():
        return {"sources": tape.uploaded(ctx.store)}

    @router.post("/uploaded/delete")
    async def delete_uploaded(request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or not (body.get("all") is True or body.get("before")):
                raise ValueError("expected {source, before} or {source, all: true}")
            before = None if body.get("all") is True else str(body["before"])
            deleted = await run_in_threadpool(tape.delete_uploaded, ctx.store, str(body.get("source") or ""),
                                              before)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return {"sources": await run_in_threadpool(tape.uploaded, ctx.store), "deleted": deleted}

    # -- testing the sources against each other ----------------------------------

    def _combo(request: Request) -> tuple[str, str]:
        q = request.query_params
        symbol = str(q.get("symbol") or "").upper()
        root = str(q.get("root") or symbol).upper()
        if not symbol or len(symbol) > 10 or len(root) > 10:
            raise ValueError("symbol and root please")
        return symbol, root

    @router.get("/testing")
    def get_testing():
        if testing is None:
            return JSONResponse({"error": "testing isn't available here"}, 404)
        return testing.status()

    @router.put("/testing")
    async def put_testing(request: Request):
        if testing is None:
            return JSONResponse({"error": "testing isn't available here"}, 404)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("expected {tapeAll, capture, intervalS}")
            await run_in_threadpool(testing.settings.update, body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return testing.status()

    @router.get("/compare/rounds")
    def compare_rounds(request: Request):
        if testing is None:
            return JSONResponse({"error": "testing isn't available here"}, 404)
        try:
            symbol, root = _combo(request)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        days = st.capture_days(testing.store, symbol, root)
        day = request.query_params.get("date") or (days[0] if days else "")
        if day and day not in days:
            day = days[0] if days else ""
        return {"symbol": symbol, "root": root, "days": days, "date": day,
                "rounds": st.capture_rounds(testing.store, symbol, root, day) if day else []}

    @router.get("/compare")
    def compare(request: Request):
        if testing is None:
            return JSONResponse({"error": "testing isn't available here"}, 404)
        try:
            symbol, root = _combo(request)
            ts = int(request.query_params.get("ts") or 0)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return st.compare_round(testing.store, ctx.store, symbol, root, ts, risk_free_rate)

    return router
