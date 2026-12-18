"""Convert the sample TradingView scripts with your own AI connection and check
what comes back: the same request the indicator editor's "Paste a
TradingView script" sends (core/ai/indicators.py), then the page's own checks and each
sample's expectations (checks.json) on made-up bars.

Run it by hand after changing the conversion instructions (core/ai/indicators.py
PINE_PROMPT, INDICATOR_PROMPT), the helpers (web/js/indicator-lib.js) or the
format, and to compare models. It calls the AI provider, so it is not part
of the test suite (`unittest discover` only collects test_*.py).

    python -m tests.pine_samples.run                      every sample, your models in order
    python -m tests.pine_samples.run 2_macd 4_pivots      some of them
    python -m tests.pine_samples.run --model x/y:free     that model first
    python -m tests.pine_samples.run --only-model x/y     only that model, no backups

Needs Node, and an AI connection in this copy (the Connections tab; run
from source it takes the installed app's key at the app's first start).
The scripts were written for this test, in the shapes of common public
ones; the conversions are saved to tests/pine_samples/out/ (not kept in git)
to read.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from connectors import ConnectorError, NotConnected, load_connections, saved
from core import ai
from core.paths import PATHS
from server.config import load_settings
from tests.test_indicators import made_up_bars

HERE = Path(__file__).resolve().parent
WEB = HERE.parent.parent / "web"
OUT = HERE / "out"


def convert(llm, pine: str, models: list[str]) -> tuple[str, str, list[str]]:
    """(code, model, why each earlier model failed), as server/charts.py does it."""
    lib = (WEB / "js" / "indicator-lib.js").read_text(encoding="utf-8")
    messages = ai.build_indicator_messages("", lib, pine=pine)
    failed = []
    for model in models:
        try:
            code = ai.extract_indicator("".join(llm.chat(messages, model=model)))
        except (ConnectorError, ValueError) as e:
            failed.append(f"{model}: {str(e)[:160]}")
            continue
        return ai.keep_license(pine, code), model, failed
    raise RuntimeError("; ".join(failed) or "no model answered")


def check(code: str, checks: dict) -> dict:
    job = {"lib": str(WEB / "js" / "indicator-lib.js"), "indicators": str(WEB / "js" / "indicators.js"),
           "code": code, "bars": made_up_bars(300, days=5), "checks": checks}
    res = subprocess.run(["node", str(HERE / "check.js")], input=json.dumps(job),
                         capture_output=True, text=True, timeout=60)
    if res.returncode:
        return {"runs": "error " + (res.stderr.strip().splitlines() or ["node failed"])[-1]}
    return json.loads(res.stdout)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("samples", nargs="*", help="sample names (1_supertrend, ...); all by default")
    ap.add_argument("--model", help="ask this model first")
    ap.add_argument("--only-model", help="ask only this model")
    args = ap.parse_args()
    if not shutil.which("node"):
        print("Node isn't installed: https://nodejs.org")
        return 2
    try:
        llm = load_connections(saved.effective(load_settings(), PATHS.connections, saved.Secrets())).get("llm")
    except (NotConnected, ValueError) as e:
        print(f"No AI connection in this copy ({e}): add one on the Connections tab.")
        return 2
    own = list(getattr(llm, "models", ()) or ()) or [llm.model]
    models = ([args.only_model] if args.only_model else
              list(dict.fromkeys(([args.model] if args.model else []) + own)))

    all_checks = json.loads((HERE / "checks.json").read_text(encoding="utf-8"))
    names = [p.stem for p in sorted(HERE.glob("*.pine")) if not args.samples or p.stem in args.samples]
    OUT.mkdir(exist_ok=True)
    passed = total = 0
    for name in names:
        pine = (HERE / f"{name}.pine").read_text(encoding="utf-8")
        start = time.time()
        try:
            code, model, skipped = convert(llm, pine, models)
        except RuntimeError as e:
            print(f"\n{name}: NOT CONVERTED ({time.time() - start:.0f}s): {e}")
            total += 1
            continue
        (OUT / f"{name}.js").write_text(code, encoding="utf-8")
        results = check(code, all_checks.get(name, {}))
        ok = sum(v is True for v in results.values())
        passed += ok
        total += len(results)
        print(f"\n{name}: {model}, {time.time() - start:.0f}s, {ok}/{len(results)} checks"
              + (f" (skipped: {'; '.join(skipped)})" if skipped else ""))
        for check_name, v in results.items():
            print(f"  {'pass' if v is True else 'FAIL'}  {check_name}" + ("" if v in (True, False) else f": {v}"))
    print(f"\n{passed}/{total} checks passed. Conversions in {OUT}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
