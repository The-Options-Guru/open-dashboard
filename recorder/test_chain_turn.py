"""record.chain_turn: two runs on one connection (stocks and futures) load
their chains one after the other, the futures run letting the stocks one go
first. Temporary files, no network.

    python -m unittest test_chain_turn     (from inside recorder/)
"""

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import record


class ChainTurn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, value in {"log": lambda *p: None, "FUTURES_YIELD_S": 0.2, "CHAIN_TURN_MAX_S": 3}.items():
            old = getattr(record, name)
            setattr(record, name, value)
            self.addCleanup(setattr, record, name, old)

    def cfg(self, futures):
        return SimpleNamespace(futures=futures, source="tastytrade",
                               db_path=self.dir / f"tape-tastytrade{'-futures' if futures else ''}.sqlite")

    def test_the_futures_run_waits_for_the_stocks_one(self):
        order = []

        async def run(futures, hold):
            stop = asyncio.Event()
            turn = await record.chain_turn(self.cfg(futures), stop)
            order.append(("futures" if futures else "stocks", time.monotonic()))
            await asyncio.sleep(hold)          # loading its chains
            record.unlock(turn)

        async def both():
            # Launched together, the futures one a hair first.
            await asyncio.gather(run(True, 0.1), run(False, 0.6))
        asyncio.run(both())
        (first, t1), (second, t2) = order
        self.assertEqual((first, second), ("stocks", "futures"))
        self.assertGreaterEqual(t2 - t1, 0.5)

    def test_a_stop_ends_the_wait(self):
        held = record.try_lock(self.dir / "chains-tastytrade.lock")
        self.addCleanup(record.unlock, held)

        async def go():
            stop = asyncio.Event()
            asyncio.get_running_loop().call_later(0.3, stop.set)
            began = time.monotonic()
            got = await record.chain_turn(self.cfg(False), stop)
            return got, time.monotonic() - began
        got, took = asyncio.run(go())
        self.assertIsNone(got)
        self.assertLess(took, 2)

    def test_the_wait_has_a_limit(self):
        held = record.try_lock(self.dir / "chains-tastytrade.lock")
        self.addCleanup(record.unlock, held)
        record.CHAIN_TURN_MAX_S = 0.5
        got = asyncio.run(record.chain_turn(self.cfg(False), asyncio.Event()))
        self.assertIsNone(got)   # it loads anyway


if __name__ == "__main__":
    unittest.main()
