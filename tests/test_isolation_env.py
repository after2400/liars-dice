import os

from game.components.isolation.env import (
    game_environment,
    scrub_environment,
    spawning_environment,
)

ENV = {
    "GH_TOKEN": "x",
    "LEADERBOARD_PAT": "y",
    "MY_API_KEY": "k",
    "PYTHON_REGISTRY_TOKEN": "p",  # allowed prefix, but named like a secret
    "INNOCENT_LOOKING": "s",  # a secret nobody named like one
    "PATH": "/usr/bin",
    "HOME": "/home/u",
    "LC_ALL": "C.UTF-8",
    "PYTHONPATH": ".",
    "N_GAMES": "1000",
    "LEADERBOARD_PATH": "lb.yaml",
    "UV_CACHE_DIR": "/cache",
}


def test_worker_keeps_only_what_is_allowed():
    env = dict(ENV)
    removed = scrub_environment(env)
    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "LC_ALL": "C.UTF-8",
        "PYTHONPATH": ".",
    }
    assert removed == sorted(ENV.keys() - env.keys())


def test_game_process_also_gets_its_configuration_but_no_secrets():
    env = game_environment(ENV)
    assert env["N_GAMES"] == "1000" and env["LEADERBOARD_PATH"] == "lb.yaml"
    assert env["UV_CACHE_DIR"] == "/cache" and env["PATH"] == "/usr/bin"
    assert not env.keys() & {
        "GH_TOKEN",
        "LEADERBOARD_PAT",
        "MY_API_KEY",
        "PYTHON_REGISTRY_TOKEN",
        "INNOCENT_LOOKING",
    }


def test_spawning_environment_hides_values_then_restores_them(monkeypatch):
    monkeypatch.setenv("INNOCENT_LOOKING", "s")
    before = dict(os.environ)
    with spawning_environment():
        assert "INNOCENT_LOOKING" not in os.environ
        with spawning_environment():  # nested, as when a pool respawns a worker
            assert "INNOCENT_LOOKING" not in os.environ
        assert "INNOCENT_LOOKING" not in os.environ
    assert dict(os.environ) == before
