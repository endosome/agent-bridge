"""The alien channel is a native program, `alien` (see alien/). This module only
finds it, by its hash, and steps aside: no Python is on the path of a line.

The program is kept under ~/.cache/agent-bridge/, named by the start of its
SHA-256, so its path stays the same and an agent can call it for every line. The
name is short, as an agent pays for it each time; the whole hash is checked."""
import hashlib
import os
import platform
import sys
import tempfile
import urllib.request
from pathlib import Path

from .core import BridgeError

# Of the published program. A release builds it from a tagged commit, and a
# later commit writes both here, so that a push to main never runs a program
# that was not built and tested first. Empty until the first release.
RELEASE = ""
SHA256 = ""
URL = "https://github.com/endosome/agent-bridge/releases/download/{}/alien-x86_64-linux"
MAX_SIZE = 32 * 1024 * 1024
BUILDS = ("alien/target/x86_64-unknown-linux-musl/release/alien",
          "alien/target/release/alien")
BUILD_IT = ("Build it in a checkout with: cargo build --release --manifest-path "
            "alien/Cargo.toml (or set $AGENT_BRIDGE_ALIEN_BIN to a built one).")


def _digest(path: Path) -> str:
    total = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 16), b""):
            total.update(block)
    return total.hexdigest()


def _cache() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache")
    path = Path(base) / "agent-bridge"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid():
        raise BridgeError(f"{path} belongs to another user.")
    return path


def _install(data: bytes) -> Path:
    """Put the program in the cache under its hash, whole or not at all."""
    digest = hashlib.sha256(data).hexdigest()
    target = _cache() / f"alien-{digest[:16]}"
    if target.is_file() and not target.is_symlink() and _digest(target) == digest:
        return target
    handle, partial = tempfile.mkstemp(dir=str(target.parent), prefix="part-")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.chmod(partial, 0o700)
        os.replace(partial, target)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)
    return target


def _built(root: Path):
    """The newest build of this checkout, if there is one of this user's."""
    found = [root / name for name in BUILDS]
    found = [p for p in found if p.is_file() and p.stat().st_uid == os.getuid()]
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def _download() -> Path:
    if not SHA256:
        raise BridgeError("No alien program has been published yet. " + BUILD_IT)
    if platform.machine() not in ("x86_64", "AMD64"):
        raise BridgeError(f"The published program is for x86_64 only. {BUILD_IT}")
    target = _cache() / f"alien-{SHA256[:16]}"
    if target.is_file() and not target.is_symlink() and _digest(target) == SHA256:
        return target
    print("Fetching the alien program.", file=sys.stderr, flush=True)
    try:
        with urllib.request.urlopen(URL.format(RELEASE), timeout=60) as response:
            data = response.read(MAX_SIZE + 1)
    except (OSError, ValueError) as error:
        raise BridgeError(f"Download failed ({type(error).__name__}). {BUILD_IT}") from None
    # Whatever served it, only these bytes are ever run.
    if len(data) > MAX_SIZE or hashlib.sha256(data).hexdigest() != SHA256:
        raise BridgeError("The downloaded program is not the published one. Not run.")
    return _install(data)


def program(root: Path = None) -> Path:
    """The program to run, installed under its hash."""
    if not sys.platform.startswith("linux"):
        raise BridgeError("The alien channel runs on Linux only.")
    root = root or Path(__file__).resolve().parent.parent
    chosen = os.environ.get("AGENT_BRIDGE_ALIEN_BIN")
    local = Path(chosen) if chosen else _built(root)
    if local is None:
        return _download()
    try:
        data = local.read_bytes()
    except OSError as error:
        raise BridgeError(f"Cannot read {local}: {error.strerror}.") from None
    return _install(data)


def environment() -> dict:
    """The program needs neither of the bridge's other secrets."""
    secret = ("AGENT_BRIDGE_TOKEN", "AGENT_BRIDGE_TAILCAT_ADDR")
    return {k: v for k, v in os.environ.items() if k not in secret}


def start(arguments) -> int:
    """Become `alien side`. Relative paths mean what they meant to the caller,
    not to the launcher, which has changed directory."""
    path = str(program())
    caller = os.environ.get("BRIDGE_CALLER_DIR")
    if caller:
        try:
            os.chdir(caller)
        except OSError:
            raise BridgeError("The directory this was started in is gone.") from None
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execve(path, [path, "side", *arguments], environment())
    except OSError as error:
        raise BridgeError(f"Cannot run {path}: {error.strerror}.") from None
    return 1        # not reached
