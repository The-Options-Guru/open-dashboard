"""The module system (server/modules.py): finding modules, reading
module.toml, mounting their routes and files, and leaving out a broken one
without stopping the app. Uses made-up modules in a temporary folder.

    python -m unittest discover -s tests -t .
"""

import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount

from connectors import Connections
from server.license import PremiumRequired
from server.modules import discover, describe, mount

ROOT = Path(__file__).resolve().parent.parent

API = '''
from fastapi import APIRouter

def make_router(ctx):
    router = APIRouter()

    @router.get("/hello")
    def hello():
        return {"greeting": ctx.settings.get("greeting", "hi")}

    return router
'''


class FakeConn:
    name = "fake"
    title = "Fake"

    def capabilities(self):
        return ["quotes"]


def connections():
    return Connections({"fake": FakeConn()}, {"quotes": "fake"})


class ModuleFolder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def add(self, name, toml, files=None):
        path = self.dir / name
        (path / "web").mkdir(parents=True)
        (path / "module.toml").write_text(toml, encoding="utf-8")
        for rel, text in (files or {}).items():
            (path / rel).write_text(text, encoding="utf-8")
        return path


class Discover(ModuleFolder):
    def test_reads_module_toml_in_tab_order(self):
        self.add("b_second", 'title = "Second"\norder = 20\n')
        self.add("a_third", 'title = "Third"\norder = 30\n')
        self.add("c_first", 'title = "First"\norder = 10\nrequires = ["quotes"]\n'
                 'scripts = ["one.js", "two.js"]\nstyles = ["s.css"]\n',
                 {"web/one.js": "", "web/two.js": "", "web/s.css": "", "web/panel.html": "<p>"})
        (self.dir / "not_a_module").mkdir()   # no module.toml: ignored
        mods = discover(self.dir)
        self.assertEqual([m.title for m in mods], ["First", "Second", "Third"])
        first = mods[0]
        self.assertEqual((first.requires, first.scripts, first.styles), (["quotes"], ["one.js", "two.js"], ["s.css"]))
        self.assertTrue(first.has_panel)
        self.assertFalse(first.has_api)
        self.assertEqual(first.error, "")

    def test_title_defaults_to_the_folder_name(self):
        self.add("plain", "")
        self.assertEqual(discover(self.dir)[0].title, "plain")

    def test_no_modules_folder(self):
        self.assertEqual(discover(self.dir / "missing"), [])

    def test_a_bad_module_is_reported_not_raised(self):
        cases = {
            "broken_toml": "title = \n",
            "bad_list": 'requires = "quotes"\n',
            "no_such_script": 'scripts = ["gone.js"]\n',
            "escapes_web": 'scripts = ["../module.toml"]\n',
            "Bad-Name": "",
        }
        for name, toml in cases.items():
            self.add(name, toml)
        errors = {m.name: m.error for m in discover(self.dir)}
        self.assertEqual(set(errors), set(cases))
        for name, error in errors.items():
            self.assertTrue(error.startswith("module.toml:"), (name, error))


class Mounting(ModuleFolder):
    def paths(self, app):
        return ({r.path for r in app.routes if isinstance(r, APIRoute)},
                {r.path for r in app.routes if isinstance(r, Mount)})

    def test_routes_and_files_are_mounted_under_the_module_name(self):
        self.add("greeter", "", {"api.py": API, "web/panel.html": ""})
        app = FastAPI()
        mods = discover(self.dir)
        mount(app, mods, connections(), store=None, settings={"modules": {"greeter": {"greeting": "hello"}}})
        routes, mounts = self.paths(app)
        self.assertIn("/api/m/greeter/hello", routes)
        self.assertIn("/m/greeter", mounts)
        hello = next(r for r in app.routes if getattr(r, "path", "") == "/api/m/greeter/hello")
        self.assertEqual(hello.endpoint(), {"greeting": "hello"})   # its own settings table

    def test_a_broken_api_leaves_the_module_out_and_the_rest_in(self):
        self.add("crashes", "", {"api.py": "raise RuntimeError('boom')\n"})
        self.add("no_factory", "", {"api.py": "x = 1\n"})
        self.add("fine", "", {"api.py": API})
        self.add("bad_toml", 'scripts = ["gone.js"]\n', {"api.py": API, "web/panel.html": ""})
        app = FastAPI()
        mods = discover(self.dir)
        mount(app, mods, connections(), store=None, settings={})
        routes, mounts = self.paths(app)
        self.assertEqual(routes, {"/api/m/fine/hello"})
        self.assertEqual(mounts, {"/m/fine"})
        errors = {m.name: m.error for m in mods}
        self.assertIn("RuntimeError: boom", errors["crashes"])
        self.assertEqual(errors["no_factory"], "api.py: ValueError: api.py has no make_router(ctx)")
        self.assertIn("gone.js", errors["bad_toml"])   # never served, routes or files
        self.assertEqual(errors["fine"], "")

    def test_describe_names_missing_capabilities_and_errors(self):
        self.add("needs_chains", 'title = "Chains"\nrequires = ["quotes", "option_chains"]\noptional = ["bars"]\n')
        self.add("broken", "title = \n")
        out = {m["name"]: m for m in describe(discover(self.dir), connections())}
        self.assertEqual(out["needs_chains"]["missing"], ["option_chains"])
        self.assertEqual(out["needs_chains"]["optional"], ["bars"])
        self.assertIn("error", out["broken"])
        self.assertNotIn("scripts", out["broken"])


