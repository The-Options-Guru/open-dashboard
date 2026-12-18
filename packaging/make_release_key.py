"""Make the release key, once, outside the repo:

    python packaging/make_release_key.py [folder]

Writes release_key.jwk to `folder` (default: OpenDashboard-release-keys in
your home folder) and prints the public key for server/updates.py's
PUBLIC_KEY. It never overwrites a key: the installed apps trust only the
key they shipped with, so a new one means every member installs by hand
once more.

This key signs what the app's updater will install (packaging/publish.py).
It is not the license service's key and never goes to Cloudflare: someone
with the Cloudflare account alone can't hand members an update. Keep the
folder backed up (a password manager is a good place) and out of git, chat
and email.
"""

import base64
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import ed25519  # noqa: E402

FOLDER = Path.home() / "OpenDashboard-release-keys"
NAME = "release_key.jwk"


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def read_key(folder: Path = FOLDER) -> bytes:
    """The private key's 32 bytes. Raises OSError when there is none."""
    d = json.loads((folder / NAME).read_text(encoding="utf-8"))["d"]
    return base64.urlsafe_b64decode(d + "=" * (-len(d) % 4))


def main() -> None:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else FOLDER
    if (folder / NAME).exists():
        seed = read_key(folder)
        print(f"A key is already in {folder}; leaving it as it is.")
    else:
        folder.mkdir(parents=True, exist_ok=True)
        seed = secrets.token_bytes(32)
        (folder / NAME).write_text(json.dumps({"kty": "OKP", "crv": "Ed25519", "d": b64url(seed),
                                               "x": b64url(ed25519.public_key(seed))}), encoding="utf-8")
        print(f"Made a new key in {folder}")
    print(f'PUBLIC_KEY = bytes.fromhex("{ed25519.public_key(seed).hex()}")')


if __name__ == "__main__":
    main()
