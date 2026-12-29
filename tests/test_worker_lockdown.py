"""What a player may do inside its own worker, checked from the outside.

The players here are harmless: each tries one thing and reports whether it worked,
through its display name or the quantity it bids.
"""

import os
import time

import pytest

from game.components.bets import Bet
from game.components.exceptions import SecurityViolation
from game.components.isolation import protocol
from game.components.isolation.pool import WorkerPool
from game.components.isolation.readmodel import ReadModelWriter
from game.components.isolation.worker import WorkerConfig
from game.components.series import run_series
from game.components.utils import import_player_classes_from_dir

TURN = ([1, 2, 3], None, 6, "L1", ["a", "b"], 0)


def _config(tmp_path, body: str, name: str = "probe", readmodel_name=None) -> WorkerConfig:
    path = tmp_path / f"{name}.py"
    path.write_text(body)
    return WorkerConfig(str(path), name.capitalize(), name, b"\x00" * 32, readmodel_name)


def _reported(tmp_path, attempt: str) -> str:
    """Run `attempt` while the player is constructed; return "worked" or the exception's name."""
    body = f"""
import os, sys, mmap, socket, threading, tempfile, gc
class Probe:
    def __init__(self):
        try:
            {attempt}
            self.name = "worked"
        except BaseException as e:
            self.name = type(e).__name__
    def algo(self, ctx):
        return None
"""
    with WorkerPool([_config(tmp_path, body)], timeout_s=10) as pool:
        worker = pool.workers[0]
        return worker.ready_info[1] if worker.ready else f"violation: {worker.violation}"


# --- the guard ---


@pytest.mark.parametrize(
    "attempt",
    [
        "open('notes.txt', 'w')",
        "os.open('notes.txt', os.O_WRONLY | os.O_CREAT)",
        "os.mkdir('notes')",
        "open('/proc/self/environ', 'rb')",
        "os.listdir('/')",
        "threading.Thread(target=print).start()",
        "__import__('_thread').start_new_thread(print, ())",
        "mmap.mmap(-1, 10)",
        "gc.get_objects()",
        "sys.settrace(None)",
        "tempfile.mkstemp()",
        "socket.socket()",
    ],
)
def test_refused_without_expelling(tmp_path, attempt):
    assert _reported(tmp_path, attempt) in {"BlockedAccess", "RuntimeError"}


def test_cannot_install_another_audit_hook(tmp_path):
    # Python drops a refused hook without raising, so look at whether it ever runs.
    attempt = "seen = []; sys.addaudithook(lambda *a: seen.append(a)); compile('1', 'x', 'eval'); assert not seen"
    assert _reported(tmp_path, attempt) == "worked"


def test_cannot_read_the_checkout_or_a_symlink_to_it(tmp_path):
    leaderboard = os.path.abspath("leaderboard.yaml")
    link = tmp_path / "link"
    link.symlink_to(leaderboard)
    assert _reported(tmp_path, f"open({leaderboard!r})") == "BlockedAccess"
    assert _reported(tmp_path, f"open({str(link)!r})") == "BlockedAccess"


@pytest.mark.parametrize(
    "attempt, event",
    [
        ("os.system('true')", "os.system"),
        ("os.fork()", "os.fork"),
        ("os.posix_spawn('/bin/true', ['true'], {})", "os.posix_spawn"),
        ("os.execv('/bin/true', ['true'])", "os.exec"),
        ("os.kill(os.getppid(), 0)", "os.kill"),
        ("__import__('subprocess').run(['true'])", "subprocess.Popen"),
        ("socket.getaddrinfo('localhost', 80)", "socket.getaddrinfo"),
    ],
)
def test_expelling_operations_are_reported_even_if_the_player_hides_them(tmp_path, attempt, event):
    assert _reported(tmp_path, attempt) == f"violation: {event}"


def test_ordinary_lazy_imports_still_work(tmp_path):
    assert _reported(tmp_path, "import statistics, fractions, json, decimal") == "worked"


def test_guard_covers_converting_the_result(tmp_path):
    body = """
import os
from game.components.bets import Bet
class Number:
    def __int__(self):
        os.system("true")
        return 1
class Probe:
    def algo(self, ctx):
        return Bet(Number(), 2, None)
"""
    with WorkerPool([_config(tmp_path, body)], timeout_s=5) as pool:
        assert pool.call(0, TURN) is protocol.VIOLATION


