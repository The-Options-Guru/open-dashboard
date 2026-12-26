"""Replays real provider responses recorded on this machine through
build_snapshot and checks the result against the snapshot recorded with them.

Recordings live in tests/fixtures/recorded/, which is gitignored: real market
data never goes in the repo (ROADMAP.md, boundary 1). Without one, these
tests skip. To make one, see "Recording a fixture" in tests/README.md.
"""

import gzip
import json
import unittest
from datetime import datetime
from pathlib import Path

from core.snapshot import EXPOSURE_POINT_FIELDS, build_snapshot

ADDED_ROW_FIELDS = ("callDelta", "putDelta", "callDex", "putDex", "dex", "dexAbs", "callVanna", "putVanna",
                    "vanna", "vannaAbs", "callCharm", "putCharm", "charm", "charmAbs")

RECORDED = Path(__file__).parent / "fixtures" / "recorded" / "tradier_spx.json.gz"


class Replay:
    """Answers OptionChains and Quotes calls from a recording."""

    def __init__(self, calls: dict):
        self.calls = calls

    def quote(self, symbol):
        return self.calls["quote"][symbol]

    def expirations(self, symbol):
        return self.calls["expirations"][symbol]

    def chain(self, symbol, expiration):
        return self.calls["chain"][f"{symbol}|{expiration}"]


@unittest.skipUnless(RECORDED.exists(), "no local recording (tests/fixtures/recorded/)")
class RecordedSnapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with gzip.open(RECORDED, "rt", encoding="utf-8") as f:
            cls.rec = json.load(f)
        cls.replay = Replay(cls.rec["calls"])
        cls.now = datetime.fromisoformat(cls.rec["now"])

    def build(self, expiration):
        # Round-tripped through JSON, as the recording was, so floats compare exactly.
        snap = build_snapshot(self.replay, self.replay, "SPX", "SPXW", expiration, self.now, 0.05)
        # Fields added since the recording, tested in test_gex.py.
        for added in ("moves", "prevClose", "exposures", "exposuresVolume", "topVolume", "zeroGamma"):
            snap.pop(added)
        for r in snap["strikes"]:
            for k in ADDED_ROW_FIELDS:
                r.pop(k)
        for e in snap["byExpiration"]:
            for p in e["points"]:
                for k in EXPOSURE_POINT_FIELDS:
                    p.pop(k)
        return json.loads(json.dumps(snap))

    def test_one_expiration_matches_the_recording(self):
        self.assertEqual(self.build(self.rec["expiration"]), self.rec["expected"]["one"])

    def test_all_expirations_matches_the_recording(self):
        self.assertEqual(self.build("ALL"), self.rec["expected"]["all"])


if __name__ == "__main__":
    unittest.main()
