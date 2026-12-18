"""Sign a GitHub release for the apps' updates:  python packaging/release.py v0.9.78

The Build workflow (.github/workflows/build.yml) makes a draft release from a
version tag, with the three systems' installers. This adds what lets the
installed apps update to it: for each system, a manifest naming that
system's installer by size and SHA-256, signed with the release key
(packaging/make_release_key.py), as OpenDashboard-update-<platform>.txt on
the release (server/updates.py reads it from the latest release). The key
stays on this PC: the installers are downloaded from the draft, checked and
signed here, and only the manifests go up.

Then publish the release on GitHub. Until it's published (and while the
repository is private) no app sees it.

    v0.9.78             the release's tag (default: this copy's version)
    --channel beta      sign it for the beta channel instead: the manifests go
                        on the "beta" pre-release, for copies set to
                        [updates] channel = "beta"; the installers stay on the
                        version's release, which must be published (a
                        pre-release is fine)
    --notes-file PATH   what the app shows as new (Markdown: "- " lists,
                        **bold**); default: the release's "What's new" section
    --r2                also publish to the license service's R2 bucket, where
                        versions up to 0.9.77 look (packaging/publish.py): the
                        bridge, until those copies have updated
    --dry-run           show the manifests; upload nothing

Needs the release key on this PC and a GitHub login with access to the
repository: GITHUB_TOKEN, else the one Git already has (git credential).
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "packaging"))

from core import ed25519  # noqa: E402
from core.version import VERSION  # noqa: E402
from make_release_key import FOLDER as KEY_FOLDER, read_key  # noqa: E402
from server import updates  # noqa: E402

GITHUB_REPO = "The-Options-Guru/open-dashboard"
API = f"https://api.github.com/repos/{GITHUB_REPO}"
UPLOADS = f"https://uploads.github.com/repos/{GITHUB_REPO}"
# Each system's installer on a release (packaging/build.py names them so).
NAMES = {"windows": "OpenDashboard-{v}-Windows-Setup.exe", "mac": "OpenDashboard-{v}-Mac-Apple-Silicon.dmg",
         "linux": "OpenDashboard-{v}-Linux-Other.tar.gz"}


def token() -> str:
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    got = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                         capture_output=True, text=True, cwd=REPO)
    found = re.search(r"^password=(.+)$", got.stdout, re.M)
    if not found:
        sys.exit("no GitHub login: set GITHUB_TOKEN, or push once so Git keeps one")
    return found.group(1).strip()


class GitHub:
    def __init__(self, tok: str):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})

    def call(self, method: str, url: str, **kw):
        res = self.s.request(method, url, timeout=60, **kw)
        if res.status_code >= 400:
            sys.exit(f"GitHub: {method} {url} answered {res.status_code}: {res.text[:300]}")
        return res.json() if res.content else None

    def release(self, tag: str) -> dict | None:
        """The release with this tag, drafts included (which /releases/tags/ leaves out)."""
        for page in range(1, 6):
            got = self.call("GET", f"{API}/releases", params={"per_page": 100, "page": page})
            for r in got:
                if r["tag_name"] == tag:
                    return r
            if len(got) < 100:
                return None
        return None

    def download(self, asset: dict, to: Path) -> None:
        # The asset's API address with octet-stream: GitHub redirects to its
        # storage, and requests drops the login on the way (another host).
        with self.s.get(asset["url"], headers={"Accept": "application/octet-stream"}, stream=True,
                        timeout=300) as res:
            if res.status_code != 200:
                sys.exit(f"couldn't download {asset['name']}: HTTP {res.status_code}")
            with open(to, "wb") as f:
                for chunk in res.iter_content(1 << 20):
                    f.write(chunk)

    def replace_asset(self, rel: dict, name: str, data: bytes) -> None:
        for a in rel["assets"]:
            if a["name"] == name:
                self.call("DELETE", f"{API}/releases/assets/{a['id']}")
        self.call("POST", f"{UPLOADS}/releases/{rel['id']}/assets", params={"name": name},
                  headers={"Content-Type": "text/plain"}, data=data)


def whats_new(body: str) -> str:
    """The release text's "What's new" section, else the whole, cut to what the app shows."""
    found = re.search(r"^##\s*What's new\s*$(.*?)(?=^##\s|\Z)", body or "", re.M | re.S)
    text = (found.group(1) if found else body or "").strip()
    return text[:updates.NOTES_MAX]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("tag", nargs="?", default=f"v{VERSION}")
    p.add_argument("--channel", choices=updates.CHANNELS, default=updates.CHANNELS[0])
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--r2", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    if not re.match(r"^v\d+(\.\d+){1,3}$", args.tag):
        sys.exit(f"{args.tag} isn't a version tag like v0.9.78")
    version = args.tag[1:]

    try:
        secret = read_key()
    except (OSError, ValueError, KeyError):
        sys.exit(f"no release key in {KEY_FOLDER}: restore it from your backup "
                 "(a new one from make_release_key.py isn't the key the installed apps trust)")
    if ed25519.public_key(secret) != updates.PUBLIC_KEY:
        sys.exit(f"the key in {KEY_FOLDER} isn't the one the installed apps trust (server/updates.py PUBLIC_KEY)")

    gh = GitHub(token())
    rel = gh.release(args.tag)
    if rel is None:
        sys.exit(f"no release tagged {args.tag}: push the tag and let the Build workflow make the draft")
    notes = args.notes_file.read_text(encoding="utf-8").strip() if args.notes_file else whats_new(rel["body"])
    if len(notes) > updates.NOTES_MAX:
        sys.exit(f"the notes are {len(notes)} characters; the app shows {updates.NOTES_MAX}")
    if args.channel == "beta":
        target = gh.release(updates.BETA_TAG)
        if target is None and not args.dry_run:
            target = gh.call("POST", f"{API}/releases", json={
                "tag_name": updates.BETA_TAG, "target_commitish": rel["target_commitish"],
                "name": "Beta channel", "prerelease": True,
                "body": "The beta channel's update manifests. The installers are on each version's release."})
        if rel["draft"] and not args.dry_run:
            print(f"note: {args.tag} is still a draft; beta copies can't download it until it's published")
    else:
        target = rel

    signed = {}
    with tempfile.TemporaryDirectory() as tmp:
        for platform, pattern in NAMES.items():
            name = pattern.format(v=version)
            asset = next((a for a in rel["assets"] if a["name"] == name), None)
            if asset is None:
                sys.exit(f"{args.tag} has no {name}: did the {platform} build finish?")
            path = Path(tmp) / name
            print(f"downloading {name} ({asset['size'] / 1e6:.0f} MB)", flush=True)
            gh.download(asset, path)
            if path.stat().st_size != asset["size"]:
                sys.exit(f"{name} came down at {path.stat().st_size} bytes, not {asset['size']}")
            sha256 = updates.file_sha256(path)
            fields = {"platform": platform, "version": version, "released": date.today().isoformat(),
                      "file": name, "size": asset["size"], "sha256": sha256, "notes": notes}
            manifest = updates.make_manifest(secret, fields)
            if updates.read_manifest(manifest, updates.PUBLIC_KEY, platform) is None:
                sys.exit(f"the {platform} manifest wouldn't be accepted by the app; nothing uploaded")
            signed[platform] = (manifest, path, sha256)
            print(f"  {platform}: sha256 {sha256}")

        if args.dry_run:
            for platform, (manifest, _, _) in signed.items():
                print(f"{updates.manifest_name(platform)}: {manifest}")
            return
        for platform, (manifest, _, _) in signed.items():
            gh.replace_asset(target, updates.manifest_name(platform), manifest.encode("ascii"))
        print(f"signed {args.tag} for the {args.channel} channel: "
              f"{', '.join(updates.manifest_name(p) for p in signed)} on {target['html_url']}")

        if args.r2:
            import publish
            for platform, (manifest, path, sha256) in signed.items():
                publish.put(f"{platform}/{path.name}", path.resolve(), "application/octet-stream")
                with tempfile.TemporaryDirectory() as t2:
                    file = Path(t2) / "manifest.txt"
                    file.write_text(manifest, encoding="ascii")
                    publish.put(f"{platform}/{args.channel}", file, "text/plain")
                publish.read_back(platform, args.channel, manifest, sha256)
            print("also published to the R2 bucket, for copies up to 0.9.77")

    if rel["draft"] and args.channel == "latest":
        print(f"next: publish the release on GitHub ({rel['html_url']}); apps offer it within "
              f"{updates.CHECK_EVERY_S // 3600} hours of that, or at their next start")


if __name__ == "__main__":
    main()