JOBS = '''
from fastapi import APIRouter

class Job:
    def __init__(self, log, name):
        self.log, self.name = log, name
    def start(self):
        self.log.append("start " + self.name)
    def stop(self):
        self.log.append("stop " + self.name)

def make_jobs(ctx):
    return {"NAME": Job(ctx.settings["log"], "NAME")}

def make_router(ctx):
    router = APIRouter()

    @router.get("/jobs")
    def jobs():
        return sorted(ctx.jobs)

    return router
'''


class Jobs(ModuleFolder):
    """A module's own background jobs (make_jobs), run by the app."""

    def mounted(self, files, jobs=None, license=None):
        log = []
        for name, (order, code) in files.items():
            self.add(name, f"order = {order}\n", {"api.py": code})
        app = FastAPI()
        mods = discover(self.dir)
        settings = {"modules": {name: {"log": log} for name in files}}
        running = mount(app, mods, connections(), store=None, settings=settings, jobs=jobs, license=license)
        return TestClient(app), mods, running, log

    def test_started_in_tab_order_and_stopped_in_reverse(self):
        client, mods, running, log = self.mounted({"late": (20, JOBS.replace("NAME", "b")),
                                                   "early": (10, JOBS.replace("NAME", "a"))})
        self.assertEqual(log, [])          # made, not started: the app starts them
        running.start()
        running.stop()
        self.assertEqual(log, ["start a", "start b", "stop b", "stop a"])

    def test_every_module_sees_every_job(self):
        # The earlier tab's routes find the later tab's job, and the app's own.
        client, mods, running, log = self.mounted({"late": (20, JOBS.replace("NAME", "b")),
                                                   "early": (10, JOBS.replace("NAME", "a")),
                                                   "none": (30, API)}, jobs={"recorder": object()})
        for name in ("early", "late"):
            self.assertEqual(client.get(f"/api/m/{name}/jobs").json(), ["a", "b", "recorder"])

    def test_a_later_tabs_job_is_made_from_an_earlier_one(self):
        follows = JOBS.replace('{"NAME": Job(ctx.settings["log"], "NAME")}',
                               '{"b": Job(ctx.settings["log"], "b after " + ctx.jobs["a"].name)}')
        client, mods, running, log = self.mounted({"early": (10, JOBS.replace("NAME", "a")),
                                                   "late": (20, follows)})
        running.start()
        self.assertEqual(log, ["start a", "start b after a"])

    def test_a_job_with_no_start_or_stop_is_only_kept(self):
        plain = JOBS.replace('Job(ctx.settings["log"], "NAME")', "object()").replace("NAME", "plain")
        client, mods, running, log = self.mounted({"one": (10, plain)})
        running.start()
        running.stop()
        self.assertEqual(client.get("/api/m/one/jobs").json(), ["plain"])

    def test_a_job_that_fails_to_start_stops_nothing_else(self):
        fails = JOBS.replace('self.log.append("start " + self.name)', "raise RuntimeError('boom')")
        client, mods, running, log = self.mounted({"bad": (10, fails.replace("NAME", "a")),
                                                   "good": (20, JOBS.replace("NAME", "b"))})
        with self.assertLogs("open-dashboard", "ERROR"):
            running.start()
        running.stop()
        self.assertEqual(log, ["start b", "stop b", "stop a"])

    def test_a_taken_name_or_a_bad_reply_leaves_the_module_out(self):
        client, mods, running, log = self.mounted({
            "first": (10, JOBS.replace("NAME", "a")),
            "same_name": (20, JOBS.replace("NAME", "a")),
            "the_apps_name": (30, JOBS.replace("NAME", "recorder")),
            "not_a_dict": (40, JOBS.replace('{"NAME": Job(ctx.settings["log"], "NAME")}', "[1]")),
            "raises": (50, JOBS.replace('return {"NAME": Job(ctx.settings["log"], "NAME")}',
                                        "raise RuntimeError('boom')")),
        }, jobs={"recorder": object()})
        errors = {m.name: m.error for m in mods}
        self.assertEqual(errors["first"], "")
        self.assertIn("already a job named a", errors["same_name"])
        self.assertIn("already a job named recorder", errors["the_apps_name"])
        self.assertIn("must return {name: job}", errors["not_a_dict"])
        self.assertIn("RuntimeError: boom", errors["raises"])
        self.assertEqual(client.get("/api/m/same_name/jobs").status_code, 404)
        running.start()
        self.assertEqual(log, ["start a"])      # only the first one's

    def test_premium_is_asked_when_needed(self):
        code = JOBS.replace("return sorted(ctx.jobs)", "return ctx.premium()")
        lic = Tiers.Lic(False)
        self.add("one", 'tier = "free"\n', {"api.py": code.replace("NAME", "a")})
        app = FastAPI()
        mount(app, discover(self.dir), connections(), store=None,
              settings={"modules": {"one": {"log": []}}}, license=lic)
        client = TestClient(app)
        self.assertIs(client.get("/api/m/one/jobs").json(), False)
        lic.premium = True
        self.assertIs(client.get("/api/m/one/jobs").json(), True)


