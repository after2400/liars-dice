import contextlib
import logging
import os
import sys
import sysconfig
from collections.abc import Iterable
from typing import Set

from game.components.exceptions import SecurityViolation

logger = logging.getLogger(__name__)

# The audit hook, once installed, is process-global and permanent — that's
# the point (a malicious bot can't remove it). But that also means it would
# otherwise fire for perfectly legitimate subprocess/socket use elsewhere in
# the *same process* (e.g. validate_player.py's sandboxing, or any other test
# in a shared pytest session) long after a game has finished. _enforcing
# scopes actual blocking to the window where a player's algo() is on the
# stack, so the hook only ever penalizes player code.
_enforcing = False

# sys.addaudithook cannot be undone and stacks a new hook on every call, so
# installation must happen at most once per process no matter how many entry
# points (game_orchestrator, player loading, ...) call secure_environment.
_hook_installed = False


@contextlib.contextmanager
def enforce():
    """Marks the enclosed block as player-controlled code subject to the
    forbidden-syscall audit hook."""
    global _enforcing
    previous = _enforcing
    _enforcing = True
    try:
        yield
    finally:
        _enforcing = previous


class SecurityManager:
    """Handles runtime hardening via a process-wide audit hook."""

    # Every entry here must correspond to a real CPython audit event (see
    # sys.audit / PEP 578). "os.write", "os.setuid", "os.setgid" and
    # "socket.create_connection" are *not* real audit events and never fire —
    # verified empirically; don't add entries back without checking they
    # actually trigger via sys.addaudithook.
    FORBIDDEN_EVENTS: Set[str] = {
        "os.system",
        "subprocess.Popen",
        "socket.connect",
        "socket.sendto",
    }

    @staticmethod
    def _audit_handler(event: str, args: tuple):
        if _enforcing and event in SecurityManager.FORBIDDEN_EVENTS:
            raise SecurityViolation(f"Forbidden syscall {event} detected")

    @classmethod
    def install_audit_hooks(cls):
        """Installs the system audit hook to monitor forbidden events. Idempotent —
        the hook is added to the process exactly once, however many times called."""
        global _hook_installed
        if _hook_installed:
            return
        try:
            sys.addaudithook(cls._audit_handler)
            _hook_installed = True
            logger.info("Security audit hooks installed successfully.")
        except Exception as e:
            logger.error(f"Failed to install audit hooks: {e}")


def secure_environment():
    """Initializes the security fortress."""
    SecurityManager.install_audit_hooks()


# --- worker lockdown ---
#
# enforce() above is a switch, for player code that shares a process with the
# engine. A worker exists only to run one player, so its guard has no off switch:
# it covers import, __init__, algo(), whatever runs while the result is converted,
# and any code the player leaves behind to run later.
#
# This raises the cost of an escape; it does not make one impossible. It runs in the
# player's own process. What keeps credentials safe is that they are never in the
# same job as a player (.github/workflows/run-season.yml).

# Starting processes, killing them, or using the network. No player does these by
# accident, so they expel. "ctypes.dlopen" is not here: some stdlib modules load it.
_EXPEL_EVENTS: frozenset[str] = frozenset(
    {
        "os.exec",
        "os.fork",
        "os.forkpty",
        "os.kill",
        "os.killpg",
        "os.posix_spawn",
        "os.spawn",
        "os.system",
        "pty.spawn",
        "socket.bind",
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyaddr",
        "socket.gethostbyname",
        "socket.sendmsg",
        "socket.sendto",
        "subprocess.Popen",
    }
)

# Refused, but no worse than a crash: the turn costs a die, as any exception does.
_BLOCKED_EVENTS: frozenset[str] = frozenset(
    {
        "_thread.start_joinable_thread",
        "_thread.start_new_thread",
        "gc.get_objects",
        "gc.get_referents",
        "gc.get_referrers",
        "mmap.__new__",
        "pickle.find_class",
        "signal.pthread_kill",
        "sys.addaudithook",
        "sys.setprofile",
        "sys.settrace",
    }
)
_BLOCKED_PREFIXES: tuple[str, ...] = (
    "ctypes.",
    "fcntl.",
    "os.",
    "resource.",
    "shutil.",
    "socket.",
    "tempfile.",
)

# Reads are held to a list of places instead: importing a stdlib module looks for
# its file and lists its directory.
_LISTING_EVENTS: frozenset[str] = frozenset({"os.listdir", "os.scandir"})
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


class BlockedAccess(SecurityViolation, PermissionError):
    """Refused by the worker's guard.

    Also a PermissionError, because that is how library code expects a refused
    file to look (the import system falls back on it, for one).
    """


def _readable_roots() -> set[str]:
    package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    roots = {
        package_dir,
        sys.prefix,
        sys.base_prefix,
        sysconfig.get_path("stdlib"),
        sysconfig.get_path("platstdlib"),
    }
    return {os.path.realpath(root) for root in roots if root}


def lock_down(readable_files: Iterable[str]) -> list[str]:
    """Install the worker's guard. Permanent: nothing here can be undone.

    Player code may read the Python installation, the `game` package and
    `readable_files`. It may write nothing.

    Returns a list that receives the name of each expelling event attempted, so the
    caller learns of one even if the player caught the exception.
    """
    realpath, fspath, fsdecode, sep = os.path.realpath, os.fspath, os.fsdecode, os.sep
    root_prefixes = tuple(root.rstrip(sep) + sep for root in _readable_roots())
    files = frozenset(realpath(path) for path in readable_files)
    expel_events, blocked_events = _EXPEL_EVENTS, _BLOCKED_EVENTS
    blocked_prefixes, listing_events = _BLOCKED_PREFIXES, _LISTING_EVENTS
    write_flags = _WRITE_FLAGS
    violations: list[str] = []

    def may_read(path) -> bool:
        if isinstance(path, int):
            return False  # an already-open descriptor: not ours to hand over
        resolved = realpath(fsdecode(fspath(path)))
        return resolved in files or (resolved + sep).startswith(root_prefixes)

    def guard(event: str, args: tuple) -> None:
        if event == "open":
            path, _mode, flags = args
            if flags & write_flags or not may_read(path):
                raise BlockedAccess("Players may not open this file")
        elif event in expel_events:
            violations.append(event)
            raise SecurityViolation(f"Forbidden operation: {event}")
        elif event in listing_events:
            if not may_read(args[0] if args[0] is not None else "."):
                raise BlockedAccess("Players may not list this directory")
        elif event in blocked_events or event.startswith(blocked_prefixes):
            raise BlockedAccess(f"Players may not use {event}")

    _remove_threads()
    sys.addaudithook(guard)
    return violations


def _remove_threads() -> None:
    """Make starting a thread fail. Python 3.11 doesn't report it to audit hooks."""
    import _thread
    import threading

    def refuse(*args, **kwargs):
        raise BlockedAccess("Players may not start threads")

    for module in (_thread, threading):
        for name in (
            "start_new",
            "start_new_thread",
            "start_joinable_thread",
            "_start_new_thread",
            "_start_joinable_thread",
        ):
            if hasattr(module, name):
                setattr(module, name, refuse)