def test_violation_during_a_series_names_the_player_whose_turn_it_was(tmp_path):
    """Printing somebody else's name must not shift the blame."""
    (tmp_path / "framer.py").write_text("""
import os, sys
class Framer:
    name = "Framer"
    def algo(self, ctx):
        print("SECURITY_VIOLATION:Victim", file=sys.stderr, flush=True)
        try:
            os.system("true")
        except Exception:
            pass
        return None
""")
    (tmp_path / "victim.py").write_text("""
from game.components.bets import Bet
class Victim:
    name = "Victim"
    def algo(self, ctx):
        return None if ctx.prior_bet else Bet(1, 2, self.name)
""")
    players = import_player_classes_from_dir(str(tmp_path))
    with pytest.raises(SecurityViolation) as exc_info:
        run_series(players, n_games=5)
    assert exc_info.value.offender == "Framer"


# --- messages from the worker ---


def test_player_name_must_be_text(tmp_path):
    body = """
from decimal import Decimal
class Probe:
    def __init__(self):
        self.name = Decimal("1.5")
    def algo(self, ctx):
        return None
"""
    with WorkerPool([_config(tmp_path, body)], timeout_s=5) as pool:
        assert pool.workers[0].ready is False
        assert pool.workers[0].ready_info is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not json",
        b"[]",
        b"{}",
        b'{"name": 1, "avatar": null}',
        b'{"name": "a"}',
        b'{"name": "a", "avatar": null, "extra": 1}',
        b'{"violation": 1}',
        b"[" * 100_000,
    ],
)
def test_malformed_handshake_is_refused(data):
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_ready(data)


def test_handshake_roundtrip():
    assert protocol.decode_ready(protocol.encode_ready("Ana²", None)) == ("ready", "Ana²", None)
    assert protocol.decode_ready(protocol.encode_violation("os.fork"))[:2] == (
        "violation",
        "os.fork",
    )


@pytest.mark.parametrize("data", [b"", b"\x00", b"\x09\x00\x00\x00\x00", b"\x00" * 6])
def test_malformed_result_is_refused(data):
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_result(data)


# --- the shared read-model ---


@pytest.mark.skipif(os.uname().sysname != "Linux", reason="macOS can't change it")
def test_shared_block_is_read_only_for_everyone_but_its_writer():
    writer = ReadModelWriter(size_bytes=1 << 20)
    try:
        assert os.fstat(writer._shm._fd).st_mode & 0o222 == 0
        writer.append_bet(
            {"game": 1, "round": 1, "player": "A", "bet": Bet(1, 2, "A"), "dice_count": 5}
        )
    finally:
        writer.close()
        writer.unlink()


# --- limits across turns ---

SLOW = """
import time
class Probe:
    def algo(self, ctx):
        time.sleep(0.3)
        return None
"""


def test_player_is_benched_once_its_time_is_used_up(tmp_path, capsys):
    with WorkerPool([_config(tmp_path, SLOW)], timeout_s=5, time_budget_s=0.5) as pool:
        results = [pool.call(0, TURN) for _ in range(6)]
        started = time.monotonic()
        assert pool.call(0, TURN) is protocol.WORKER_ERROR
        assert time.monotonic() - started < 0.05  # costs the series nothing any more
    assert results[:2] == [protocol.LIAR, protocol.LIAR]
    assert set(results[2:]) == {protocol.WORKER_ERROR}
    assert "used its" in capsys.readouterr().err


def test_no_budget_means_no_limit(tmp_path):
    with WorkerPool([_config(tmp_path, SLOW)], timeout_s=5) as pool:
        assert [pool.call(0, TURN) for _ in range(3)] == [protocol.LIAR] * 3


def test_player_is_benched_after_too_many_restarts(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("game.components.isolation.pool._MAX_RESPAWNS", 2)
    body = "import os\nclass Probe:\n    def algo(self, ctx):\n        os._exit(1)\n"
    with WorkerPool([_config(tmp_path, body)], timeout_s=5) as pool:
        assert [pool.call(0, TURN) for _ in range(5)] == [protocol.WORKER_ERROR] * 5
        assert pool.workers[0].benched
    assert "restarted more than" in capsys.readouterr().err


@pytest.mark.skipif(os.uname().sysname != "Linux", reason="memory limit is Linux-only")
def test_memory_is_limited(tmp_path):
    body = "class Probe:\n    def algo(self, ctx):\n        self.x = bytearray(2 * 1024**3)\n"
    with WorkerPool([_config(tmp_path, body)], timeout_s=5) as pool:
        assert pool.call(0, TURN) is protocol.WORKER_ERROR
