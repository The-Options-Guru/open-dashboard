"""Modules: the tabs and features, each in its own folder under modules/.

    modules/<name>/
      module.toml   what the tab is called and what it needs (below)
      api.py        optional: backend routes, served at /api/m/<name>/
      web/          its page: panel.html, scripts and styles, no build step

module.toml:

    title = "GEX"                           # the tab's label
    order = 10                              # tab position, lowest first
    tier = "free"                           # the default; "members" for signed-in members only
    requires = ["option_chains", "quotes"]  # capabilities it can't work without
    optional = ["bars"]                     # ones it uses when connected
    scripts = ["main.js"]                   # web/ files, run in this order
    styles = ["main.css"]                   # web/ files

The server reads every module at startup and tells the page about them
through /api/modules; the page (web/js/shell.js) draws a tab for each, puts
web/panel.html into the tab and runs the scripts. Nothing outside a module's
folder names it.

api.py, when present, defines make_router(ctx) and returns a FastAPI
APIRouter. `ctx` (ModuleContext) is what a module gets from the app: the
connections (ask for a capability, never a vendor), the store, its own
settings table ([modules.<name>] in settings.toml), the shared display
defaults ([dashboard]), what the recorder records, the background jobs,
whether a Discord member is signed in and, for the Chat tab, their sign-in. Every row a module
stores carries the id of the connection it came from (server/store.py);
connections.serving(capability) gives it.

A module's own background work is the module's too. api.py may define
make_jobs(ctx), returning {name: job}: what it keeps running or keeps one
copy of for the app (the GEX tab's background readings, the Insiders tab's
whole-market scan). The app knows nothing of what a job does: it starts
each one that has start() when the app starts and calls stop() on each that
has it when the app stops, in reverse. Every module's jobs are made before
any module's routes, in tab order, and all of them are in ctx.jobs: a
module's own routes find its jobs there, and so does another tab that
shares one (the AI tab reads the Insiders tab's scan). A job made from an
earlier tab's is there in make_jobs too (the Chain tab's open interest
follows the GEX tab's list). Ask with ctx.jobs.get(name) and work without
it when it's None: the tab that makes it may have been left out.

A module's own tables are made the same way, from its api.py:
ctx.store.ensure(schema) (server/store.py).

What the AI may read of a tab is the tab's as well. api.py may define
make_ai_parts(ctx), returning a list of core.ai.Part (core/ai/parts.py):
one for each thing the user can tick to send with a question, with the
function that reads it and writes it as text. They are gathered like the
jobs, before any module's routes, into ctx.ai_parts, in the order their
text goes (a part's `order`, the tab's own unless it says). The AI tab
lists them and asks the ticked ones; it names none of them.

Every tab is free. A "members" tab (the Chat tab: our Discord server's
channel) needs a Discord member signed in on this computer
(server/license.py): its routes answer 402 until then, checked on every
request, and the page shows the tab locked instead of loading it. "premium"
is that tier's old name, still read.

A module that fails to load (bad module.toml, an error in api.py) is left
out and reported, rather than stopping the app.
"""

import importlib.util
import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from core.ai.parts import Part

from .license import FREE, PremiumRequired

MEMBERS = "members"
_TIERS = {FREE: FREE, MEMBERS: MEMBERS, "premium": MEMBERS}   # "premium": the old name

log = logging.getLogger("open-dashboard")

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass
class ModuleContext:
    """What the app gives a module's make_router."""
    connections: Any
    store: Any
    settings: dict                                   # [modules.<name>]
    dashboard: dict = field(default_factory=dict)    # [dashboard]: default_symbol, ...
    recording: Any = None    # what is recorded: .combos, .all_combos, .recorded(), .save() (server/recorder_job.py)
    # Background jobs by name: the app's ("recorder") and every module's
    # (make_jobs). One dict for all modules, filled as they load.
    jobs: dict = field(default_factory=dict)
    premium: Callable[[], bool] = lambda: True       # whether this copy is premium, asked when needed
    # What the tabs offer the AI (make_ai_parts; core/ai/parts.py), in the
    # order their text goes. One list for all modules, filled as they load.
    ai_parts: list = field(default_factory=list)
    # This copy's unlock (server/license.License), for the one tab that
    # speaks as the signed-in member: Chat. None in a test without one.
    license: Any = None
    # Another computer's recordings (server/remote.Remote): .active while
    # this copy reads them. None in a test without one.
    remote: Any = None


