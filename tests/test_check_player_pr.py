"""What register-player.yml does with a PR, decided by .github/scripts/check_player_pr.py."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / ".github" / "scripts" / "check_player_pr.py"
_spec = importlib.util.spec_from_file_location("check_player_pr", SCRIPT)
check = importlib.util.module_from_spec(_spec)
sys.modules["check_player_pr"] = check
_spec.loader.exec_module(check)

OWNER = check.Account("Owner", "1")
ANA = check.Account("ana", "20")
BO = check.Account("bo", "30")
PLAYERS = {"Fred": {"github_username": "Ana"}, "Gina": {"github_username": "bo"}}


def _change(path: str, status: str = "A", mode: str = "100644") -> "check.Change":
    old, new = {"A": ("000000", mode), "D": (mode, "000000")}.get(status, ("100644", mode))
    return check.Change(old, new, "b10b", status, path)


def _decide(*changes, author=ANA, sender=None, trusted="", players=PLAYERS):
    pr = check.PullRequest("7", author, sender or author, list(changes))
    return check.decide(pr, players, "owner", check.parse_trusted(trusted))


# --- what may be changed ---


@pytest.mark.parametrize(
    "change, subject",
    [
        (_change("players/newbie.py"), "player: add newbie (#7)"),
        (_change("players/fred.py", "M"), "player: update fred (#7)"),
        (_change("players/fred.py", "D"), "player: remove fred (#7)"),
    ],
)
def test_ordinary_player_prs_wait_for_review(change, subject):
    decision = _decide(change)
    assert (decision.action, decision.subject) == ("review", subject)
    assert decision.file == ("" if change.status == "D" else change.path)


def test_prs_without_player_files_are_left_alone():
    assert _decide(_change("game/engine.py", "M")).action == "skip"
    assert _decide().action == "skip"


@pytest.mark.parametrize(
    "changes",
    [
        [_change("players/newbie.py"), _change("README.md", "M")],
        [_change("players/newbie.py"), _change("players/other.py")],
        [_change("players/newbie.py"), _change("players/fred.py", "D")],
        [_change("players/newbie.py"), _change("players/notes.txt")],
        [_change("players/notes.txt")],
        [_change("players/sub/newbie.py")],
        [_change("players/Newbie.py")],
        [_change("players/_newbie.py")],
        [_change("players/__init__.py")],
        [_change("players/new\nfile=x.py")],
        [_change("players/newbie.py\n")],
        [_change("players/newbie.py", mode="120000")],
        [_change("players/newbie.py", mode="100755")],
        [_change("players/newbie.py", mode="160000")],
        [_change("players/fred.py", "M", mode="120000")],
        [_change("players/fred.py", "T", mode="120000")],
        [_change("players/fred.py")],  # already registered
        [_change("players/gina.py", "M")],  # somebody else's
        [_change("players/gina.py", "D")],
        [_change("players/fred.py", "D"), _change("players/gina.py", "D")],
        [_change("players/unregistered.py", "M")],
    ],
)
def test_everything_else_is_rejected_even_from_a_trusted_author(changes):
    decision = _decide(*changes, trusted="ana:20")
    assert decision.action == "reject"
    assert decision.reason and "\n" not in decision.reason


def test_repository_owner_may_change_any_player_but_only_players():
    assert _decide(_change("players/gina.py", "M"), author=OWNER).action == "review"
    both = [_change("players/fred.py", "D"), _change("players/gina.py", "D")]
    assert _decide(*both, author=OWNER).action == "review"
    assert _decide(_change("players/notes.txt"), author=OWNER).action == "reject"


def test_a_player_without_a_recorded_owner_belongs_to_nobody():
    players = {"Fred": {"github_username": None}}
    assert _decide(_change("players/fred.py", "M"), players=players).action == "reject"


# --- who is merged automatically ---


@pytest.mark.parametrize("trusted", ["ana:20", " @Ana : 20 , bo:30", "bo:30,ANA:20,"])
def test_trusted_authors_are_merged(trusted):
    assert _decide(_change("players/newbie.py"), trusted=trusted).action == "merge"


@pytest.mark.parametrize(
    "trusted", ["", ",", "ana", "ana:", "ana:21", "bo:20", ":20", "ana:x", "*"]
)
def test_anyone_else_waits_for_review(trusted):
    assert _decide(_change("players/newbie.py"), trusted=trusted).action == "review"


def test_owner_is_not_trusted_unless_listed():
    change = _change("players/newbie.py")
    assert _decide(change, author=OWNER).action == "review"
    assert _decide(change, author=OWNER, trusted="owner:1").action == "merge"


def test_push_by_somebody_else_needs_review():
    change = _change("players/newbie.py")
    assert _decide(change, sender=BO, trusted="ana:20").action == "review"
    assert _decide(change, sender=BO, trusted="ana:20,bo:30").action == "merge"
    assert _decide(change, sender=OWNER, trusted="ana:20").action == "merge"


# --- against a real repository ---


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-b", "main")
    git("config", "user.name", "t")
    git("config", "user.email", "t@example.com")
    git("config", "commit.gpgsign", "false")
    (tmp_path / "players").mkdir()
    (tmp_path / "players/fred.py").write_text("class Fred:\n    pass\n" * 20)
    (tmp_path / "players/gina.py").write_text("class Gina:\n    pass\n" * 20)
    (tmp_path / "leaderboard.yaml").write_text(
        "players:\n  Fred: {github_username: ana}\n  Gina: {github_username: bo}\n"
    )
    git("add", "-A")
    git("commit", "-m", "base")
    git("checkout", "-b", "pr")
    return tmp_path, git


def _run_script(folder: Path) -> dict[str, str]:
    head = subprocess.run(
        ["git", "rev-parse", "pr"], cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()
    output = folder.parent / "output.txt"
    output.write_text("")
    env = os.environ | {
        "HEAD_SHA": head,
        "PR_NUMBER": "7",
        "AUTHOR": "ana",
        "AUTHOR_ID": "20",
        "SENDER": "ana",
        "SENDER_ID": "20",
        "REPO_OWNER": "owner",
        "AUTO_MERGE_USERS": "ana:20",
        "GITHUB_OUTPUT": str(output),
    }
    subprocess.run([sys.executable, str(SCRIPT)], cwd=folder, env=env, check=True)
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def _finish_pr(git):
    git("add", "-A")
    git("commit", "-m", "change")
    git("checkout", "main")


def test_new_player_in_a_real_repository(repo):
    folder, git = repo
    (folder / "players/newbie.py").write_text("class Newbie: pass\n")
    _finish_pr(git)
    result = _run_script(folder)
    assert result["action"] == "merge"
    assert result["file"] == "players/newbie.py"
    assert len(result["blob"]) == 40


def test_changes_on_main_since_the_branch_do_not_count(repo):
    folder, git = repo
    (folder / "players/newbie.py").write_text("class Newbie: pass\n")
    _finish_pr(git)
    (folder / "README.md").write_text("new on main\n")
    git("add", "-A")
    git("commit", "-m", "main moved on")
    assert _run_script(folder)["action"] == "merge"


@pytest.mark.parametrize("what", ["rename", "symlink", "extra file"])
def test_changes_that_come_along_with_a_new_player_are_seen(repo, what):
    folder, git = repo
    if what == "rename":
        git("mv", "players/gina.py", "players/newbie.py")
    else:
        (folder / "players/newbie.py").write_text("class Newbie: pass\n")
        if what == "symlink":
            (folder / "players/gina.py").unlink()
            (folder / "players/gina.py").symlink_to("newbie.py")
        else:
            (folder / "players/data.json").write_text("{}\n")
    _finish_pr(git)
    assert _run_script(folder)["action"] == "reject"
