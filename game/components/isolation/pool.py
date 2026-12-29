"""Parent-side manager for one isolated worker per player.

Owns spawn, per-turn request/response with a wall-clock timeout enforced by
external kill(), and respawn so a single misbehaving bot never wedges the series.
Also owns the limits across turns: a player that uses up its time or its restarts
is benched, and loses its remaining turns without costing the others any more time.
"""

import multiprocessing as mp
import sys
import time

from game.components.isolation import protocol
from game.components.isolation.env import spawning_environment
from game.components.isolation.worker import WorkerConfig, worker_main

_CTX = mp.get_context("spawn")

# A turn that times out costs the whole series the timeout plus a restart.
_MAX_RESPAWNS = 20


class _Worker:
    def __init__(self, cfg: WorkerConfig, timeout_s: float):
        self.cfg = cfg
        # Bootstrap-handshake budget. Reused from the pool's per-turn timeout: it's
        # already the "how long may one misbehaving bot stall us" budget the rest
        # of the pool enforces, and import + __init__ should comfortably fit
        # inside a single turn timeout, so a second knob isn't needed here.
        self.timeout_s = timeout_s
        self.ready = False
        # Bootstrap handshake payload: ("ready", name, avatar) as reported by
        # worker_main, captured before the parent's authoritative display name
        # overwrites the instance's .name. None until a successful handshake.
        self.ready_info = None
        # Name of the forbidden operation attempted while loading, if any.
        self.violation = None
        self.benched = False
        self.respawns = 0
        self.time_used_s = 0.0
        self._spawn()

    def _spawn(self):
        self.ready = False
        self.ready_info = None
        self.parent_conn, child_conn = _CTX.Pipe()
        self.proc = _CTX.Process(target=worker_main, args=(child_conn, self.cfg), daemon=True)
        with spawning_environment():
            self.proc.start()
        # Close our (parent-side) copy of the child's pipe end now. If the child
        # dies before sending "ready" (exception at import time, exception in
        # __init__, etc.) this was the last reference to that write end held
        # outside the child process, so the child's exit closes it for good and
        # reading from parent_conn raises EOFError immediately instead of blocking
        # forever waiting for a message that will never arrive.
        child_conn.close()
        try:
            # Bound the handshake so a bot that HANGS during bootstrap (rather
            # than crashing outright, e.g. an __init__ with `while True: pass`)
            # is also caught instead of wedging the pool forever.
            if not self.parent_conn.poll(self.timeout_s):
                self._kill_proc()
                return
            info = protocol.decode_ready(self.parent_conn.recv_bytes(protocol.MAX_READY_BYTES))
        except (EOFError, OSError, protocol.ProtocolError):
            self._kill_proc()
            return
        if info[0] == "violation":
            self.violation = info[1]
            self._kill_proc()
            return
        self.ready_info = info
        self.ready = True

    def _kill_proc(self):
        try:
            self.proc.kill()
        except (ProcessLookupError, OSError):
            pass
        self.proc.join()

    def kill_and_respawn(self):
        self._kill_proc()
        self.respawns += 1
        if self.respawns > _MAX_RESPAWNS:
            self.bench(f"restarted more than {_MAX_RESPAWNS} times")
            return
        self._spawn()

    def bench(self, reason: str):
        """Stop running this player for the rest of the pool's life."""
        self.benched = True
        self.ready = False
        self._kill_proc()
        print(
            f"[WARNING] {self.cfg.player_class}: {reason} — out for the rest of this series",
            file=sys.stderr,
        )

    def shutdown(self):
        if self.ready:
            try:
                self.parent_conn.send(None)
            except (BrokenPipeError, OSError):
                pass
        self.proc.join(timeout=1)
        if self.proc.is_alive():
            self.proc.kill()
            self.proc.join()


class WorkerPool:
    def __init__(
        self,
        configs: list[WorkerConfig],
        timeout_s: float,
        time_budget_s: float | None = None,
    ):
        """`time_budget_s` limits each player's total over the pool's life; None is no limit."""
        self.timeout_s = timeout_s
        self.time_budget_s = time_budget_s
        self.workers = [_Worker(c, timeout_s) for c in configs]
        # Stable name -> index mapping, fixed once at construction time from
        # `configs` (never from a caller's mutable player list). Callers that
        # reshuffle their own player list across games in a series (as
        # game_orchestrator does) must key pool.call() by this mapping, not by
        # a live list position, or a turn can get silently routed to the
        # wrong player's worker.
        self.name_to_index = {c.name: i for i, c in enumerate(configs)}

    def call(self, index: int, turn: tuple):
        w = self.workers[index]
        if w.benched:
            return protocol.WORKER_ERROR
        started = time.monotonic()
        try:
            return self._call(w, turn)
        finally:
            w.time_used_s += time.monotonic() - started
            if (
                self.time_budget_s is not None
                and w.time_used_s > self.time_budget_s
                and not w.benched
            ):
                w.bench(f"used its {self.time_budget_s:.0f}s of playing time")

    def _call(self, w: _Worker, turn: tuple):
        if not w.ready and w.violation is None:
            # Give a worker that failed to bootstrap exactly one respawn
            # attempt before penalising this call -- a transient failure
            # shouldn't permanently sideline the bot, but a bot that never
            # comes up must not hang or crash the caller either.
            w.kill_and_respawn()
        if w.violation is not None:
            return protocol.VIOLATION
        if not w.ready:
            return protocol.WORKER_ERROR
        try:
            w.parent_conn.send(turn)
            if not w.parent_conn.poll(self.timeout_s):
                w.kill_and_respawn()
                return protocol.WORKER_ERROR
            return protocol.decode_result(w.parent_conn.recv_bytes(protocol.MAX_RESULT_BYTES))
        except (EOFError, OSError, protocol.ProtocolError):
            w.kill_and_respawn()
            return protocol.WORKER_ERROR

    def close(self):
        for w in self.workers:
            w.shutdown()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
