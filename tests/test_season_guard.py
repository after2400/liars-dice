"""Tests for how run-season.yml decides whether a scheduled run plays, and what.

They run the step's own script, with a fixed clock and stand-ins for `git` and `gh`.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "run-season.yml"

_GNU_DATE = b"GNU" in subprocess.run(["date", "--version"], capture_output=True).stdout
pytestmark = pytest.mark.skipif(not _GNU_DATE, reason="the step needs GNU date, as on the runner")

_STUBS = {
    # `date -d <when> <format>`, with a relative <when> counted from $CLOCK
    "date": 'case "$2" in now|*ago) set -- -d "$CLOCK $2" "$3";; esac\nPATH=$REAL_PATH date "$@"',
    "gh": "echo 2026-12-01T00:00:00Z",
    "git": 'if [ "$1" = log ]; then echo "$ADDED"; else echo abc123; fi',
}


@pytest.fixture
def decide(tmp_path):
    guard = yaml.safe_load(WORKFLOW.read_text())["jobs"]["guard"]
    script = next(step["run"] for step in guard["steps"] if step.get("id") == "decide")
    for name, body in _STUBS.items():
        stub = tmp_path / name
        stub.write_text(f"#!/bin/bash\n{body}\n")
        stub.chmod(0o755)

    def run(started, added="", today=""):
        """The mode chosen by a run that starts at *started* (UTC)."""
        output = tmp_path / "output"
        output.write_text("")
        env = {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "REAL_PATH": os.environ["PATH"],
            "TZ": "UTC",
            "CLOCK": f"{started} UTC",
            "ADDED": added,
            "TODAY": today,
            "GITHUB_EVENT_NAME": "workflow_dispatch" if today else "schedule",
            "DRY_RUN": "true" if today else "",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_OUTPUT": str(output),
        }
        subprocess.run(["bash", "-e", "-c", script], env=env, check=True)
        return dict(line.split("=", 1) for line in output.read_text().splitlines())["mode"]

    return run


@pytest.mark.parametrize(
    ("started", "mode"),
    [
        ("2026-12-21 09:00:00", "season"),  # a Monday, on time
        ("2026-12-21 18:31:23", "season"),  # hours late
        ("2026-12-15 05:58:45", "season"),  # Monday's run, starting on Tuesday
        ("2026-12-14 00:24:32", "skip"),  # Sunday's run, starting on Monday
        ("2026-12-22 09:00:00", "skip"),  # a Tuesday
        ("2027-01-04 09:00:00", "tournament"),
        ("2027-01-05 08:59:59", "tournament"),
        ("2027-01-04 08:59:59", "skip"),
        ("2027-01-05 09:00:00", "skip"),
        ("2027-01-11 18:00:00", "season"),
    ],
)
def test_scheduled_run_goes_by_the_day_it_was_due(decide, started, mode):
    assert decide(started) == mode


def test_new_player_gets_a_season_on_any_day(decide):
    assert decide("2026-12-22 18:00:00", added="players/new.py") == "season"


@pytest.mark.parametrize(
    ("today", "mode"), [("2027-01-04", "tournament"), ("2027-01-11", "season")]
)
def test_rehearsal_goes_by_the_requested_date(decide, today, mode):
    assert decide("2026-12-29 05:00:00", today=today) == mode


def test_run_is_due_at_the_hour_the_step_assumes():
    # `on` is the boolean True in YAML 1.1
    schedule = yaml.safe_load(WORKFLOW.read_text())[True]["schedule"]
    assert [entry["cron"] for entry in schedule] == ["0 9 * * *"]