PARTS = '''
from fastapi import APIRouter
from core import ai

def make_ai_parts(ctx):
    return [PARTS_HERE]

def make_router(ctx):
    router = APIRouter()

    @router.get("/parts")
    def parts():
        return [[p.name, p.module, p.order] for p in ctx.ai_parts]

    return router
'''


def part(name, **more):
    extra = "".join(f", {k}={v!r}" for k, v in more.items())
    return f'ai.Part("{name}", "{name.title()}", lambda ask: "{name} for " + ask.symbol{extra})'


class AIParts(ModuleFolder):
    """What a module offers the AI (make_ai_parts), gathered by the app."""

    def mounted(self, files):
        for name, (order, parts) in files.items():
            code = API if parts is None else PARTS.replace("PARTS_HERE", ", ".join(parts))
            self.add(name, f"order = {order}\n", {"api.py": code})
        app = FastAPI()
        mods = discover(self.dir)
        mount(app, mods, connections(), store=None, settings={})
        return TestClient(app), mods

    def test_every_module_sees_every_part_in_the_order_the_text_goes(self):
        client, mods = self.mounted({
            "late": (20, [part("c")]),
            "early": (10, [part("a"), part("last", order=900), part("b")]),
            "none": (30, None)})
        want = [["a", "early", 10], ["b", "early", 10], ["c", "late", 20], ["last", "early", 900]]
        for name in ("early", "late"):
            self.assertEqual(client.get(f"/api/m/{name}/parts").json(), want)

    def test_a_part_is_asked_with_the_selection(self):
        from core import ai
        from server.modules import ModuleContext, collect_ai_parts
        self.add("one", "", {"api.py": PARTS.replace("PARTS_HERE", part("a", default=False))})
        ctx = ModuleContext(connections(), None, {})
        (only,) = collect_ai_parts(discover(self.dir), ctx)
        self.assertEqual(only.build(ai.Ask("XYZ", "XYZW", "2030-01-18")), "a for XYZ")
        self.assertEqual((only.default, only.module, ctx.ai_parts), (False, "one", [only]))

    def test_a_bad_reply_or_a_taken_name_leaves_the_module_out(self):
        client, mods = self.mounted({
            "first": (10, [part("a")]),
            "same_name": (20, [part("a")]),
            "twice": (30, [part("b"), part("b")]),
            "not_a_part": (40, ['"text"']),
            "bad_name": (50, [part("Has Space")]),
            "bad_starters": (55, [part("d", starters=("just a question",))]),
            "kept": (60, [part("c")])})
        errors = {m.name: m.error for m in mods}
        self.assertEqual((errors["first"], errors["kept"]), ("", ""))
        self.assertIn("already a part named a", errors["same_name"])
        self.assertIn("already a part named b", errors["twice"])
        self.assertIn("list of core.ai.Part", errors["not_a_part"])
        self.assertIn("needs a name", errors["bad_name"])
        self.assertIn("(button, question) pairs", errors["bad_starters"])
        # None of a left-out module's parts are offered, the good one of two either.
        self.assertEqual([p[0] for p in client.get("/api/m/first/parts").json()], ["a", "c"])