@dataclass
class Module:
    name: str
    path: Path
    title: str = ""
    order: int = 100
    tier: str = FREE
    requires: list[str] = field(default_factory=list)
    optional: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    has_panel: bool = False
    has_api: bool = False
    error: str = ""


def _strings(meta: dict, key: str) -> list[str]:
    value = meta.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{key} must be a list of strings")
    return value


def _web_files(web: Path, names: list[str], key: str) -> list[str]:
    for n in names:
        # Only files inside web/: these become URLs under /m/<name>/.
        if not (web / n).resolve().is_relative_to(web.resolve()) or not (web / n).is_file():
            raise ValueError(f"{key}: no file web/{n}")
    return names


def read_module(path: Path) -> Module:
    m = Module(name=path.name, path=path)
    try:
        if not _NAME_RE.match(m.name):
            raise ValueError("folder name must be lowercase letters, digits and _")
        with (path / "module.toml").open("rb") as f:
            meta = tomllib.load(f)
        web = path / "web"
        m.title = str(meta.get("title") or m.name)
        m.order = int(meta.get("order", 100))
        tier = str(meta.get("tier", FREE))
        if tier not in _TIERS:
            raise ValueError(f'tier must be "{FREE}" or "{MEMBERS}"')
        m.tier = _TIERS[tier]
        m.requires = _strings(meta, "requires")
        m.optional = _strings(meta, "optional")
        m.scripts = _web_files(web, _strings(meta, "scripts"), "scripts")
        m.styles = _web_files(web, _strings(meta, "styles"), "styles")
        m.has_panel = (web / "panel.html").is_file()
        m.has_api = (path / "api.py").is_file()
    except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
        m.error = f"module.toml: {e}"
    return m


def discover(modules_dir: Path) -> list[Module]:
    """Every folder in modules_dir with a module.toml, in tab order."""
    if not modules_dir.is_dir():
        return []
    found = [read_module(p) for p in sorted(modules_dir.iterdir())
             if (p / "module.toml").is_file()]
    return sorted(found, key=lambda m: (m.order, m.name))


def _load_code(m: Module):
    """Run the module's api.py and return it."""
    spec = importlib.util.spec_from_file_location(f"od_module_{m.name}", m.path / "api.py")
    code = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(code)
    return code


def _router(code, ctx: ModuleContext):
    if not callable(getattr(code, "make_router", None)):
        raise ValueError("api.py has no make_router(ctx)")
    return code.make_router(ctx)


def _load_router(m: Module, ctx: ModuleContext):
    return _router(_load_code(m), ctx)


def _jobs(code, ctx: ModuleContext) -> dict:
    """The module's own jobs, {name: job}; {} when it has none."""
    if not hasattr(code, "make_jobs"):
        return {}
    made = code.make_jobs(ctx)
    if not isinstance(made, dict) or not all(isinstance(k, str) for k in made):
        raise ValueError("make_jobs(ctx) must return {name: job}")
    taken = sorted(k for k in made if k in ctx.jobs)
    if taken:
        raise ValueError(f"make_jobs: there is already a job named {', '.join(taken)}")
    return made


def _ai_parts(m: Module, code, ctx: ModuleContext) -> list[Part]:
    """What the module offers the AI; [] when it offers nothing."""
    if not hasattr(code, "make_ai_parts"):
        return []
    made = list(code.make_ai_parts(ctx))
    names = [p.name for p in ctx.ai_parts]
    for p in made:
        if not isinstance(p, Part) or not callable(p.build):
            raise ValueError("make_ai_parts(ctx) must return a list of core.ai.Part")
        if not _NAME_RE.match(p.name) or not p.label:
            raise ValueError(f"make_ai_parts: a part needs a name (lowercase letters, digits and _) "
                             f"and a label, not {p.name!r}")
        if p.name in names:
            raise ValueError(f"make_ai_parts: there is already a part named {p.name}")
        if not all(isinstance(s, (tuple, list)) and len(s) == 2 and all(isinstance(x, str) and x for x in s)
                   for s in p.starters):
            raise ValueError(f"make_ai_parts: {p.name}'s starters must be (button, question) pairs")
        names.append(p.name)
        p.module = m.name
        if p.order is None:
            p.order = m.order
    return made


def _keep_ai_parts(ctx: ModuleContext, made: list[Part]) -> None:
    """Into the one list every module sees, kept in the order the text goes."""
    ctx.ai_parts.extend(made)
    ctx.ai_parts.sort(key=lambda p: p.order)     # stable: a tab's parts stay in its order


