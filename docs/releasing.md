# Releasing a version

How a new version gets to everyone: built by GitHub, signed on the
maintainer's computer, published on GitHub, and offered by every installed
app (server/updates.py).

## 1. Bump the version

In `core/version.py`, raise `VERSION` and set `RELEASED` to today. Commit
("Version 0.9.78: ...") and push.

## 2. Tag it: GitHub builds the installers

```
git tag -a v0.9.78 -m "Open Dashboard 0.9.78"
git push origin v0.9.78
```

The Build workflow (`.github/workflows/build.yml`) tests, builds and checks
Windows, the Mac and Linux, and makes a **draft** release with
`OpenDashboard-<version>-Windows-Setup.exe`, `-Mac-Apple-Silicon.dmg`,
`-Linux-Ubuntu-Mint.deb` and `-Linux-Other.tar.gz`. About 25 minutes.

## 3. Write the notes

On the Releases page, edit the draft. The app shows its **What's new**
section (Markdown "- " lists and **bold**; up to 4,000 characters), so start
the notes with:

```
## What's new
- ...
```

## 4. Sign it for the apps' updates

```
python packaging/release.py v0.9.78
```

It downloads the draft's installers, checks them, and adds
`OpenDashboard-update-<platform>.txt` for each system: a manifest naming the
installer by size and SHA-256, signed with the release key from
`~/OpenDashboard-release-keys`. The key never leaves this computer. Run it
after editing the notes (it copies them in); run it again if you change them.

`--dry-run` shows what it would sign. `--channel beta` signs it for the copies
set to the beta channel instead (publish the version's release as a
pre-release first). `--r2` also publishes to the Cloudflare bucket where
versions up to 0.9.77 look: use it until those copies have updated.

## 5. Publish

Publish the draft on GitHub, with **Set as the latest release** ticked.
Installed apps offer it within six hours, or at their next start. Check that
the release's tag reads `v0.9.78`, not `untagged-...`.

## Without GitHub

`python packaging/build.py --installer` builds on your own system, and
`packaging/publish.py` publishes one installer to the Cloudflare bucket the
older way.
