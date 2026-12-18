"""Publish a build to the license service's bucket:  python packaging/publish.py --notes "What's new"

The older way, where versions up to 0.9.77 look for updates. Releases now go
out on GitHub (docs/releasing.md, packaging/release.py, whose --r2 also does
this for every system).

Puts this version's installer (build/installer/, from build.py --installer)
in the license service's R2 bucket, then a manifest naming it, signed with
the release key (packaging/make_release_key.py). From then on every
installed app that looks (server/updates.py) offers the version. The
installer goes up first and the manifest last, so no app is ever pointed at
a file that isn't there; afterwards both are read back from the service
and checked as an app would.

    --notes TEXT        what's new, shown in the app (Markdown: "- " lists, **bold**)
    --notes-file PATH   the same, from a file
    --channel beta      for the copies set to [updates] channel = "beta" only;
                        publish again without it to give everyone the build
    --file PATH --platform mac|linux
                        a build made on another system and copied here
    --dry-run           show the manifest; upload nothing

Needs Node (npx wrangler, signed in to the Cloudflare account, as for
deploying license-service/) and the release key on this PC.
"""

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "packaging"))

from core import ed25519  # noqa: E402
from core.version import VERSION  # noqa: E402
from make_release_key import FOLDER as KEY_FOLDER, read_key  # noqa: E402
from server import updates  # noqa: E402
from server.license import SERVICE_URL  # noqa: E402

BUCKET = "open-dashboard-updates"
NAMES = {"windows": "OpenDashboard-{v}-Windows-Setup.exe", "mac": "OpenDashboard-{v}-Mac-Apple-Silicon.dmg",
         "linux": "OpenDashboard-{v}-Linux-Other.tar.gz"}


def put(name: str, path: Path, content_type: str) -> None:
    npx = shutil.which("npx")
    if not npx:
        sys.exit("npx isn't on the PATH: install Node, as for deploying license-service/")
    cmd = [npx, "wrangler", "r2", "object", "put", f"{BUCKET}/{name}", "--file", str(path),
           "--content-type", content_type, "--remote"]
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=REPO / "license-service")


def read_back(platform: str, channel: str, manifest: str, sha256: str) -> None:
    """What an app would get, checked as it would."""
    import requests

    base = f"{SERVICE_URL}/update/{platform}/"
    got = requests.get(base + channel, timeout=30)
    if got.status_code != 200 or got.text.strip() != manifest:
        sys.exit(f"the service doesn't serve the manifest: HTTP {got.status_code}")
    m = updates.read_manifest(got.text, updates.PUBLIC_KEY, platform)
    digest = hashlib.sha256()
    with requests.get(base + m["file"], timeout=60, stream=True) as res:
        if res.status_code != 200:
            sys.exit(f"the service doesn't serve {m['file']}: HTTP {res.status_code}")
        for chunk in res.iter_content(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != sha256:
        sys.exit(f"{m['file']} from the service isn't the file that was uploaded")
    print(f"read back from {base}: the manifest verifies and the installer matches")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    notes = p.add_mutually_exclusive_group()
    notes.add_argument("--notes", default="")
    notes.add_argument("--notes-file", type=Path)
    p.add_argument("--channel", choices=updates.CHANNELS, default=updates.CHANNELS[0])
    p.add_argument("--file", type=Path)
    p.add_argument("--platform", choices=sorted(NAMES), default=updates.PLATFORM)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    name = NAMES[args.platform].format(v=VERSION)
    # Absolute: the upload runs from license-service/, not from here.
    path = (args.file or REPO / "build" / "installer" / name).resolve()
    if not path.is_file():
        sys.exit(f"no installer at {path}: python packaging/build.py --installer")
    if path.name != name:
        sys.exit(f"{path.name} isn't version {VERSION}'s {args.platform} build ({name})")
    try:
        secret = read_key()
    except (OSError, ValueError, KeyError):
        sys.exit(f"no release key in {KEY_FOLDER}: restore it from your backup "
                 "(a new one from make_release_key.py isn't the key the installed apps trust)")
    if ed25519.public_key(secret) != updates.PUBLIC_KEY:
        sys.exit(f"the key in {KEY_FOLDER} isn't the one the installed apps trust (server/updates.py PUBLIC_KEY)")

    text = args.notes_file.read_text(encoding="utf-8") if args.notes_file else args.notes
    if len(text) > updates.NOTES_MAX:
        sys.exit(f"the notes are {len(text)} characters; the app shows {updates.NOTES_MAX}")
    sha256 = updates.file_sha256(path)
    fields = {"platform": args.platform, "version": VERSION, "released": date.today().isoformat(),
              "file": name, "size": path.stat().st_size, "sha256": sha256, "notes": text.strip()}
    manifest = updates.make_manifest(secret, fields)
    if updates.read_manifest(manifest, updates.PUBLIC_KEY, args.platform) is None:
        sys.exit("the manifest wouldn't be accepted by the app; nothing uploaded")
    print(f"version {VERSION} for {args.platform}, channel {args.channel}: {name}, "
          f"{fields['size'] / 1e6:.1f} MB, sha256 {sha256}")
    if args.dry_run:
        print(manifest)
        return

    put(f"{args.platform}/{name}", path, "application/octet-stream")
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "manifest.txt"
        file.write_text(manifest, encoding="ascii")
        put(f"{args.platform}/{args.channel}", file, "text/plain")
    read_back(args.platform, args.channel, manifest, sha256)
    print(f"published: apps on the {args.channel} channel offer {VERSION} within "
          f"{updates.CHECK_EVERY_S // 3600} hours, or at their next start")


if __name__ == "__main__":
    main()
