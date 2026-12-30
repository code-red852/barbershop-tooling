"""Installs Audiveris for the app when the machine has none.

Hosts like Streamlit Community Cloud only offer apt packages, and Audiveris
isn't one.  Its project publishes Debian packages that bring their own Java,
so the app can unpack one into the user's cache folder, without root.  The
release is pinned, and its checksum is verified before anything in it runs.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

VERSION = "5.6.2"
_URL = ("https://github.com/Audiveris/audiveris/releases/download/"
        f"{VERSION}/Audiveris-{VERSION}-ubuntu22.04-x86_64.deb")
_SHA256 = "a3b7c1456d77ab078459a3d18746776616d61601d489d4749a65ee1ea192dd15"
_LAUNCHER = "opt/audiveris/bin/Audiveris"
_NETWORK_TIMEOUT_S = 60


def _home() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(cache) / "barbershop-tooling" / f"audiveris-{VERSION}"


def find_audiveris() -> str | None:
    """Path of the Audiveris to run: the machine's own, or the one unpacked here."""
    own = shutil.which("audiveris") or shutil.which("Audiveris")
    if own:
        return own
    unpacked = _home() / _LAUNCHER
    return str(unpacked) if unpacked.exists() else None


def can_install() -> bool:
    """The release is built for 64-bit Intel Linux and is unpacked with dpkg."""
    return (platform.system() == "Linux" and platform.machine() == "x86_64"
            and shutil.which("dpkg-deb") is not None)


def install_audiveris() -> str:
    """Download and unpack Audiveris unless it's there; the path to run."""
    found = find_audiveris()
    if found:
        return found
    if not can_install():
        raise RuntimeError("Audiveris can only be set up automatically on 64-bit Debian or Ubuntu.")

    home = _home()
    home.parent.mkdir(parents=True, exist_ok=True)
    # Unpacked aside and moved into place, so a cut-off install is never used.
    with tempfile.TemporaryDirectory(prefix="audiveris-", dir=home.parent) as tmp:
        package = Path(tmp) / "audiveris.deb"
        _download(package)
        unpacked = Path(tmp) / "root"
        result = subprocess.run(["dpkg-deb", "-x", str(package), str(unpacked)],
                                capture_output=True, text=True)
        if result.returncode != 0 or not (unpacked / _LAUNCHER).exists():
            raise RuntimeError(f"Audiveris could not be unpacked: {result.stderr.strip()[-500:]}")
        try:
            unpacked.rename(home)
        except OSError:
            if not (home / _LAUNCHER).exists():     # not just another session being faster
                raise
    return str(home / _LAUNCHER)


def _download(target: Path) -> None:
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(_URL, timeout=_NETWORK_TIMEOUT_S) as response, target.open("wb") as out:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
    except OSError as e:
        raise RuntimeError(f"Audiveris could not be downloaded: {e}") from e
    if digest.hexdigest() != _SHA256:
        raise RuntimeError("The Audiveris download doesn't match its known checksum, so it wasn't used.")


def omr_environment() -> dict[str, str]:
    """Environment for Audiveris, pointing it at the installed OCR languages.

    Without them it reads no lyrics and can take their letters for dynamics.
    """
    env = dict(os.environ)
    if not env.get("TESSDATA_PREFIX"):
        languages = sorted(Path("/usr/share/tesseract-ocr").glob("*/tessdata/eng.traineddata"))
        if languages:
            env["TESSDATA_PREFIX"] = str(languages[-1].parent)
    return env
