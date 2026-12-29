"""Tests for how run-season.yml decides whether a run plays a season, a tournament or nothing,
and whether its results may still be saved.

They run the steps' own scripts. The first gets a fixed clock and stand-ins for `git` and `gh`.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from game.season.utils import _save_lb

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "run-season.yml"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the step needs the `date` of Linux, as on the runner"
)

_STUBS = {
    # `date -d "<n> hours ago" <format>`, counted from $CLOCK
    "date": 'case "$2" in *" hours ago") set -- -d "$CLOCK $2" "$3";; esac\n'
    'PATH=$REAL_PATH date "$@"',
    "gh": '[ "$LAST" != fails ] && echo "$LAST"',
    "git": 'if [ "$1" = log ]; then echo "$ADDED"; else echo abc123; fi',
}


def _script(job: str, step_name: str) -> str:
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]
    return next(step["run"] for step in steps if step.get("name") == step_name)


@pytest.fixture
def decide(tmp_path):
    script = _script("guard", "Decide mode")
    for name, body in _STUBS.items():
        stub = tmp_path / name
        stub.write_text(f"#!/bin/bash\n{body}\n")
        stub.chmod(0o755)

    def run(started, last="", played="2026-Q4", added="", event="schedule", today=""):
        """The mode chosen by a run that starts at *started* (UTC).

        *last* is when the last successful run started, *played* the quarter of the
        last tournament, and *added* the players that joined since the last run.
        """
        state = {"tournament_state": {"quarter": played, "pool_results": {}}} if played else {}
        _save_lb({"players": {}, **state, "current_season_issue": 1}, tmp_path / "leaderboard.yaml")
        output = tmp_path / "output"
        output.write_text("")
        env = {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "REAL_PATH": os.environ["PATH"],
            "TZ": "UTC",
            "CLOCK": f"{started} UTC",
            "LAST": last,
            "ADDED": added,
            "TODAY": today,
            "GITHUB_EVENT_NAME": event,
            "DRY_RUN": "true" if today else "",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_OUTPUT": str(output),
        }
        subprocess.run(["bash", "-e", "-c", script], env=env, cwd=tmp_path, check=True)
        return dict(line.split("=", 1) for line in output.read_text().splitlines())["mode"]

    return run


@pytest.mark.parametrize(
    ("started", "last", "mode"),
    [
        # Monday's run: on time, hours late, and starting on Tuesday
        ("2026-12-21 09:00:00", "2026-12-20T14:59:40Z", "season"),
        ("2026-12-21 18:31:23", "2026-12-20T14:59:40Z", "season"),
        ("2026-12-15 05:58:45", "2026-12-14T00:24:32Z", "season"),
        # Sunday's run, starting on Monday before the season is due
        ("2026-12-14 00:24:32", "2026-12-13T00:47:28Z", "skip"),
        # The first run since Monday, a day late or more: the others were dropped or failed
        ("2026-12-22 18:00:00", "2026-12-20T14:59:40Z", "season"),
        ("2026-12-27 23:00:00", "2026-12-20T14:59:40Z", "season"),
        ("2026-12-23 12:00:00", "", "season"),
        # Monday's season has been played
        ("2026-12-21 23:00:00", "2026-12-21T18:31:23Z", "skip"),
        ("2026-12-22 16:25:39", "2026-12-21T18:31:23Z", "skip"),
        ("2026-12-16 04:01:07", "2026-12-15T05:58:45Z", "skip"),
    ],
)
def test_scheduled_run_plays_mondays_season_once(decide, started, last, mode):
    assert decide(started, last) == mode


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize(
    "started",
    [
        "2027-01-04 09:00:00",  # on time
        "2027-01-05 05:00:00",  # starting on Tuesday
        "2027-01-20 18:00:00",  # no run for two weeks
        "2027-03-31 18:00:00",
    ],
)
def test_first_run_of_a_quarter_plays_the_tournament(decide, started, event):
    assert decide(started, "2027-01-03T15:00:00Z", event=event) == "tournament"


def test_tournament_is_due_even_if_seasons_were_played_since(decide):
    assert decide("2027-01-20 18:00:00", "2027-01-19T18:00:00Z") == "tournament"


def test_tournament_is_played_once(decide):
    last = "2027-01-04T19:00:00Z"
    assert decide("2027-01-05 18:00:00", last, played="2027-Q1") == "skip"
    assert decide("2027-01-11 18:00:00", last, played="2027-Q1") == "season"
    assert decide("2027-01-05 18:00:00", played="2027-Q1", event="workflow_dispatch") == "season"


def test_quarter_starts_on_its_first_monday(decide):
    # January 1 to 3 still belong to the season that started in October
    last = "2026-12-28T19:40:05Z"
    assert decide("2027-01-02 18:00:00", last) == "skip"
    assert decide("2027-01-04 08:59:59", last) == "skip"
    assert decide("2027-01-02 18:00:00", event="workflow_dispatch") == "season"


def test_tournament_forced_before_its_monday_is_not_repeated(decide):
    # On April 1 the calendar's quarter is Q2, whose first Monday is April 5
    assert decide("2027-04-02 18:00:00", "2027-04-01T12:00:00Z", played="2027-Q2") == "skip"
    assert decide("2027-04-05 18:00:00", "2027-04-04T12:00:00Z", played="2027-Q2") == "season"


def test_first_tournament_ever(decide):
    assert decide("2026-12-22 18:00:00", played="") == "tournament"


def test_new_player_gets_a_season_on_any_day(decide):
    started, last = "2026-12-22 18:00:00", "2026-12-21T18:31:23Z"
    assert decide(started, last, added="players/new.py") == "season"


def test_failed_lookup_fails_the_run(decide):
    # So Monday's season stays due, and the next run plays it
    with pytest.raises(subprocess.CalledProcessError):
        decide("2026-12-21 18:00:00", last="fails")


@pytest.mark.parametrize(
    ("today", "mode"),
    [("2026-12-28", "season"), ("2027-01-04", "tournament"), ("2027-01-20", "tournament")],
)
def test_rehearsal_goes_by_the_requested_date(decide, today, mode):
    assert decide("2026-12-29 05:00:00", event="workflow_dispatch", today=today) == mode


def test_run_is_due_at_the_hour_the_step_assumes():
    # `on` is the boolean True in YAML 1.1
    schedule = yaml.safe_load(WORKFLOW.read_text())[True]["schedule"]
    assert [entry["cron"] for entry in schedule] == ["0 9 * * *"]


@pytest.mark.parametrize(
    ("changed", "saves"), [(None, True), ("README.md", True), ("leaderboard.yaml", False)]
)
def test_results_are_saved_only_on_the_leaderboard_they_were_played_on(tmp_path, changed, saves):
    main, run = tmp_path / "main", tmp_path / "run"

    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *identity, *args], check=True, capture_output=True)

    def commit(name, text):
        (main / name).write_text(text)
        git("-C", main, "add", name)
        git("-C", main, "commit", "--no-gpg-sign", "-m", name)

    git("init", "-b", "main", main)
    commit("leaderboard.yaml", "played: on\n")
    commit("README.md", "standings\n")
    git("clone", main, run)
    if changed:
        commit(changed, "changed since\n")

    script = _script("save", "Check that the leaderboard is still the one played on")
    env = {"PATH": os.environ["PATH"], "GITHUB_REF_NAME": "main"}
    result = subprocess.run(["bash", "-e", "-c", script], cwd=run, env=env)
    assert (result.returncode == 0) == saves