def collect_ai_parts(modules: list[Module], ctx: ModuleContext) -> list[Part]:
    """Every module's AI parts, read with `ctx` and left in ctx.ai_parts:
    what mount() does on the way, for a test that loads one router."""
    for m in modules:
        if not m.error and m.has_api:
            _keep_ai_parts(ctx, _ai_parts(m, _load_code(m), ctx))
    return ctx.ai_parts


class ModuleJobs:
    """The jobs the modules made (make_jobs), for the app to run: start()
    when it starts, stop() when it stops. A job with no start or stop is
    only kept (it starts itself when first asked)."""

    def __init__(self):
        self.jobs: list[tuple[str, str, Any]] = []     # (module, name, job), in tab order

    def add(self, module: str, made: dict) -> None:
        self.jobs += [(module, name, job) for name, job in made.items()]

    def _each(self, jobs, method: str) -> None:
        for module, name, job in jobs:
            call = getattr(job, method, None)
            if not callable(call):
                continue
            try:
                call()
            except Exception:   # one tab's job never stops the app, or the other jobs
                log.exception("module %s: job %s didn't %s", module, name, method)

    def start(self) -> None:
        self._each(self.jobs, "start")

    def stop(self) -> None:
        self._each(reversed(self.jobs), "stop")


def _premium_guard(name: str, license):
    def guard():
        if not license.premium:
            raise PremiumRequired(name)
    return guard


def mount(app: FastAPI, modules: list[Module], connections, store, settings: dict,
          recording=None, jobs: dict | None = None, license=None, remote=None) -> ModuleJobs:
    """Serve each module's routes and web files. Call before any catch-all
    route or mount, which would otherwise answer first. With a `license`,
    a premium module's routes refuse a free copy. `jobs` are the app's own,
    which the modules' are added to. Returns the modules' jobs, for the app
    to start and stop."""
    module_settings = settings.get("modules", {})
    jobs = dict(jobs or {})
    premium = (lambda: bool(license.premium)) if license is not None else (lambda: True)
    running = ModuleJobs()
    ai_parts: list[Part] = []
    loaded: dict[str, tuple] = {}     # name -> (its api.py, its context)

    def left_out(m: Module, e: Exception) -> None:
        m.error = f"api.py: {type(e).__name__}: {e}"
        log.warning("module %s left out: %s", m.name, m.error)

    # Every module's jobs and AI parts first, so each one's routes find them all.
    for m in modules:
        if m.error:
            log.warning("module %s left out: %s", m.name, m.error)
        elif m.has_api:
            try:
                ctx = ModuleContext(connections, store, dict(module_settings.get(m.name, {})),
                                    dict(settings.get("dashboard", {})), recording, jobs, premium, ai_parts,
                                    license, remote)
                code = _load_code(m)
                made = _jobs(code, ctx)
                parts = _ai_parts(m, code, ctx)
                jobs.update(made)
                running.add(m.name, made)
                _keep_ai_parts(ctx, parts)
                loaded[m.name] = (code, ctx)
            except Exception as e:  # anything a module's code can raise
                left_out(m, e)
    for m in modules:
        if m.error:
            continue
        if m.has_api:
            try:
                code, ctx = loaded[m.name]
                guards = ([Depends(_premium_guard(m.name, license))]
                          if license is not None and m.tier == MEMBERS else [])
                app.include_router(_router(code, ctx), prefix=f"/api/m/{m.name}", dependencies=guards)
            except Exception as e:
                # Its jobs stay: another tab may share one.
                left_out(m, e)
                continue
        if (m.path / "web").is_dir():
            app.mount(f"/m/{m.name}", StaticFiles(directory=m.path / "web"), name=f"m-{m.name}")
    return running


def describe(modules: list[Module], connections, license=None) -> list[dict]:
    """For the page: each module, what it needs and what's missing, and
    whether it's locked (a members tab, with no member signed in)."""
    have = set(connections.describe()["capabilities"])
    premium = license is None or license.premium
    out = []
    for m in modules:
        entry = {"name": m.name, "title": m.title or m.name, "tier": m.tier,
                 "locked": m.tier == MEMBERS and not premium}
        if m.error:
            entry["error"] = m.error
        else:
            entry.update(requires=m.requires, optional=m.optional,
                         missing=[c for c in m.requires if c not in have],
                         panel=m.has_panel, scripts=m.scripts, styles=m.styles)
        out.append(entry)
    return out
