"""THIRD-PARTY-NOTICES.txt: the licenses of everything the app bundles.

Run by packaging/build.py with the build's own Python, so it describes exactly
the packages that ship: those in the lock (requirements-lock.txt, or
requirements-lock-mac.txt on a Mac, requirements-lock-linux.txt on Linux; not
the build tools), plus Python itself.

    python packaging/notices.py <out file>

Every license and copyright line is kept. What is left out, and why:

  - Python's "A. History of the software": background, not terms.
  - Python's Tcl/Tk, Tix and HTML Library terms: they cover tkinter and IDLE,
    which the build leaves out (NOT_STDLIB in OpenDashboard.spec; build.py's
    check fails a bundle with Tcl/Tk in it).
    On a Mac, python.org's Python keeps the terms of what it bundles in its
    documentation instead, which leaves Tcl/Tk out already. On Linux the
    system's Python bundles nothing (it uses the system's libraries, which the
    build leaves out of the app too: OpenDashboard.spec), and its LICENSE.txt
    is Python's terms alone.
  - Repeats: the Apache License 2.0 terms are printed once, and
    typing_extensions' copy of Python's license points to Python's.

A package whose wheel carries no license file gets one from
packaging/licenses/<name>.txt, copied from its project's repository; one with
neither stops the build.
"""

import re
import sys
from importlib import metadata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LICENSES = REPO / "packaging" / "licenses"
# LICENSE, LICENSE.txt, LICENSE-MIT, COPYING.rst..., not a file that only starts
# so (pyobjc-core's test module copying.cpython-311-darwin.so).
LICENSE_FILE = re.compile(r"(^|/)(LICEN[CS]E|COPYING|NOTICE|AUTHORS)([-._ ][^/.]*)?(\.(txt|md|rst))?$", re.I)
RULE = "=" * 72

# The page's own libraries (web/vendor/<folder>/, each with its LICENSE):
# name, version, license and home.
WEB_VENDOR = REPO / "web" / "vendor"
WEB_LIBRARIES = {"lightweight-charts": ("TradingView Lightweight Charts", "5.2.1", "Apache-2.0",
                                        "https://github.com/tradingview/lightweight-charts")}

# Where a package's own metadata gets its license wrong (packaging/licenses/).
LICENSE_NAME = {"proxy_tools": "BSD; its package metadata says MIT"}
# MPL asks that a binary's recipients be told where the source is (MPL-2.0
# 3.2), and so does the LGPL (2.1, section 6): pycairo, PyGObject on Linux.
SOURCE_NOTE = "Used unmodified. Its source code is available at {home}"

# The Apache License 2.0 terms, from the title through the appendix when there
# is one: printed once, each copy replaced by a pointer to it.
# requests' copy stops at the end of section 9, before that line.
APACHE = re.compile(r"[ \t]*Apache License\s+Version 2\.0, January 2004.*?"
                    r"of your accepting any such warranty or additional liability\."
                    r"(\s+END OF TERMS AND CONDITIONS(\s+APPENDIX: How to apply the Apache License.*?"
                    r"limitations under the License\.)?)?",
                    re.S)
APACHE_POINTER = "[The Apache License, Version 2.0: its full text is under \"Apache License 2.0\" at the end.]"
# Tcl/Tk's terms in Python's LICENSE.txt start here and run to its end.
TCL = "This software is copyrighted by the Regents of the University of\nCalifornia"


def lock() -> Path:
    """The pinned packages the build installs (packaging/build.py)."""
    if sys.platform == "darwin":
        return REPO / "requirements-lock-mac.txt"
    if sys.platform.startswith("linux"):
        return REPO / "requirements-lock-linux.txt"
    return REPO / "requirements-lock.txt"


def shipped() -> list[str]:
    """The package names in the lock that apply on this system."""
    here = {"darwin": ("darwin",), "linux": ("linux",)}.get(sys.platform, ("win32", "Windows"))
    names = []
    for line in lock().read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if not line or line.startswith("-"):
            continue
        req, _, marker = line.partition(";")
        if marker and not any(h in marker for h in here):
            continue
        names.append(re.split(r"[=<>~!\[ ]", req.strip(), 1)[0])
    return names


def license_texts(dist) -> list[tuple[str, str]]:
    out = []
    for f in dist.files or []:
        if LICENSE_FILE.search(str(f).replace("\\", "/")):
            try:
                out.append((str(f), f.read_text(encoding="utf-8").strip()))
            except (OSError, UnicodeDecodeError):
                pass
    return out


def without_history(text: str) -> str:
    """Python's license from "B. Terms and conditions" on."""
    at = text.find("B. TERMS AND CONDITIONS")
    return text[at:] if at > 0 else text


