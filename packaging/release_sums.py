"""Sign and verify the checksums of the Linux downloads.

    python packaging/release_sums.py sign   --private release.key --folder signed
    python packaging/release_sums.py verify --folder downloaded [--public release.pub]

``sign`` writes ``SHA256SUMS-linux`` (the usual format: ``sha256sum -c SHA256SUMS-linux`` checks it) for
the pixelRef-v*-linux-* files in the folder, and ``SHA256SUMS-linux.sig``, a base64 Ed25519 signature made
with the application release key. ``verify`` checks the signature with the key embedded in the app, then
that every listed file is there and unchanged, and that no Linux download is unlisted.

Windows archives have a signed manifest instead (sign_release.py), which the app checks before it installs
an update. These signatures start from a different prefix, so one can never be used as the other.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: E402

from pixelref.core.updates.discovery import LINUX_PATTERN  # noqa: E402
from pixelref.core.updates.inventory import file_sha256  # noqa: E402
from pixelref.core.updates.verification import RELEASE_TRUST  # noqa: E402

DOMAIN = b"pixelref-linux-checksums-v1\n"
SUMS, SIGNATURE = "SHA256SUMS-linux", "SHA256SUMS-linux.sig"
LINE = re.compile(r"^([0-9a-f]{64})  ([^/\\]+)$")


def downloads(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if LINUX_PATTERN.match(p.name))


def sign(folder: Path, private: Path) -> None:
    files = downloads(folder)
    if not files:
        raise SystemExit(f"FAILED: no Linux downloads in {folder}")
    key = serialization.load_pem_private_key(private.read_bytes(), None)
    sums = "".join(f"{file_sha256(path)}  {path.name}\n" for path in files).encode("ascii")
    (folder / SUMS).write_bytes(sums)
    (folder / SIGNATURE).write_bytes(base64.b64encode(key.sign(DOMAIN + sums)) + b"\n")
    print(f"signed {', '.join(path.name for path in files)}")


def verify(folder: Path, keys: list[bytes]) -> None:
    try:
        sums = (folder / SUMS).read_bytes()
        signature = base64.b64decode((folder / SIGNATURE).read_bytes().strip(), validate=True)
    except (OSError, binascii.Error) as exc:
        raise SystemExit(f"FAILED: {exc}") from None
    for key in keys:
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(signature, DOMAIN + sums)
            break
        except InvalidSignature:
            continue
    else:
        raise SystemExit(f"FAILED: {SUMS} is not signed by a trusted release key")
    listed = {}
    for line in sums.decode("ascii").splitlines():
        match = LINE.match(line)
        if not match:
            raise SystemExit(f"FAILED: unreadable line in {SUMS}: {line!r}")
        listed[match[2]] = match[1]
    if set(listed) != {path.name for path in downloads(folder)}:
        raise SystemExit(f"FAILED: the Linux downloads in {folder} are not the ones that were signed")
    for name, expected in listed.items():
        if file_sha256(folder / name) != expected:
            raise SystemExit(f"FAILED: {name} was changed after it was signed")
        print(f"OK: {name}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sign")
    s.add_argument("--private", type=Path, default=os.environ.get("PIXELREF_RELEASE_KEY_FILE"))
    s.add_argument("--folder", type=Path, required=True)
    v = sub.add_parser("verify")
    v.add_argument("--public", type=Path, help="base64 public key file to trust instead of the embedded key")
    v.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "sign":
        if not args.private:
            raise SystemExit("no private key: pass --private or set PIXELREF_RELEASE_KEY_FILE")
        sign(args.folder, Path(args.private))
    else:
        trusted = [key.public_key for key in RELEASE_TRUST.keys if key.id not in RELEASE_TRUST.revoked]
        verify(args.folder, [base64.b64decode(args.public.read_text().strip())] if args.public else trusted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
