# Writing a connector

A connector is the code for one data vendor. It turns the vendor's API into
the plain shapes the rest of Open Dashboard reads, so nothing else in the
app has to know the vendor exists.

## The rules first

These come from the project's boundaries (ROADMAP.md) and are checked by
tests. A connector that breaks them is not accepted, however good it is.

1. **Read only.** No method that places, changes or cancels an order, and no
   other way to act on an account. `tests/test_no_execution.py` fails any
   connector with a public method no capability defines. Request read-only
   API permissions or scopes wherever the vendor offers them.
2. **The user's own account.** The connector uses credentials the user
   enters. It never ships with a key, and never sends data anywhere but the
   user's own machine.
3. **No real data in the repo.** Tests use a fake of the vendor serving
   made-up numbers. Real responses are the vendor's market data; committing
   them would be redistribution.

## Steps

1. **Write `connectors/<name>.py`** with a class that subclasses `Connector`
   and each capability it provides (`connectors/base.py` documents every
   method and the exact shape it returns):

   ```python
   from .base import Connector, ConnectorError, Field, OptionChains, Quotes

   class AcmeConnector(Connector, Quotes, OptionChains):
       name = "acme"                 # its id in saved connections and settings.toml
       title = "Acme Markets"
       website = "https://acme.example"   # linked on the Connections page, for its terms
       fields = (
           Field("api_key", "API key", secret=True, env="ACME_API_KEY"),
       )

       def __init__(self, settings):
           if not settings["api_key"]:
               raise ValueError("Acme API key is empty")   # shown to the user
           ...

       def quote(self, symbol): ...
       def option_roots(self, symbol): ...
       def expirations(self, symbol): ...
       def chain(self, symbol, expiration): ...
   ```

   For live time & sales, provide `TradeStream`: `stream_fits` says how
   big one subscription may be, `recorder_streams` how many the recorder
   may hold at once (default 1; a member setting where the vendor allows
   more), and `open_stream` returns a `StreamSession`
   that turns the vendor's messages into the events `base.py` documents,
   dropping the vendor's placeholders and duplicate copies itself. The
   recorder (`recorder/`) then works with it unchanged.

   Options on a future also override `option_terms(symbol)`
   (`{"multiplier": 50.0, "futures": True}` for an E-mini S&P), so the GEX
   math sizes them right and prices them off the future (Black-76). A stock's
   or an index's are the default. Futures symbols start with a slash, `/ES`.

   If the vendor can tell which root lists which expiration (SPX's dailies
   are SPXW's only), override `root_expirations(symbol)` too: the selection
   bar and GEX then offer each root its own nearest expirations, so SPX's
   monthlies and the E-minis' quarterlies are reachable. The default says
   every root lists every expiration.

   `fields` is what the Connections page asks for, in order; a `secret`
   field is stored in the OS's credential store and never shown again.
   The page's Test button calls `check()`, which by default makes one quote
   (or expirations, or bars) call for SPY; override it if the vendor has a
   cheaper call that proves the key works.

   If the vendor wants the user to log in through the browser (OAuth)
   rather than paste a key, also subclass `BrowserLogin` and give it one
   `Field(..., login=True)` to hold what the login returns. The Connections
   page then shows a Log in button instead of a box for it, and the user
   pastes back the address the browser lands on. The connector must still
   build before anyone has logged in, raising `ConnectorError` from its
   calls until then. `connectors/schwab.py` is the example.

   Provide only the capabilities the vendor really has. Anything a feature
   needs and no connection provides, the app reports as missing rather than
   breaking.

2. **Register it**: one line in `BUILTIN` in `connectors/__init__.py`. It is
   imported only when a connection uses it, so its own dependencies can't
   break other connectors.

3. **Turn every vendor failure into `ConnectorError`**: network errors, HTTP
   errors, rate limits, malformed bodies. Its message goes to the local log.
   Helpers that aren't capability methods start with `_`.

4. **Test it** in `tests/test_<name>.py`: a fake of the vendor's API in its
   own response format, with made-up data, plus the shared contract:

   ```python
   class AcmeContract(ConnectorContract, unittest.TestCase):
       def connector(self): ...          # backed by the healthy fake
       def failing_connector(self): ...  # every vendor call fails
       def streaming_connector(self): ...  # trade_stream: plays fixed messages, then drops
   ```

   `tests/contract.py` then checks every promise in `base.py` for the
   capabilities the connector provides. Add tests for the vendor's own quirks
   alongside (`tests/test_tradier.py` is an example), and write the quirks
   into the connector's module docstring.

5. **Add it to `config/settings.example.toml`'s list of connectors.**

Run everything with `python -m unittest discover -s tests -t .`.

## Needing a capability that doesn't exist yet

Add it to `connectors/base.py` as a new mixin with a `capability` name and
documented return shapes, and add its checks to `tests/contract.py`. A
capability can never be about acting on an account
(`test_no_capability_acts_on_an_account` enforces that).
