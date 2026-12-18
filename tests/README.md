# Tests

    python -m unittest discover -s tests -t .      # dashboard, from the repo root
    cd recorder && python -m unittest              # recorder (incl. test_record_run, the live loop)

No test needs an account or network access.

- `test_connections.py`: the registry, settings and capability routing.
- `contract.py`: the checks every connector must pass; see
  docs/writing-a-connector.md.
- `test_tradier.py`: Tradier against a fake Tradier API and stream, plus its quirks.
- `test_tastytrade.py`: tastytrade against a fake REST API and DXLink stream, plus its quirks.
- `test_ibkr.py`: IBKR against a fake IB Gateway, and its real connection code against a fake ib_async.
- `test_no_execution.py`: boundary 3, run over every connector.
- `test_modules.py`: finding, reading and mounting modules (`server/modules.py`).
- `test_chain_module.py`: the example module (`modules/chain/`) against a fake connection.
- `test_recorder_job.py`: the recorder as the dashboard's background job (with a fake
  recorder), the saved symbol list and the schedule.
- `test_sources.py`: data from different connections never mixes (the store, the
  tape, the migration of an older database), the recorded-symbols list, and the
  bundled modules' routes reading by source.
- `test_about.py`: the first-run acknowledgement of the terms.
- `test_connections_page.py`: the Connections tab's routes and the saved list: keys go to
  the credential store and never come back out.
- `test_guard.py`: other websites can't use the app (`server/guard.py`).
- `test_js.py`: the page's own tests, `tests/js/*.test.js`, run under Node (skipped without
  it): `tests/js/load.js` runs a script with a small window, and `util.test.js` checks the
  shared helpers (`web/js/util.js`).
- `test_lint.py`: `ruff check .` (ruff.toml: unused and undefined names), skipped without ruff.
- `test_launch.py`: starting the app: the recorder's command from source and frozen, and a
  second start finding the first. The build itself is checked by `packaging/build.py`.
- `test_flow_days.py`: the tape read a trading day at a time, and each day's front expiration
  in the sessions list (a stock recorded on its nearest expiration).
- `test_window.py`: the app window's kept size and place; the window itself is checked by
  `packaging/build.py`.
- `test_paths.py`: where files live from source and frozen, and reading settings.toml.
- `test_sec_edgar.py`: SEC EDGAR against a fake EDGAR with made-up Form 4s, the whole
  market's daily indexes and latest-filings feed, filings kept in the database between
  runs, and the Insiders tab's routes.
- `test_finnhub.py`: Finnhub against a fake Finnhub with made-up headlines and earnings, its
  symbols and the earnings calendar's row cap, and the News tab's routes.
- `test_openrouter.py`: OpenRouter against a fake OpenRouter API and its event stream.
- `test_ai.py`: the AI tab: the shared system prompt, the data sent with a question (the
  whole market's insider filings too), and the tab's routes against a fake model.
- `test_gex.py`: the GEX math, levels and snapshot (`core/`) and the session clock, on
  made-up chains priced by the model itself.
- `test_snapshot_recorded.py`: the GEX math on a local recording (below).

- `test_charts.py`: timeframes (`core/bars.py`) and the charts' routes: bars, settings,
  indicators and the AI writing or converting them, against fake connections.
- `test_indicators.py`, `test_indicator_lib.py`, `test_indicator_checks.py`: the built-in
  indicators, the `ta` helpers and what the page accepts from an indicator, run under Node
  (skipped without it).

`pine_samples/` is not part of the suite: it converts six sample TradingView scripts with
your own AI connection and checks the results (`python -m tests.pine_samples.run`). Run it
after changing the conversion instructions or the indicator format, or to compare models.

## Test data and the redistribution rule

Tests that ship with the repo use **made-up data only**. Real responses from
a data provider are that provider's market data, and committing them would be
redistribution (ROADMAP.md, boundary 1).

Real responses can still be useful locally, so `tests/fixtures/recorded/` is
gitignored. Tests that use a recording skip when it isn't there.

## Recording a fixture

`test_snapshot_recorded.py` replays real responses through the GEX code and
compares the result with the snapshot recorded alongside them. It catches any
accidental change to the math. Record one from your own connection with

    python -m tests.record_fixture

Re-record after a deliberate change to the math.
