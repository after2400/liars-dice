"""Tests for game/season/tracking.py, through the scripts that post with it.

GitHub is a fake that answers the `gh` commands the scripts run.
"""

import importlib.util
import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
import yaml

SCRIPTS = Path(__file__).parent.parent / ".github" / "scripts"
BOT = "github-actions[bot]"


class FakeGitHub:
    def __init__(self):
        self.issues = []
        self.comments = []
        self.down = False

    def add_issue(self, title, author=BOT, state="open"):
        number = len(self.issues) + 1
        self.issues.append(
            {"id": number, "number": number, "title": title, "author": author, "state": state}
        )
        return number

    def add_comment(self, issue, body, author=BOT):
        comment = {"id": len(self.comments) + 1, "issue": issue, "body": body, "author": author}
        self.comments.append(comment)

    def run(self, cmd, **kwargs):
        if self.down:
            return CompletedProcess(cmd, 1, "", "HTTP 503")
        out = ""
        if cmd[:3] == ["gh", "issue", "create"]:
            number = self.add_issue(cmd[cmd.index("--title") + 1])
            out = f"https://github.com/o/r/issues/{number}\n"
        elif cmd[:3] == ["gh", "api", "--paginate"]:
            path = cmd[3].removeprefix("repos/{owner}/{repo}/issues")
            if path == "?state=open&per_page=100":
                found = [i for i in self.issues if i["state"] == "open"]
            else:
                number = int(path.removesuffix("/comments?per_page=100").removeprefix("/"))
                found = [c for c in self.comments if c["issue"] == number]
            out = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in found)
        elif cmd[:3] == ["gh", "api", "--method"]:
            body = json.loads(kwargs["input"])["body"]
            target = cmd[4].removeprefix("repos/{owner}/{repo}/issues/")
            if cmd[3] == "PATCH":
                self.comments[int(target.removeprefix("comments/")) - 1]["body"] = body
            else:
                self.add_comment(int(target.removesuffix("/comments")), body)
        else:
            raise AssertionError(f"unexpected command: {cmd}")
        return CompletedProcess(cmd, 0, out, "")


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr("game.season.tracking.subprocess.run", fake.run)
    monkeypatch.setenv("GH_REPO", "o/r")
    monkeypatch.setenv("GITHUB_RUN_ID", "100")
    monkeypatch.delenv("DRY_RUN", raising=False)
    return fake


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tournament(tmp_path, summary="Results"):
    """Post a tournament from a leaderboard that knows of no issue, as after a failed push."""
    lb = tmp_path / "lb.yaml"
    lb.write_text(yaml.dump({"players": {}, "tournament_state": {"quarter": "2027-Q1"}}))
    (tmp_path / "s.md").write_text(summary)
    _load("reset_season").create_season_issue(str(lb), "2027-Q1", str(tmp_path / "s.md"))
    return yaml.safe_load(lb.read_text())


def _season(tmp_path, issue, summary="Results"):
    lb = tmp_path / "lb.yaml"
    lb.write_text(yaml.dump({"players": {}, "current_season_issue": issue}))
    (tmp_path / "s.md").write_text(summary)
    _load("run_season")._post_season_from_lb(str(lb), str(tmp_path / "s.md"))


def test_rerun_tournament_reuses_its_issue_and_comment(github, tmp_path):
    _tournament(tmp_path, "First")
    lb = _tournament(tmp_path, "Second")

    assert [i["title"] for i in github.issues] == ["2027-Q1 Season"]
    assert [c["body"] for c in github.comments] == ["Second\n\n<!-- season-run: 100 -->\n"]
    assert lb["current_season_issue"] == 1
    assert lb["tournament_state"]["issue_created"] is True


def test_issue_without_its_comment_gets_one(github, tmp_path):
    github.add_issue("2027-Q1 Season")
    _tournament(tmp_path)
    assert len(github.issues) == len(github.comments) == 1


@pytest.mark.parametrize(
    "other",
    [
        {"title": "2027-Q1 Season", "author": "somebody"},
        {"title": "2027-Q1 Season", "state": "closed"},
        {"title": "2026-Q4 Season"},
    ],
)
def test_other_issues_are_not_reused(github, tmp_path, other):
    github.add_issue(**other)
    assert _tournament(tmp_path)["current_season_issue"] == 2


def test_rerun_season_updates_its_comment(github, tmp_path):
    issue = github.add_issue("2027-Q1 Season")
    _season(tmp_path, issue, "First")
    _season(tmp_path, issue, "Second")
    assert [c["body"] for c in github.comments] == ["Second\n\n<!-- season-run: 100 -->\n"]


def test_another_run_gets_its_own_comment(github, tmp_path, monkeypatch):
    issue = github.add_issue("2027-Q1 Season")
    _season(tmp_path, issue)
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    _season(tmp_path, issue)
    assert len(github.comments) == 2


def test_somebody_elses_comment_is_left_alone(github, tmp_path):
    issue = github.add_issue("2027-Q1 Season")
    github.add_comment(issue, "<!-- season-run: 100 -->", author="somebody")
    _season(tmp_path, issue)
    assert github.comments[0]["body"] == "<!-- season-run: 100 -->"
    assert len(github.comments) == 2


def test_line_separators_in_a_comment_do_not_break_the_lookup(github, tmp_path):
    issue = github.add_issue("2027-Q1 Season")
    github.add_comment(issue, "one\u2028two\x85three\nfour")
    _season(tmp_path, issue)
    assert len(github.comments) == 2


def test_without_a_run_id_the_summary_is_posted_as_it_is(github, tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID")
    issue = github.add_issue("2027-Q1 Season")
    _season(tmp_path, issue)
    assert [c["body"] for c in github.comments] == ["Results"]


def test_nothing_is_posted_when_github_cannot_be_asked(github, tmp_path):
    issue = github.add_issue("2027-Q1 Season")
    github.down = True
    with pytest.raises(RuntimeError, match="already posted: HTTP 503"):
        _tournament(tmp_path)
    with pytest.raises(RuntimeError, match="already posted: HTTP 503"):
        _season(tmp_path, issue)
    assert len(github.issues) == 1
    assert github.comments == []


def test_dry_run_does_not_ask_github(github, tmp_path, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "true")
    github.down = True
    _tournament(tmp_path)
    _season(tmp_path, 1)
    assert github.issues == github.comments == []
