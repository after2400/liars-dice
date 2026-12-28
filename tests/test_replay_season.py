import os
import random
from datetime import date

import pytest
import yaml

_real_listdir = os.listdir


def _write_lb(path, tier="CH"):
    path.write_text(
        f"players:\n"
        f"  Alice:\n    tier: {tier}\n    display_name: Alice\n    github_username: ''\n    tier_stats: {{}}\n"
        f"  Bruno:\n    tier: {tier}\n    display_name: Bruno\n    github_username: ''\n    tier_stats: {{}}\n"
    )


def test_run_season_records_seeds(tmp_path):
    from game.simulation.replaydb import ReplayDB
    from game.simulation.season import run_season

    lb = tmp_path / "lb.yaml"
    _write_lb(lb)

    db = ReplayDB.create(tmp_path / "s.replay")
    db.save_meta("season", date(2026, 7, 13), "", 5, 4, {})

    run_season(n_games=5, top_n=4, lb_path=str(lb), replaydb=db, week_num=2, recording=True)
    seeds = db.get_seeds(week_num=2, tier="CH", series_idx=0)
    db.close()

    assert len(seeds) == 5


def test_run_season_replay_deterministic(tmp_path):
    from game.simulation.replaydb import ReplayDB
    from game.simulation.season import run_season

    lb = tmp_path / "lb.yaml"
    _write_lb(lb)

    replay_path = tmp_path / "s.replay"
    db_rec = ReplayDB.create(replay_path)
    db_rec.save_meta("season", date(2026, 7, 13), "", 20, 4, {})
    result_a = run_season(
        n_games=20, top_n=4, lb_path=str(lb), replaydb=db_rec, week_num=1, recording=True
    )
    db_rec.save_standings({})
    db_rec.close()

    _write_lb(lb)  # restore (season mutates lb)

    db_rep = ReplayDB.load(replay_path)
    result_b = run_season(
        n_games=20, top_n=4, lb_path=str(lb), replaydb=db_rep, week_num=1, recording=False
    )
    db_rep.close()

    assert result_b.get("CH") == result_a.get("CH")


# Bids at random off the bare `random` module, so results also depend on the
# isolated worker's own seed, not just on the dice.
_RANDOM_BOT = """
import random

from game.components.bets import Bet


class {name}:
    def algo(self, ctx):
        if ctx.prior_bet is None:
            return Bet(random.randint(1, 3), random.randint(2, 6), "")
        if random.random() < 0.5:
            return None
        return Bet(ctx.prior_bet.quantity + 1, ctx.prior_bet.face, "")
"""


def _write_league(tmp_path, tiers):
    """Player files plus a leaderboard listing them in the given order, no stats yet."""
    players_dir = tmp_path / "players"
    players_dir.mkdir()
    for name in tiers:
        (players_dir / f"{name.lower()}.py").write_text(_RANDOM_BOT.format(name=name))
    lb = tmp_path / "lb.yaml"
    lb.write_text(
        "players:\n"
        + "".join(
            f"  {name}:\n    tier: {tier}\n    display_name: {name}\n"
            f"    github_username: ''\n    tier_stats: {{}}\n"
            for name, tier in tiers.items()
        )
    )
    return players_dir, lb


@pytest.fixture
def skip_metadata_probe(monkeypatch):
    """Loading spawns a worker per player just to read its name; skip that here."""
    monkeypatch.setattr(
        "game.components.utils._probe_player_metadata", lambda path, cls: ("ready", None, None)
    )


def _list_files(monkeypatch, *, reverse):
    """Make the filesystem list directories in a chosen order."""
    monkeypatch.setattr(os, "listdir", lambda path: sorted(_real_listdir(path), reverse=reverse))


def test_replay_matches_recording_when_files_are_listed_in_another_order(
    tmp_path, monkeypatch, skip_metadata_probe
):
    from game.simulation.replaydb import ReplayDB
    from game.simulation.season import run_season

    # Fixed seeds: random ones could let two different series tie by chance.
    monkeypatch.setattr("game.components.series.secrets.randbits", random.Random(1).getrandbits)
    # Ten in L1, so it is split into pools; CH is played as a single series.
    tiers = {f"Low{c}": "L1" for c in "ABCDEFGHIJ"} | {f"High{c}": "CH" for c in "ABCD"}
    players_dir, lb = _write_league(tmp_path, tiers)
    fresh_lb = lb.read_text()
    run = {"n_games": 20, "top_n": 4, "lb_path": str(lb), "players_dir": str(players_dir)}

    _list_files(monkeypatch, reverse=False)
    db = ReplayDB.create(tmp_path / "s.replay")
    recorded = run_season(**run, replaydb=db, recording=True)
    db.close()

    lb.write_text(fresh_lb)  # season mutates lb
    _list_files(monkeypatch, reverse=True)
    db = ReplayDB.load(tmp_path / "s.replay")
    replayed = run_season(**run, replaydb=db, recording=False)
    db.close()

    assert set(recorded) == {"L1", "CH"}
    assert replayed == recorded


def test_tied_l1_players_are_pooled_in_leaderboard_order(
    tmp_path, monkeypatch, skip_metadata_probe
):
    """Everyone is tied after a tournament reset. The tie must not fall to set
    order, which changes from one Python process to the next."""
    from game.components.series import SeriesResult
    from game.components.stats import GameStats
    from game.season.utils import form_pools
    from game.simulation.season import run_season

    names = [f"Low{c}" for c in "JCAHEBIDGF"]
    players_dir, lb = _write_league(tmp_path, dict.fromkeys(names, "L1"))
    pools = []

    def fake_run_series(players, n_games, **kwargs):
        pools.append([type(p).__name__ for p in players])
        return SeriesResult(wins=dict.fromkeys(pools[-1], 0), stats=GameStats())

    monkeypatch.setattr("game.components.series.run_series", fake_run_series)
    run_season(n_games=1, top_n=4, lb_path=str(lb), players_dir=str(players_dir))

    assert pools == form_pools(names, 2)


@pytest.mark.parametrize("mode", ["season", "tournament", "quarter"])
def test_replay_starts_from_the_snapshot_in_its_recorded_player_order(tmp_path, monkeypatch, mode):
    """Leaderboard order breaks ties, so the replay's copy must not re-sort it."""
    import importlib

    from game.simulation.replaydb import ReplayDB

    names = ["Zara", "Alice", "Mick", "Bruno"]
    snapshot = {"players": {n: {"tier": "L1", "tier_stats": {}} for n in names}}
    replay = tmp_path / "s.replay"
    db = ReplayDB.create(replay)
    db.save_meta(mode, date(2026, 7, 6), "2026-Q3", 1, 4, snapshot)
    db.close()

    seen = []

    def fake_step(*args, **kwargs):
        lb_path = kwargs.get("lb_path") or next(a for a in args if str(a).endswith(".yaml"))
        with open(lb_path) as f:
            seen.append(list(yaml.safe_load(f)["players"]))
        return ""

    module = importlib.import_module(f"game.simulation.{mode}")
    monkeypatch.setattr(module, "run_step" if mode == "quarter" else f"run_{mode}", fake_step)
    monkeypatch.chdir(tmp_path)  # main() writes its reports to the cwd
    monkeypatch.setenv("TODAY", "2026-07-06")  # main() overwrites these; restore them after
    monkeypatch.setenv("TOP_N", "4")
    monkeypatch.setattr("sys.argv", [mode, "--replay", str(replay)])
    module.main()

    assert seen and all(order == names for order in seen)
