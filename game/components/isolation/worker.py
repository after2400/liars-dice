"""Child-side entry point for an isolated player worker.

Bootstrap order is security-critical: everything the worker needs for itself comes
first, then the guard (security.lock_down), and only then any player code.
"""

import os
import random
import sys
import tempfile
import traceback
import types
from dataclasses import dataclass

from game.components.isolation import protocol
from game.components.isolation.env import scrub_environment

# Many times what any registered player uses; stops one from exhausting the machine.
_MAX_MEMORY_BYTES = 1024 * 1024 * 1024


@dataclass
class WorkerConfig:
    player_file: str  # absolute path to the player's .py (NOT a module name)
    player_class: str
    name: str  # final display name to reassign (parent sets this post-load)
    global_random_seed: bytes
    # shared_memory block name for the read-only bet-history/outcomes read-model
    # (game/components/isolation/readmodel.py). None means no read-model is
    # available and the worker falls back to empty history/outcomes — keeps
    # existing positional WorkerConfig(...) call sites (tests, older callers)
    # working without every one of them needing an update for this task.
    readmodel_name: str | None = None


def _build_context(turn, reader=None):
    from game.components.bets import Bet
    from game.components.context import GameContext, _ReadOnlySequence

    hand, prior_bet, total_dice, tier, round_players, log_len = turn
    pb = Bet(prior_bet[0], prior_bet[1], prior_bet[2]) if prior_bet is not None else None

    if reader is not None:
        bet_history = reader.bet_history_view(log_len)
        outcomes = reader.outcomes_view()
        stats = reader.stats_view()
    else:
        bet_history = _ReadOnlySequence([])
        outcomes = _ReadOnlySequence([])
        stats = None

    return GameContext(
        hand=list(hand),
        prior_bet=pb,
        total_dice=total_dice,
        bet_history=bet_history,
        outcomes=outcomes,
        stats=stats,
        tier=tier,
        round_players=list(round_players),
    )


def _limit_resources() -> None:
    """Cap this worker's memory and keep it to one process and thread.

    Best effort: not every platform supports it, and root ignores RLIMIT_NPROC.
    """
    try:
        import resource

        # Private memory, so the shared read-model block doesn't count towards it.
        resource.setrlimit(resource.RLIMIT_DATA, (_MAX_MEMORY_BYTES, _MAX_MEMORY_BYTES))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
    except (ImportError, AttributeError, ValueError, OSError):
        pass


def _load_player(cfg: WorkerConfig):
    # From source, never from __pycache__: what runs is what was validated.
    with open(cfg.player_file, "rb") as f:
        source = f.read()
    stem = os.path.basename(cfg.player_file)[:-3]
    module = types.ModuleType(stem)
    module.__file__ = cfg.player_file
    exec(compile(source, cfg.player_file, "exec"), module.__dict__)
    return getattr(module, cfg.player_class)()


def worker_main(conn, cfg: WorkerConfig):
    # 1. Drop what our inherited environment shouldn't hold FIRST.
    scrub_environment(os.environ)
    # 2. Work from an empty private directory rather than the checkout.
    workdir = tempfile.mkdtemp(prefix="ld-worker-")
    os.chdir(workdir)
    # 3. Seed this worker's global random (independent, deterministic per player).
    random.seed(cfg.global_random_seed)
    # 4. Do everything the guard would refuse us, before it goes on. The read-model
    #    is opened once, not per turn: each turn then only does offset reads.
    reader = None
    if cfg.readmodel_name is not None:
        from game.components.isolation.readmodel import ReadModelReader

        reader = ReadModelReader(cfg.readmodel_name)
    sys.dont_write_bytecode = True
    _limit_resources()

    # 5. From here on this process belongs to the player. The guard never comes off,
    #    so it also covers reading .name, converting a result and anything the player
    #    leaves running between turns.
    from game.components.security import lock_down

    violations = lock_down(readable_files=[cfg.player_file])
    try:
        player = _load_player(cfg)
        # The player's own name/avatar, which may be computed in __init__, before the
        # parent's authoritative display name replaces .name. Reported so a caller
        # without the live instance (game/validate.py's probe) can check them.
        ready = protocol.encode_ready(
            getattr(player, "name", None), getattr(player, "avatar", None)
        )
    except BaseException:
        if violations:
            conn.send_bytes(protocol.encode_violation(violations[0]))
        raise  # multiprocessing prints it to our inherited stderr
    if violations:  # attempted, and the exception swallowed
        conn.send_bytes(protocol.encode_violation(violations[0]))
        return
    player.name = cfg.name
    conn.send_bytes(ready)

    while True:
        turn = conn.recv()
        if turn is None:
            break
        try:
            result = protocol.encode_result(player.algo(_build_context(turn, reader)))
        except Exception:
            # Caught deliberately, so one bad turn doesn't kill the worker. Print it
            # ourselves, or it would vanish instead of reaching the parent's stderr.
            traceback.print_exc(file=sys.stderr)
            result = protocol.encode_result(protocol.WORKER_ERROR)
        if violations:
            result = protocol.encode_result(protocol.VIOLATION)
        conn.send_bytes(result)
