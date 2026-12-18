"""Rebuilds the Map tab's company list, modules/map/companies.json: which
companies the index holds, each one's sector and its rough size.

    python -m tools.map_list.build

Run it before a release; the index changes a few names a quarter. It reads

  - the membership, names and sectors from Wikipedia's "List of S&P 500
    companies" (the page's source text), and
  - each company's market value from the Yahoo connector
    (connectors/free_delayed.py), rounded to two figures: it only sets how
    big a bubble is drawn, and is kept as a size, not a quote.

Nothing else in the app goes to either for this: members' copies read the
file. It prints what joined and left since the last build, and refuses to
write a list that looks wrong (too few names, a sector missing).
"""

import json
import re
import sys
from datetime import date
from pathlib import Path

import requests

from connectors.free_delayed import FreeDelayedConnector

OUT = Path(__file__).resolve().parents[2] / "modules" / "map" / "companies.json"
PAGE = "https://en.wikipedia.org/w/index.php?title=List_of_S%26P_500_companies&action=raw"
SECTORS = 11


def plain(cell: str) -> str:
    """A table cell's text: comments, templates and links taken off."""
    cell = re.sub(r"<!--.*?-->", "", cell, flags=re.S)
    cell = re.sub(r"\{\{[^|}]*\|([^|}]*)(\|[^}]*)?\}\}", r"\1", cell)
    cell = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", cell)
    return cell.strip().lstrip("|").strip()


def members(text: str) -> list[tuple[str, str, str]]:
    """(symbol, name, sector) for each row of the page's first table."""
    out = []
    for chunk in text.split("|}")[0].split("\n|-")[1:]:
        cells = []
        for line in chunk.strip().split("\n"):
            if line.startswith("|"):
                cells += [plain(c) for c in line[1:].split("||")]
        cells = [c for c in cells if c]
        if len(cells) >= 3 and re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", cells[0]):
            out.append((cells[0], cells[1], cells[2]))
    return out


def two_figures(value: float) -> float:
    """A market value in billions of dollars, to two figures."""
    return float(f"{value / 1e9:.2g}")


def main() -> int:
    res = requests.get(PAGE, headers={"User-Agent": "map-list-build/1.0"}, timeout=30)
    res.raise_for_status()
    rows = members(res.text)
    sectors = {r[2] for r in rows}
    if not 490 <= len(rows) <= 520 or len(sectors) != SECTORS:
        print(f"refusing: {len(rows)} companies in {len(sectors)} sectors doesn't look like the list")
        return 1
    board = FreeDelayedConnector({}).quote_board([r[0] for r in rows])
    # A company listed under two share classes (Alphabet's A and C) is in
    # twice, each carrying the whole company's value: shared between them.
    base = [re.sub(r"\s*\(Class [A-Z]\)$", "", name) for _, name, _ in rows]
    companies, unsized = [], []
    for (symbol, name, sector), company in zip(rows, base):
        cap = (board.get(symbol) or {}).get("market_cap")
        if not cap:
            unsized.append(symbol)
            continue
        companies.append([symbol, name, sector, two_figures(cap / base.count(company))])
    if len(unsized) > 5:
        print(f"refusing: no size for {len(unsized)} companies ({', '.join(unsized[:10])}...)")
        return 1
    before = set()
    if OUT.exists():
        before = {c[0] for c in json.loads(OUT.read_text(encoding="utf-8"))["companies"]}
    now = {c[0] for c in companies}
    lines = ",\n".join("  " + json.dumps(c, ensure_ascii=False) for c in companies)
    OUT.write_text(f'{{"as_of": "{date.today().isoformat()}", "companies": [\n{lines}\n]}}\n',
                   encoding="utf-8", newline="\n")
    print(f"{len(companies)} companies in {len(sectors)} sectors -> {OUT}")
    if before:
        print("joined:", ", ".join(sorted(now - before)) or "none")
        print("left:", ", ".join(sorted(before - now)) or "none")
    if unsized:
        print("left out, no size:", ", ".join(unsized))
    return 0


if __name__ == "__main__":
    sys.exit(main())
