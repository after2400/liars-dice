"""The play and save halves of a season run, and what save refuses to believe."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

from game.season.results import RecordedGames, ReplayedGames, ResultsError

SCRIPTS = Path(__file__).parent.parent / ".github" / "scripts"


def _load(script: str):
    spec = importlib.util.spec_from_file_location(f"{script}_phases", SCRIPTS / f"{script}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _player(tier: str) -> dict:
    return {
        "display_name": None,
        "github_username": "u",
        "tier": tier,
        "tier_since": "2026-01-01T00:00:00Z",
        "times_inactive": 0,
        "tier_stats": {},
    }


@pytest.fixture
def lb_path(tmp_path):
    players = {f"{tier}{i}": _player(tier) for tier in ("PRM", "CH", "L1") for i in range(4)}
    for name, player in players.items():
        player["display_name"] = name
    path = tmp_path / "leaderboard.yaml"
    path.write_text(yaml.dump({"players": players}, sort_keys=False))
    return path


def _standings(path: Path) -> dict:
    players = yaml.safe_load(path.read_text())["players"]
    return {name: (p["tier"], p["tier_stats"]) for name, p in players.items()}


def _fake_games(players: list[str], n_games: int):
    """The last player listed wins them all, so every tier promotes somebody."""
    return {name: (n_games if name == players[-1] else 0) for name in players}, []


# --- run_season.py ---


def _season(monkeypatch, tmp_path, path, phase: str | None, results: str | None = None):
    """Run run_season.py's main() for one phase, against `path`. Returns the module."""
    rs = _load("run_season")

    def run_tier(tier, n_games, top_n, lb):
        assert phase != "save", "the save phase must never play a game"
        data = yaml.safe_load(Path(lb).read_text())
        return _fake_games(rs._get_tier_players(data, tier), n_games)

    monkeypatch.setattr(rs, "_run_tier", run_tier)
    monkeypatch.setattr(rs, "_post_season_summary", lambda *a: None)
    monkeypatch.setenv("N_GAMES", "10")
    monkeypatch.setenv("LEADERBOARD_PATH", str(path))
    monkeypatch.setenv("SUMMARY_FILE", str(tmp_path / f"summary-{phase}.md"))
    monkeypatch.setenv("README_PATH", str(tmp_path / "README.md"))
    monkeypatch.setenv("SEASON_PHASE", phase or "")
    if results is not None:
        monkeypatch.setenv("SEASON_RESULTS", results)
    rs.main()
    return rs


def test_play_then_save_gives_the_same_standings_as_one_run(monkeypatch, tmp_path, lb_path):
    together = tmp_path / "together.yaml"
    together.write_text(lb_path.read_text())
    _season(monkeypatch, tmp_path, together, None)

    before = lb_path.read_text()
    results = tmp_path / "results.json"
    _season(monkeypatch, tmp_path, lb_path, "play", str(results))
    assert lb_path.read_text() == before, "playing must not touch the real leaderboard"
    assert not (tmp_path / "summary-play.md").exists()

    _season(monkeypatch, tmp_path, lb_path, "save", results.read_text())
    assert _standings(lb_path) == _standings(together)
    assert (tmp_path / "summary-save.md").exists()


def test_save_changes_nothing_published_if_results_do_not_fit(monkeypatch, tmp_path, lb_path):
    results = tmp_path / "results.json"
    _season(monkeypatch, tmp_path, lb_path, "play", str(results))
    forged = json.loads(results.read_text())
    forged["batches"][-1]["wins"]["PRM0"] += 1
    with pytest.raises(ResultsError):
        _season(monkeypatch, tmp_path, lb_path, "save", json.dumps(forged))
    assert not (tmp_path / "summary-save.md").exists()


def test_unknown_phase_is_refused(monkeypatch, tmp_path, lb_path):
    with pytest.raises(SystemExit):
        _season(monkeypatch, tmp_path, lb_path, "plya")


# --- reset_season.py ---


