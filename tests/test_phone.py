"""Watching from a phone (server/phone.py): only a phone paired with a
one-time code gets through the phone listener, it can only read, and the
computer's setup stays out of its reach. Also the pairing QR code (core/qr.py).

    python -m unittest discover -s tests -t .
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from core import qr
from server.phone import COOKIE, PAIR_TIMEOUT_S, PhoneGate, Phones, device_name


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def call(gate, method="GET", path="/", token=None, query=b"", scope_type="http"):
    """One request through the gate: (status, headers, body, reached the app)."""
    headers = [(b"host", b"192.168.1.20:8788"), (b"user-agent", b"Mozilla/5.0 (iPhone) Safari/604.1")]
    if token:
        headers.append((b"cookie", f"other=1; {COOKIE}={token}".encode()))
    scope = {"type": scope_type, "method": method, "path": path, "query_string": query, "headers": headers}
    sent, reached = [], []

    async def app(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"app"})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(msg):
        sent.append(msg)

    gate.app = app
    asyncio.run(gate(scope, receive, send))
    if scope_type == "websocket":
        return sent, reached
    start = sent[0]
    hdrs = {k.decode(): v.decode() for k, v in start["headers"]}
    return start["status"], hdrs, sent[1]["body"], bool(reached)


class PhonesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "phones.json"
        self.clock = Clock()
        self.phones = Phones(self.path, clock=self.clock)

    def tearDown(self):
        self.dir.cleanup()

    def test_a_code_pairs_one_phone_once(self):
        code = self.phones.start_pairing("192.168.1.20")
        token = self.phones.pair(code, "Mozilla/5.0 (iPhone) Safari/604.1")
        self.assertTrue(token)
        self.assertIsNone(self.phones.pair(code, "x"))
        self.assertEqual(self.phones.phone(token)["name"], "iPhone, Safari")
        self.assertEqual(self.phones.phone(token)["address"], "192.168.1.20")

    def test_a_wrong_or_old_code_pairs_nothing(self):
        self.assertIsNone(self.phones.pair("guess", "x"))
        self.assertIsNone(self.phones.pair("", "x"))
        code = self.phones.start_pairing("192.168.1.20")
        self.clock.t += PAIR_TIMEOUT_S + 1
        self.assertIsNone(self.phones.pair(code, "x"))
        first = self.phones.start_pairing("192.168.1.20")
        self.phones.start_pairing("192.168.1.20")   # a new code replaces it
        self.assertIsNone(self.phones.pair(first, "x"))

    def test_only_a_hash_of_the_token_is_kept(self):
        token = self.phones.pair(self.phones.start_pairing("10.0.0.5"), "x")
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn(token, text)
        again = Phones(self.path, clock=self.clock)
        self.assertIsNotNone(again.phone(token))
        self.assertIsNone(again.phone(token + "x"))
        self.assertIsNone(again.phone(None))

    def test_removing_a_phone_ends_its_access(self):
        token = self.phones.pair(self.phones.start_pairing("10.0.0.5"), "x")
        pid = self.phones.listed()[0]["id"]
        self.assertNotIn("hash", self.phones.listed()[0])
        self.assertTrue(self.phones.remove(pid))
        self.assertIsNone(self.phones.phone(token))
        self.assertFalse(self.phones.remove(pid))

    def test_the_switch_is_kept_and_off_by_default(self):
        self.assertFalse(self.phones.enabled)
        self.phones.set_enabled(True)
        self.assertTrue(Phones(self.path).enabled)
        self.phones.start_pairing("10.0.0.5")
        self.phones.set_enabled(False)
        self.assertFalse(self.phones.waiting())

    def test_a_damaged_file_starts_empty(self):
        self.path.write_text("{not json", encoding="utf-8")
        p = Phones(self.path)
        self.assertFalse(p.enabled)
        self.assertEqual(p.phones, [])

    def test_device_names(self):
        self.assertEqual(device_name("Mozilla/5.0 (Linux; Android 15) Chrome/140 Mobile Safari/537.36"),
                         "Android, Chrome")
        self.assertEqual(device_name("Mozilla/5.0 (iPhone) CriOS/140 Safari/604.1"), "iPhone, Chrome")
        self.assertEqual(device_name(""), "Unknown device")


class GateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.phones = Phones(Path(self.dir.name) / "phones.json")
        self.premium = True
        self.gate = PhoneGate(None, self.phones, lambda: self.premium)

    def tearDown(self):
        self.dir.cleanup()

    def paired(self):
        code = self.phones.start_pairing("192.168.1.20")
        status, headers, _, reached = call(self.gate, path="/pair", query=f"code={code}".encode())
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        self.assertFalse(reached)
        cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";")[0].split("=", 1)[1]

    def test_opening_the_page_renews_the_cookie_as_strict(self):
        token = self.paired()
        _, headers, _, reached = call(self.gate, path="/", token=token)
        self.assertTrue(reached)
        self.assertIn(f"{COOKIE}={token};", headers["set-cookie"])
        self.assertIn("SameSite=Strict", headers["set-cookie"])
        _, headers, _, _ = call(self.gate, path="/api/modules", token=token)
        self.assertNotIn("set-cookie", headers)

    def test_an_unpaired_phone_reaches_nothing(self):
        for path in ("/", "/api/modules", "/index.html"):
            status, _, _, reached = call(self.gate, path=path)
            self.assertEqual(status, 401, path)
            self.assertFalse(reached, path)
        status, _, _, reached = call(self.gate, path="/api/modules", token="made-up")
        self.assertEqual(status, 401)

    def test_a_used_code_doesnt_pair_again(self):
        code = self.phones.start_pairing("192.168.1.20")
        call(self.gate, path="/pair", query=f"code={code}".encode())
        status, _, _, _ = call(self.gate, path="/pair", query=f"code={code}".encode())
        self.assertEqual(status, 403)

    def test_a_paired_phone_reads(self):
        token = self.paired()
        for path in ("/", "/api/modules", "/api/connections", "/api/m/gex/snapshot", "/api/license"):
            status, _, body, reached = call(self.gate, path=path, token=token)
            self.assertEqual((status, reached), (200, True), path)
        status, _, body, reached = call(self.gate, path="/api/viewer", token=token)
        self.assertEqual(json.loads(body)["phone"], True)
        self.assertFalse(reached)

    def test_a_phone_changes_nothing(self):
        token = self.paired()
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            for path in ("/api/m/ai/ask", "/api/m/chat/messages", "/api/chart/settings", "/api/phone"):
                status, _, _, reached = call(self.gate, method=method, path=path, token=token)
                self.assertEqual((status, reached), (403, False), (method, path))

    def computer(self):
        code = self.phones.start_pairing("192.168.1.20")
        status, headers, body, reached = call(self.gate, path="/pair",
                                              query=f"code={code}&kind=computer&name=office%3Cpc%3E".encode())
        self.assertEqual((status, reached), (200, False))
        self.assertNotIn("set-cookie", headers)
        return json.loads(body)["token"]

    def test_a_computer_pairs_with_the_same_code_and_gets_its_token_back(self):
        token = self.computer()
        listed = self.phones.listed()[0]
        self.assertEqual((listed["name"], listed["kind"]), ("Computer: officepc", "computer"))
        status, _, _, reached = call(self.gate, path="/api/m/flow/minutes", token=token)
        self.assertEqual((status, reached), (200, True))

    def test_a_computer_changes_the_recorder_and_nothing_else(self):
        token = self.computer()
        for path in ("/api/m/recorder/symbols", "/api/m/recorder/hours", "/api/m/gex/watch"):
            status, _, _, reached = call(self.gate, method="PUT", path=path, token=token)
            self.assertEqual((status, reached), (200, True), path)
        for path in ("/api/m/ai/chat", "/api/chart/settings", "/api/phone", "/api/connections/x"):
            status, _, _, reached = call(self.gate, method="PUT", path=path, token=token)
            self.assertEqual((status, reached), (403, False), path)
        # A phone may not, even on the recorder.
        phone = self.paired()
        status, _, _, reached = call(self.gate, method="PUT", path="/api/m/recorder/symbols", token=phone)
        self.assertEqual((status, reached), (403, False))
        self.assertEqual(self.phones.listed()[1]["kind"], "phone")

    def test_the_computers_setup_is_out_of_reach(self):
        token = self.paired()
        for path in ("/api/connections/setup", "/api/about/diagnostics", "/api/updates",
                     "/api/license/callback", "/api/phone", "/api/phone/x", "/api/tape/upload"):
            status, _, _, reached = call(self.gate, path=path, token=token)
            self.assertEqual((status, reached), (403, False), path)

    def test_premium_only(self):
        token = self.paired()
        self.premium = False
        status, _, _, reached = call(self.gate, path="/api/modules", token=token)
        self.assertEqual((status, reached), (403, False))
        code = self.phones.start_pairing("192.168.1.20")
        status, _, _, _ = call(self.gate, path="/pair", query=f"code={code}".encode())
        self.assertEqual(status, 403)

    def test_no_websockets(self):
        sent, reached = call(self.gate, path="/ws", token=self.paired(), scope_type="websocket")
        self.assertEqual(sent[0]["type"], "websocket.close")
        self.assertFalse(reached)


# -- the QR code --------------------------------------------------------------
# Read back the way a scanner would: the format bits, then the codewords in
# placement order, de-interleaved into blocks whose Reed-Solomon syndromes
# must all be zero, then the text. (Also checked against segno's grids for
# versions 1 to 10 and every mask when written.)

def _format(grid):
    a = [grid[i][8] for i in range(6)] + [grid[7][8], grid[8][8], grid[8][7]] + \
        [grid[8][14 - i] for i in range(9, 15)]
    n = len(grid)
    b = [grid[8][n - 1 - i] for i in range(8)] + [grid[n - 15 + i][8] for i in range(8, 15)]
    to_int = lambda bits: sum(int(v) << i for i, v in enumerate(bits))
    return to_int(a), to_int(b)


def _read(grid, ver, mask):
    g = qr._Grid(ver)
    g.function_patterns()
    n, bits, right = len(grid), [], len(grid) - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(n):
            for j in range(2):
                x = right - j
                y = n - 1 - vert if (right + 1) & 2 == 0 else vert
                if not g.fixed[y][x]:
                    bits.append(int(grid[y][x] ^ qr._MASKS[mask](x, y)))
        right -= 2
    return [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits) - 7, 8)]


def _syndromes_zero(block, ecc_len):
    alpha = 1
    for _ in range(ecc_len):
        acc = 0
        for c in block:
            acc = qr._gf_mul(acc, alpha) ^ c
        if acc:
            return False
        alpha = qr._gf_mul(alpha, 2)
    return True


class QrTest(unittest.TestCase):
    TEXTS = ["http://192.168.1.20:8788/pair?code=" + "A" * 22,
             "http://100.101.102.103:8788/pair?code=Zq9-_abcdefghijklmnop", "hi", "x" * 120, "y" * 200]

    def check(self, text, mask=None):
        grid = qr.encode(text, mask=mask)
        n = len(grid)
        ver = (n - 17) // 4
        self.assertTrue(all(len(row) == n for row in grid))
        fa, fb = _format(grid)
        self.assertEqual(fa, fb)
        found = (fa ^ 0x5412) >> 10
        self.assertEqual(found >> 3, 0, "level M")
        if mask is not None:
            self.assertEqual(found & 7, mask)
        words = _read(grid, ver, found & 7)
        blocks_n, ecc = qr._BLOCKS[ver], qr._ECC_PER_BLOCK[ver]
        raw = qr._raw_modules(ver) // 8
        short_n, short_len = blocks_n - raw % blocks_n, raw // blocks_n
        lens = [short_len + (0 if i < short_n else 1) for i in range(blocks_n)]
        data_lens = [ln - ecc for ln in lens]
        blocks = [[] for _ in lens]
        k = 0
        for i in range(max(data_lens)):
            for j in range(blocks_n):
                if i < data_lens[j]:
                    blocks[j].append(words[k]); k += 1
        for i in range(ecc):
            for j in range(blocks_n):
                blocks[j].append(words[k]); k += 1
        for blk in blocks:
            self.assertTrue(_syndromes_zero(blk, ecc), (text[:10], ver, mask))
        data = [w for b, dl in zip(blocks, data_lens) for w in b[:dl]]
        bits = "".join(f"{w:08b}" for w in data)
        self.assertEqual(bits[:4], "0100")
        count_len = 8 if ver <= 9 else 16
        count = int(bits[4:4 + count_len], 2)
        body = bits[4 + count_len:4 + count_len + count * 8]
        self.assertEqual(bytes(int(body[i:i + 8], 2) for i in range(0, len(body), 8)).decode(), text)

    def test_scanners_read_back_the_text(self):
        for text in self.TEXTS:
            self.check(text)
            for mask in range(8):
                self.check(text, mask)

    def test_the_smallest_version_that_fits(self):
        self.assertEqual(len(qr.encode("hi")), 21)
        self.assertEqual(len(qr.encode(self.TEXTS[0])), 33)   # version 4
        with self.assertRaises(ValueError):
            qr.encode("z" * 300)


if __name__ == "__main__":
    unittest.main()
