"""
-----------
- ports.py -
-----------

A free port for a test server, picked below the kernel's own ephemeral range (so neither a
server that asks for port 0 nor an outgoing connection can ever take it) and kept for this test
process with a lock file: another worker, another test run on the machine, and this process
itself never get the same port twice.
"""

# System Imports
import fcntl
import os
import socket
from pathlib import Path
from typing import Final

_LOWEST: Final[int] = 20000
_DEFAULT_RANGE_START: Final[int] = 32768
_RANGE_FILE: Final[Path] = Path("/proc/sys/net/ipv4/ip_local_port_range")
# (A fixed folder, not `tempfile.gettempdir()`: conftest gives each test its own `TMPDIR`, and a
# process a test starts gets it too, so parent and child would hold different lock files.)
LOCK_DIR: Final[Path] = Path("/tmp") / f"udl-test-ports-{os.getuid()}"  # noqa: S108

# The open lock files (the flock stays held while the descriptor is open, until this process
# ends); a port in here is never given again in this process.
_HELD: dict[int, int] = {}


def _range_start() -> int:
    """The start of the kernel's ephemeral range, or the usual default without the file."""
    try:
        return int(_RANGE_FILE.read_text().split()[0])
    except OSError, IndexError, ValueError:
        return _DEFAULT_RANGE_START


def _can_bind(port: int) -> bool:
    """Whether `127.0.0.1:port` can be bound right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _try_lock(port: int) -> int | None:
    """The open descriptor holding the port's lock, or None if another process holds it."""
    path = LOCK_DIR / str(port)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def free_port() -> int:
    """A free port below the kernel's ephemeral range, reserved for this process.

    It checks that the port can be bound now and holds a lock file for it (in a folder under
    /tmp) for as long as this process runs. Raises RuntimeError when none is left."""
    start = _range_start()
    LOCK_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    for port in range(_LOWEST, start):
        if port in _HELD:
            continue
        fd = _try_lock(port)
        if fd is None:
            continue
        if not _can_bind(port):
            os.close(fd)
            continue
        _HELD[port] = fd
        return port
    raise RuntimeError(
        f"no free port left on 127.0.0.1 between {_LOWEST} and {start - 1}: "
        "all are in use or reserved"
    )