class BundledJobs(unittest.TestCase):
    def test_each_tab_makes_its_own_jobs(self):
        from server.store import Store
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "t.db")
            try:
                mods = discover(ROOT / "modules")
                running = mount(FastAPI(), mods, Connections({}, {}), store, settings={})
            finally:
                store.close()
        self.assertEqual({m.name: m.error for m in mods if m.error}, {})
        self.assertEqual({(module, name) for module, name, _ in running.jobs},
                         {("gex", "gex_watch"), ("chain", "chain_oi"), ("news", "company_profiles"),
                          ("insiders", "insiders_market"), ("insiders", "price_check")})
        # The Chain tab's open interest follows the GEX tab's list.
        made = {name: job for _, name, job in running.jobs}
        self.assertIs(made["chain_oi"].watch, made["gex_watch"])

    def test_the_app_names_no_tabs_job(self):
        text = (ROOT / "server" / "app.py").read_text(encoding="utf-8")
        for name in ("gex_watch", "chain_oi", "insiders_market", "company_profiles", "price_check"):
            self.assertNotIn(name, text, name)


class StoreEnsure(unittest.TestCase):
    """A module's own tables (Store.ensure)."""

    def setUp(self):
        from server.store import Store
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "t.db")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    SCHEMA = """
    -- one row a symbol; kept
    CREATE TABLE IF NOT EXISTS mine_notes (
      source TEXT NOT NULL, symbol TEXT NOT NULL,   -- labelled
      note TEXT,
      PRIMARY KEY (source, symbol)
    );
    CREATE INDEX IF NOT EXISTS mine_notes_symbol ON mine_notes (symbol);
    """

    def test_makes_the_tables_and_keeps_what_is_in_them(self):
        self.store.ensure(self.SCHEMA)
        with self.store.transaction() as db:
            db.execute("INSERT INTO mine_notes VALUES ('a', 'XYZ', 'kept')")
        self.store.ensure(self.SCHEMA)      # the next start
        self.assertEqual(self.store.query("SELECT note FROM mine_notes"), [("kept",)])

    def test_runs_nothing_but_create_if_not_exists(self):
        for bad in ("DROP TABLE snapshots", "CREATE TABLE mine (a)", "DELETE FROM snapshots",
                    self.SCHEMA + "DROP TABLE snapshots;"):
            with self.assertRaises(ValueError, msg=bad):
                self.store.ensure(bad)
        self.store.query("SELECT COUNT(*) FROM snapshots")           # still there
        names = [r[0] for r in self.store.query("SELECT name FROM sqlite_master")]
        self.assertNotIn("mine_notes", names)                        # all or nothing


class Tiers(ModuleFolder):
    """Members modules refuse a copy with no member signed in (server/license.py)."""

    class Lic:
        def __init__(self, premium):
            self.premium = premium

    def app(self, lic):
        self.add("open", 'tier = "free"\n', {"api.py": API})
        self.add("paid", 'tier = "members"\n', {"api.py": API})
        self.add("old", 'tier = "premium"\n', {"api.py": API})   # the old name for members
        self.add("unsaid", "", {"api.py": API})
        app = FastAPI()
        app.add_exception_handler(PremiumRequired, lambda req, e: JSONResponse({"module": e.module}, 402))
        mods = discover(self.dir)
        mount(app, mods, connections(), store=None, settings={}, license=lic)
        return TestClient(app), mods

    def test_tier_is_free_unless_said(self):
        self.add("unsaid", "")
        self.add("odd", 'tier = "gold"\n')
        mods = {m.name: m for m in discover(self.dir)}
        self.assertEqual(mods["unsaid"].tier, "free")
        self.assertIn("tier", mods["odd"].error)

    def test_only_members_tabs_wait_for_a_sign_in(self):
        lic = self.Lic(False)
        client, mods = self.app(lic)
        self.assertEqual(client.get("/api/m/open/hello").status_code, 200)
        res = client.get("/api/m/paid/hello")
        self.assertEqual((res.status_code, res.json()), (402, {"module": "paid"}))
        self.assertEqual(client.get("/api/m/old/hello").status_code, 402)
        self.assertEqual(client.get("/api/m/unsaid/hello").status_code, 200)
        locked = {m["name"]: m["locked"] for m in describe(mods, connections(), lic)}
        self.assertEqual(locked, {"open": False, "paid": True, "old": True, "unsaid": False})
        # Checked per request: signing in opens it without a restart.
        lic.premium = True
        self.assertEqual(client.get("/api/m/paid/hello").status_code, 200)
        self.assertFalse(any(m["locked"] for m in describe(mods, connections(), lic)))


class BundledModules(unittest.TestCase):
    def test_every_bundled_module_reads_cleanly(self):
        mods = discover(ROOT / "modules")
        self.assertIn("gex", [m.name for m in mods])
        for m in mods:
            self.assertEqual(m.error, "", m.name)

    def test_every_tab_is_free_but_the_members_chat(self):
        tiers = {m.name: m.tier for m in discover(ROOT / "modules")}
        self.assertEqual({n: t for n, t in tiers.items() if t != "free"}, {"chat": "members"})


if __name__ == "__main__":
    unittest.main()