def test_tournament_play_then_save(monkeypatch, tmp_path, lb_path):
    results = tmp_path / "results.json"
    issues = []

    def run(path, phase, results_value=""):
        mod = _load("reset_season")

        def run_pool(pool, n_games, lb):
            assert phase != "save"
            return _fake_games(pool, n_games)

        monkeypatch.setattr(mod, "_run_pool", run_pool)
        monkeypatch.setattr(mod, "find_issue", lambda title: None)
        monkeypatch.setattr(mod, "_gh_create_issue", lambda *a: issues.append(phase) or 7)
        monkeypatch.setattr(mod, "_gh_post_comment", lambda *a: None)
        for key, value in {
            "GH_REPO": "o/r",
            "TODAY": "2027-01-04",
            "N_GAMES": "10",
            "LEADERBOARD_PATH": str(path),
            "SUMMARY_FILE": str(tmp_path / "summary.md"),
            "README_PATH": str(tmp_path / "README.md"),
            "SEASON_PHASE": phase,
            "SEASON_RESULTS": results_value,
        }.items():
            monkeypatch.setenv(key, value)
        mod.main()

    together = tmp_path / "together.yaml"
    together.write_text(lb_path.read_text())
    run(together, "")

    before = lb_path.read_text()
    run(lb_path, "play", str(results))
    assert lb_path.read_text() == before
    assert issues == [""], "playing must not create an issue"

    run(lb_path, "save", results.read_text())
    assert issues == ["", "save"]
    assert _standings(lb_path) == _standings(together)
    assert yaml.safe_load(lb_path.read_text())["current_season_issue"] == 7


# --- what save accepts ---

GOOD = {"key": "CH", "n_games": 10, "wins": {"A": 6, "B": 4}, "offenders": []}


def _replay(*batches) -> ReplayedGames:
    return ReplayedGames(json.dumps({"batches": list(batches)}))


def _never():
    raise AssertionError("must not play")


def test_recorded_results_replay_unchanged():
    recorded = RecordedGames()
    recorded.batch("CH", ["A", "B", "C"], 10, lambda: ({"A": 10, "B": 0}, ["C"]))
    replayed = ReplayedGames(recorded.to_json())
    assert replayed.batch("CH", ["A", "B", "C"], 10, _never) == ({"A": 10, "B": 0}, ["C"])
    replayed.finish()


def test_games_that_could_not_be_completed_are_accepted():
    batch = GOOD | {"wins": {}, "offenders": ["A", "B"]}
    assert _replay(batch).batch("CH", ["A", "B", "C"], 10, _never) == ({}, ["A", "B"])


@pytest.mark.parametrize(
    "change",
    [
        {"key": "PRM"},
        {"n_games": 1000},
        {"wins": {"A": 6, "B": 5}},
        {"wins": {"A": 6, "Outsider": 4}},
        {"wins": {"A": 11, "B": -1}},
        {"wins": {"A": 10.0}},
        {"wins": {"A": True, "B": 9}},
        {"wins": {"A": "10"}},
        {"wins": [["A", 10]]},
        {"offenders": ["Outsider"]},
        {"offenders": ["A"]},  # an offender can't have wins as well
        {"offenders": ["A", "B", "A"], "wins": {}},
        {"offenders": "A"},
        {"offenders": [["A"]], "wins": {}},
        {"extra": 1},
    ],
)
def test_results_that_do_not_fit_are_refused(change):
    with pytest.raises(ResultsError):
        _replay(GOOD | change).batch("CH", ["A", "B"], 10, _never)


def test_missing_and_surplus_batches_are_refused():
    with pytest.raises(ResultsError):
        _replay().batch("CH", ["A", "B"], 10, _never)
    surplus = _replay(GOOD, GOOD)
    surplus.batch("CH", ["A", "B"], 10, _never)
    with pytest.raises(ResultsError):
        surplus.finish()


@pytest.mark.parametrize("text", ["", "nonsense", "[]", "{}", '{"batches": 1}', "[" * 100_000])
def test_malformed_results_are_refused(text):
    with pytest.raises(ResultsError):
        ReplayedGames(text)