def python_license() -> str:
    # Beside python.exe on Windows; in lib/python3.x/ in python.org's Mac
    # Python and the system's on Linux.
    path = next((p for p in (Path(sys.base_prefix) / "LICENSE.txt",
                             Path(sys.base_prefix) / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}"
                             / "LICENSE.txt") if p.exists()), Path(sys.base_prefix) / "LICENSE.txt")
    if not path.exists():
        sys.exit(f"no {path}: Python's license must ship with the app")
    text = without_history(path.read_text(encoding="utf-8", errors="replace"))
    if sys.platform == "darwin":
        return text.strip() + "\n\n\n" + mac_incorporated()
    at = text.find(TCL)
    if sys.platform.startswith("linux") and at < 0:
        return text.strip()
    if at < 0:
        sys.exit("Python's LICENSE.txt has changed: find its Tcl/Tk terms again (packaging/notices.py)")
    return text[:at].strip()


def mac_incorporated() -> str:
    """python.org's Mac Python: its LICENSE.txt is Python's terms only, and the
    terms of what it bundles (OpenSSL among them) are in its documentation's
    "Licenses and Acknowledgements for Incorporated Software", which has no
    Tcl/Tk part to leave out."""
    path = Path(sys.base_prefix) / "Resources" / "English.lproj" / "Documentation" / "_sources" / "license.rst.txt"
    if not path.exists():
        sys.exit(f"no {path}: the terms of what Python bundles must ship with the app")
    text = path.read_text(encoding="utf-8", errors="replace")
    at = text.find("Licenses and Acknowledgements for Incorporated Software")
    if at < 0 or "Regents of the University of" in text[at:]:
        sys.exit("Python's license.rst.txt has changed: find its incorporated software again (packaging/notices.py)")
    # Sphinx roles (:mod:`ssl`, :file:`x`) read as plain names.
    return re.sub(r":\w+:`~?([^`<]*?)\s*(?:<[^>]*>)?`", r"\1", text[at:]).strip()


def squash(text: str) -> str:
    return " ".join(text.split())


def main(out: Path) -> None:
    python = python_license()
    apache = []          # the first full copy of the Apache terms
    apache_users = []

    def unrepeat(name: str, text: str) -> str:
        def pointer(m):
            # The fullest copy (with the appendix) is the one printed.
            if not apache or len(m.group(0)) > len(apache[0]):
                apache[:] = [m.group(0).strip("\n")]
            apache_users.append(name)
            return APACHE_POINTER
        return APACHE.sub(pointer, text)

    index, sections, missing = [f"Python {sys.version.split()[0]}  (PSF-2.0)"], [], []
    sections.append(f"{RULE}\nPython {sys.version.split()[0]}\n{RULE}\n" + unrepeat("Python (its OpenSSL)", python))
    for name in sorted(shipped(), key=str.lower):
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
            continue
        meta = dist.metadata
        summary = LICENSE_NAME.get(meta["Name"]) or meta.get("License-Expression") \
            or (meta.get("License") or "").split("\n")[0][:120]
        if not summary:
            summary = ", ".join(c.split(" :: ")[-1] for c in meta.get_all("Classifier") or []
                                if c.startswith("License ::"))
        home = meta.get("Home-page") or next((u.split(",", 1)[1].strip() for u in meta.get_all("Project-URL") or []
                                              if "," in u), "")
        texts = [text for _, text in license_texts(dist)]
        own = LICENSES / f"{meta['Name']}.txt"
        if own.exists():
            texts = [f"(from {home or 'its repository'})\n\n" + own.read_text(encoding="utf-8").strip()]
        if not texts:
            sys.exit(f"{meta['Name']} carries no license file: add packaging/licenses/{meta['Name']}.txt "
                     "from its repository")
        body = []
        for text in texts:
            # Only a word-for-word copy of Python's terms is pointed to.
            if "B. TERMS AND CONDITIONS" in text and squash(python).startswith(squash(without_history(text))):
                body.append("The same license as Python's, above.")
            else:
                body.append(unrepeat(meta["Name"], text))
        if summary.startswith(("MPL", "LGPL", "GNU LESSER")):
            body.append(SOURCE_NOTE.format(home=home))
        title = f"{meta['Name']} {dist.version}" + (f"  ({summary})" if summary else "")
        index.append(title)
        sections.append(f"{RULE}\n{title}" + (f"\n{home}" if home else "") + f"\n{RULE}\n" + "\n\n".join(body))
    for folder, (name, version, summary, home) in WEB_LIBRARIES.items():
        text = (WEB_VENDOR / folder / "LICENSE").read_text(encoding="utf-8")
        title = f"{name} {version}  ({summary})"
        index.append(title)
        sections.append(f"{RULE}\n{title}\n{home}\n{RULE}\n" + unrepeat(name, text))
    if missing:
        sys.exit("not installed, so no notice: " + ", ".join(missing))
    if apache:
        sections.append(f"{RULE}\nApache License 2.0\nused by {', '.join(apache_users)}\n{RULE}\n{apache[0]}")

    head = ("Open Dashboard includes the following third-party software. Each is\n"
            "used under its own license, reproduced below.\n\n" + "\n".join("  " + i for i in index))
    out.write_text("\n\n\n".join([head] + sections) + "\n", encoding="utf-8")
    print(f"notices: {len(index)} components -> {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
