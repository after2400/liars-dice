"""Carry game results from the job that plays bots to the job that saves them.

In CI a season run is two jobs. "Play" runs every bot and holds no credentials;
"save" holds them and never runs a bot. Both run the same script, over the same
leaderboard. Play records what each batch of games returned, and save repeats the
script with those results in place of the games, so the standings are always worked
out by the job that never ran a bot.

Everything play hands over is untrusted: a bot may have got out of its worker there.
Save therefore works out for itself which games had to be played, and refuses results
that couldn't have come from them. That bounds what forged results can do. It can't
tell a forged win count from a real one.
"""

import json
from collections.abc import Callable

Batch = tuple[dict[str, int], list[str]]  # (wins, offenders), see run_game_with_retry

MAX_OFFENDERS = 2  # per batch: run_game_with_retry gives up on a third one


class ResultsError(ValueError):
    """The recorded results don't fit the games that had to be played."""


class LiveGames:
    """Play the games now. What a local simulation or a direct run uses."""

    def batch(self, key: str, players: list[str], n_games: int, play: Callable[[], Batch]) -> Batch:
        return play()

    def finish(self) -> None:
        pass


class RecordedGames(LiveGames):
    """Play the games now, and keep the results for a later ReplayedGames."""

    def __init__(self) -> None:
        self._batches: list[dict] = []

    def batch(self, key: str, players: list[str], n_games: int, play: Callable[[], Batch]) -> Batch:
        wins, offenders = play()
        self._batches.append({"key": key, "n_games": n_games, "wins": wins, "offenders": offenders})
        return wins, offenders

    def to_json(self) -> str:
        return json.dumps({"batches": self._batches}, separators=(",", ":"))


class ReplayedGames(LiveGames):
    """Return recorded results in place of games, checking each against what was due."""

    def __init__(self, text: str) -> None:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError) as e:
            raise ResultsError(f"results are not valid JSON: {e}") from None
        batches = data.get("batches") if isinstance(data, dict) else None
        if not isinstance(batches, list):
            raise ResultsError("results have no list of batches")
        self._batches = batches
        self._next = 0

    def batch(self, key: str, players: list[str], n_games: int, play: Callable[[], Batch]) -> Batch:
        if self._next >= len(self._batches):
            raise ResultsError(f"no results for {key}")
        batch = self._batches[self._next]
        self._next += 1
        return _check_batch(batch, key, players, n_games)

    def finish(self) -> None:
        if self._next != len(self._batches):
            raise ResultsError("results hold more batches than were due")


def _is_count(value) -> bool:
    return type(value) is int and value >= 0


def _check_batch(batch, key: str, players: list[str], n_games: int) -> Batch:
    if not isinstance(batch, dict) or batch.keys() != {"key", "n_games", "wins", "offenders"}:
        raise ResultsError(f"{key}: malformed batch")
    if batch["key"] != key or batch["n_games"] != n_games:
        raise ResultsError(f"{key}: results are for another batch")

    offenders = batch["offenders"]
    if (
        not isinstance(offenders, list)
        or len(offenders) > MAX_OFFENDERS
        or not all(isinstance(name, str) and name in players for name in offenders)
    ):
        raise ResultsError(f"{key}: unexpected offenders")

    wins = batch["wins"]
    if not isinstance(wins, dict) or not all(_is_count(count) for count in wins.values()):
        raise ResultsError(f"{key}: malformed win counts")
    if not wins.keys() <= set(players) - set(offenders):
        raise ResultsError(f"{key}: wins for a player who wasn't in these games")
    # No wins at all is legitimate: it means the games couldn't be completed.
    if wins and sum(wins.values()) != n_games:
        raise ResultsError(f"{key}: wins don't add up to {n_games} games")
    return dict(wins), list(offenders)
