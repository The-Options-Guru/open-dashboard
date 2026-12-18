"""The Help tab's text (web/help.md) and the tabs' "?" buttons pointing into
it: each data-help (in a page, or set by a script) names a heading that's
there, as js/help.js ids them.

    python -m unittest discover -s tests -t .
"""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def slug(text: str) -> str:
    """js/help.js's slug: lowercase, runs of anything else as one dash."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def heading_ids(markdown: str) -> list[str]:
    """The ids js/help.js gives the headings: "# " a section, "## " within it."""
    ids, section = [], "help"
    for line in markdown.splitlines():
        m = re.match(r"^(#{1,3})\s+(.*)$", line)
        if not m:
            continue
        if len(m.group(1)) == 1:
            section = "help-" + slug(m.group(2))
            ids.append(section)
        else:
            ids.append(section + "-" + slug(m.group(2)))
    return ids


class Help(unittest.TestCase):
    def test_every_question_mark_opens_a_heading_that_is_there(self):
        ids = heading_ids((REPO / "web" / "help.md").read_text(encoding="utf-8"))
        self.assertEqual(len(ids), len(set(ids)), "two headings with the same id")
        pages = list((REPO / "web").rglob("*.html")) + list((REPO / "web").rglob("*.js")) \
            + list((REPO / "modules").rglob("*.html")) + list((REPO / "modules").rglob("*.js"))
        asked = {(p.relative_to(REPO).as_posix(), target) for p in pages
                 for target in re.findall(r'data-help"?(?:=|, )"([^"]+)"', p.read_text(encoding="utf-8"))}
        # And a script's ids passed on to make a "?" (indicators.js helped()):
        # every "help-..." string but the Help tab's own class names.
        classes = {"help-q", "help-link", "help-contents"}
        asked |= {(p.relative_to(REPO).as_posix(), target) for p in pages if p.suffix == ".js"
                  for target in re.findall(r'"(help-[a-z0-9-]+)"', p.read_text(encoding="utf-8"))
                  if target not in classes}
        self.assertTrue(asked, "no data-help anywhere: the test would prove nothing")
        for page, target in sorted(asked):
            self.assertIn(target, ids, f"{page}: no heading {target} in web/help.md")

    def test_the_ids(self):
        self.assertEqual(heading_ids("# Recorder\n\n## Stored tape\n\n# AI, local & cloud\n"),
                         ["help-recorder", "help-recorder-stored-tape", "help-ai-local-cloud"])


if __name__ == "__main__":
    unittest.main()
