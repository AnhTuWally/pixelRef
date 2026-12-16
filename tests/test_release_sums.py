"""packaging/release_sums.py: the signed checksums published with the Linux downloads."""

from __future__ import annotations

import subprocess
import sys

from harness import ROOT, tmp_dir

NAMES = ("pixelRef-v1.2.0-linux-x64.AppImage", "pixelRef-v1.2.0-linux-x64.tar.gz")


def tool(script: str, *args: object) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "packaging" / script), *map(str, args)],
                          capture_output=True, text=True, timeout=60)


def test_checksums_are_signed_and_any_change_is_caught():
    keys, folder = tmp_dir(), tmp_dir()
    private, public = keys / "release.key", keys / "release.pub"
    assert tool("sign_release.py", "generate-key", "--private", private, "--public", public).returncode == 0
    for name in NAMES:
        (folder / name).write_bytes(name.encode())
    (folder / "pixelRef-v1.2.0-windows-x64.zip").write_bytes(b"has its own manifest")
    signed = tool("release_sums.py", "sign", "--private", private, "--folder", folder)
    assert signed.returncode == 0, signed.stderr

    def verify(*extra: object) -> subprocess.CompletedProcess:
        return tool("release_sums.py", "verify", "--folder", folder, *extra)

    good = verify("--public", public)
    assert good.returncode == 0 and all(f"OK: {name}" in good.stdout for name in NAMES), good.stderr
    assert "not signed by a trusted" in verify().stderr  # the app's own key didn't sign these

    (folder / NAMES[0]).write_bytes(b"tampered")
    assert "was changed" in verify("--public", public).stderr
    (folder / NAMES[0]).unlink()
    assert "not the ones" in verify("--public", public).stderr
    (folder / NAMES[0]).write_bytes(NAMES[0].encode())
    (folder / "pixelRef-v1.2.0-linux-arm64.tar.gz").write_bytes(b"unlisted")
    assert "not the ones" in verify("--public", public).stderr
    (folder / "pixelRef-v1.2.0-linux-arm64.tar.gz").unlink()
    sums = folder / "SHA256SUMS-linux"
    sums.write_bytes(sums.read_bytes().replace(b"a", b"b"))
    assert "not signed by a trusted" in verify("--public", public).stderr
