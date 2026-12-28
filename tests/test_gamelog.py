"""run_series empties the game's own log before each game, and must leave every
other FileHandler on the root logger alone."""

import logging

import pytest

from game.components.bets import Bet
from game.components.gamelog import GameLogHandler
from game.components.series import run_series


class OpenOrCall:
    name = "OpenOrCall"

    def algo(self, ctx):
        return Bet(2, 3, self.name) if ctx.prior_bet is None else None


class OpenOrCallToo(OpenOrCall):
    name = "OpenOrCallToo"


@pytest.fixture
def attach_to_root():
    """Attach a handler to the root logger at INFO for the duration of a test."""
    root = logging.getLogger()
    previous_level = root.level
    attached = []

    def _attach(handler):
        root.addHandler(handler)
        attached.append(handler)

    root.setLevel(logging.INFO)
    yield _attach
    root.setLevel(previous_level)
    for handler in attached:
        root.removeHandler(handler)
        handler.close()


def _run(n_games):
    run_series([OpenOrCall(), OpenOrCallToo()], n_games=n_games, isolated=False)


def test_game_log_holds_only_the_latest_game(tmp_path, attach_to_root):
    path = tmp_path / "gamelog.log"
    attach_to_root(GameLogHandler(path, mode="w"))

    _run(n_games=3)

    text = path.read_text()
    assert text.count("=== New Game ===") == 1
    assert "Game 3/3" in text
    assert "Game 2/3" not in text


def test_other_file_handlers_are_not_truncated(tmp_path, attach_to_root):
    path = tmp_path / "someone_elses.log"
    attach_to_root(logging.FileHandler(path, mode="w"))
    logging.getLogger().info("written before the series")

    _run(n_games=3)

    text = path.read_text()
    assert "written before the series" in text
    assert text.count("=== New Game ===") == 3
