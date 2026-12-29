"""Decide which environment variables a player's process may see.

Environment variables are inherited across `spawn`, so without this a worker would
see whatever its parent does. The list says what is allowed rather than what looks
like a secret: a secret under a name nobody thought of is dropped as well.
"""

import contextlib
import os
import threading
from collections.abc import Iterator, Mapping, MutableMapping

# What Python and the OS need to start a process. Nothing here is specific to CI.
_ALLOWED = frozenset(
    {
        "HOME",
        "LANG",
        "LANGUAGE",
        "PATH",
        "SYSTEMROOT",
        "TEMP",
        "TERM",
        "TMP",
        "TMPDIR",
        "TZ",
        "VIRTUAL_ENV",
    }
)
_ALLOWED_PREFIXES = ("LC_", "PYTHON")

# What `uv run python -m game` needs on top, to start and to be configured. These
# reach the game process, never a player's worker.
_ALLOWED_FOR_GAME = frozenset(
    {
        "COLUMNS",
        "DRY_RUN",
        "LEADERBOARD_PATH",
        "LINES",
        "N_GAMES",
        "PLAYERS_DIR",
        "TODAY",
        "TOP_N",
    }
)
_ALLOWED_PREFIXES_FOR_GAME = ("UV_", "XDG_")

# Refused even when an allowed prefix matches (e.g. PYTHON_SERVICE_TOKEN).
_SECRET_SUFFIXES = ("_TOKEN", "_PAT", "_KEY", "_SECRET", "_PASSWORD", "_CREDENTIAL", "_CREDENTIALS")

_spawn_lock = threading.RLock()


def _worker_may_see(name: str) -> bool:
    if name.upper().endswith(_SECRET_SUFFIXES):
        return False
    return name in _ALLOWED or name.startswith(_ALLOWED_PREFIXES)


def _game_may_see(name: str) -> bool:
    if name.upper().endswith(_SECRET_SUFFIXES):
        return False
    return (
        _worker_may_see(name)
        or name in _ALLOWED_FOR_GAME
        or name.startswith(_ALLOWED_PREFIXES_FOR_GAME)
    )


def scrub_environment(environ: MutableMapping[str, str]) -> list[str]:
    """Delete every name a worker may not see, in place; return removed names sorted."""
    to_remove = [name for name in environ if not _worker_may_see(name)]
    for name in to_remove:
        del environ[name]
    return sorted(to_remove)


def game_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """The part of `environ` to start the game process with.

    Passing this to subprocess matters more than scrubbing afterwards: a process
    that was started without a value has no copy of it anywhere.
    """
    return {name: value for name, value in environ.items() if _game_may_see(name)}


@contextlib.contextmanager
def spawning_environment() -> Iterator[None]:
    """Reduce this process's own environment while it starts a worker, then restore it.

    multiprocessing has no way to pass an environment, so a worker starts with a
    copy of ours. scrub_environment() in the worker only edits that copy; this keeps
    the values out of it to begin with.
    """
    with _spawn_lock:
        held_back = {k: v for k, v in os.environ.items() if not _worker_may_see(k)}
        for name in held_back:
            del os.environ[name]
        try:
            yield
        finally:
            os.environ.update(held_back)
