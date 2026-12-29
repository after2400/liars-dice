import os
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parent.parent


def run_register(
    player_file: str, lb: dict, tmp_path: Path, github_username: str = "testuser"
) -> tuple[int, str]:
    """Run register_player.py in a temp dir. Returns (returncode, stdout+stderr)."""
    import subprocess

    lb_path = tmp_path / "leaderboard.yaml"
    lb_path.write_text(yaml.dump(lb, default_flow_style=False, sort_keys=False))

    env = {
        **os.environ,
        "PLAYER_FILE": str(player_file),
        "GITHUB_USERNAME": github_username,
        "LEADERBOARD_PATH": str(lb_path),
    }
    result = subprocess.run(
        ["uv", "run", "python", str(REPO_ROOT / ".github/scripts/register_player.py")],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout + result.stderr


def test_register_new_player_enters_l1_when_l1_open(tmp_path):
    """L1 opens when total players will exceed 8. With 8 current players, 9th goes to L1."""

    def _p(tier):
        return {
            "display_name": "X",
            "github_username": "",
            "tier": tier,
            "tier_since": "2026-01-01T00:00:00Z",
            "date_added": "2026-01-01T00:00:00Z",
            "times_inactive": 0,
            "tier_stats": {},
        }

    # 8 current players: 4 PRM + 4 CH → tier_capacities(9) = {L1:1, ...} → 9th goes to L1
    players = {f"P{i}": _p("PRM") for i in range(4)}
    players.update({f"C{i}": _p("CH") for i in range(4)})
    lb = {"total_runs": 0, "players": players}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Alice"]["tier"] == "L1"


def test_register_new_player_enters_ch_when_all_tiers_empty(tmp_path):
    lb = {"total_runs": 0, "players": {}}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Alice"]["tier"] == "CH"


def test_register_stores_github_username(tmp_path):
    lb = {"total_runs": 0, "players": {}}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path, github_username="after2400")
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Alice"]["github_username"] == "after2400"


def test_register_exits_0_if_already_registered(tmp_path):
    lb = {
        "total_runs": 0,
        "players": {
            "Alice": {
                "display_name": "Alice",
                "github_username": "someone",
                "tier": "PRM",
                "tier_since": "2026-01-01T00:00:00Z",
                "date_added": "2026-01-01T00:00:00Z",
                "times_inactive": 0,
                "tier_stats": {},
            },
        },
    }
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0
    # Leaderboard unchanged
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Alice"]["github_username"] == "someone"


def test_register_enters_l1_when_l1_overcrowded(tmp_path):
    """When L1 exists but is over capacity, new player still enters L1."""

    def _p(tier):
        return {
            "display_name": "X",
            "github_username": "",
            "tier": tier,
            "tier_since": "2026-01-01T00:00:00Z",
            "date_added": "2026-01-01T00:00:00Z",
            "times_inactive": 0,
            "tier_stats": {},
        }

    # 25 players with L1 overcrowded: tier_capacities(26)={PRM:8,CH:8,L1:10,DED:0}
    # L1 cap=10 > 0 → enter L1 regardless of count (17).
    players = {f"P{i}": _p("PRM") for i in range(4)}
    players.update({f"C{i}": _p("CH") for i in range(4)})
    players.update({f"L{i}": _p("L1") for i in range(17)})  # 25 players total
    lb = {"total_runs": 0, "players": players}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Alice"]["tier"] == "L1"


def test_register_enters_ch_when_l1_not_open(tmp_path):
    """With ≤8 total players L1 has no capacity yet; new player enters CH (lowest existing tier)."""

    def _p(tier):
        return {
            "display_name": "X",
            "github_username": "",
            "tier": tier,
            "tier_since": "2026-01-01T00:00:00Z",
            "date_added": "2026-01-01T00:00:00Z",
            "times_inactive": 0,
            "tier_stats": {},
        }

    # 4 CH players, n_after=5 → tier_capacities(5)={PRM:4,CH:4,L1:0} → CH (lowest existing)
    players = {f"C{i}": _p("CH") for i in range(4)}
    lb = {"total_runs": 0, "players": players}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Alice"]["tier"] == "CH"


def test_register_enters_ch_when_l1_empty(tmp_path):
    # L1 has 0 players (not active) → skip L1, CH has 1 player → enter CH
    lb = {
        "total_runs": 0,
        "players": {
            "Alice": {
                "display_name": "Alice",
                "github_username": "",
                "tier": "CH",
                "tier_since": "2026-01-01T00:00:00Z",
                "date_added": "2026-01-01T00:00:00Z",
                "times_inactive": 0,
                "tier_stats": {},
            },
        },
    }
    player_file = REPO_ROOT / "players" / "bruno.py"
    rc, out = run_register(
        player_file,
        lb,
        tmp_path,
    )
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["Bruno"]["tier"] == "CH"


def test_stdout_contains_entry_tier(tmp_path):
    lb = {"total_runs": 0, "players": {}}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    assert "entry_tier=CH" in out


def test_stdout_entry_tier_when_already_registered(tmp_path):
    lb = {
        "total_runs": 0,
        "players": {
            "Alice": {
                "display_name": "Alice",
                "github_username": "someone",
                "tier": "CH",
                "tier_since": "2026-01-01T00:00:00Z",
                "date_added": "2026-01-01T00:00:00Z",
                "times_inactive": 0,
                "tier_stats": {},
            },
        },
    }
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    assert "entry_tier=CH" in out


def test_register_rejects_name_too_long(tmp_path):
    player_py = tmp_path / "toolong.py"
    # A 26-char name, one over the 25-char limit.
    player_py.write_text("class Toolong:\n    name = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'\n")
    lb = {"total_runs": 0, "players": {}}
    rc, out = run_register(
        str(player_py),
        lb,
        tmp_path,
    )
    assert rc == 1, out
    assert "ERROR" in out


def test_register_rejects_name_with_parens(tmp_path):
    player_py = tmp_path / "withparens.py"
    player_py.write_text("class Withparens:\n    name = 'Bad (name)'\n")
    lb = {"total_runs": 0, "players": {}}
    rc, out = run_register(
        str(player_py),
        lb,
        tmp_path,
    )
    assert rc == 1, out
    assert "ERROR" in out


def test_register_stores_avatar(tmp_path):
    player_py = tmp_path / "hasavatar.py"
    player_py.write_text(
        "class Hasavatar:\n"
        "    avatar = 'hdyiihba/The_Merovingian_200x200_rqd12y.png'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    lb = {"total_runs": 0, "players": {}}
    rc, out = run_register(str(player_py), lb, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert (
        lb_result["players"]["Hasavatar"]["avatar"] == "hdyiihba/The_Merovingian_200x200_rqd12y.png"
    )


def test_register_omits_avatar_when_not_set(tmp_path):
    lb = {"total_runs": 0, "players": {}}
    player_file = REPO_ROOT / "players" / "alice.py"
    rc, out = run_register(player_file, lb, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert "avatar" not in lb_result["players"]["Alice"]


def test_register_rejects_invalid_avatar(tmp_path):
    player_py = tmp_path / "badavatar.py"
    player_py.write_text("class Badavatar:\n    avatar = 'not-a-valid-avatar'\n")
    lb = {"total_runs": 0, "players": {}}
    rc, out = run_register(str(player_py), lb, tmp_path)
    assert rc == 1, out
    assert "ERROR" in out


def _bot_that_leaves_a_marker(marker: Path, class_name: str) -> str:
    """A player file with ordinary metadata whose module level writes `marker` if run."""
    return (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('ran')\n"
        f"class {class_name}:\n"
        "    name = 'Marker Bot'\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )


def test_register_never_runs_the_player_file(tmp_path):
    """Registration holds GitHub credentials, so it may only parse the file."""
    marker = tmp_path / "marker"
    player_py = tmp_path / "markerbot.py"
    player_py.write_text(_bot_that_leaves_a_marker(marker, "MarkerBot"))
    rc, out = run_register(str(player_py), {"total_runs": 0, "players": {}}, tmp_path)
    assert rc == 0, out
    lb_result = yaml.safe_load((tmp_path / "leaderboard.yaml").read_text())
    assert lb_result["players"]["MarkerBot"]["display_name"] == "Marker Bot"
    assert not marker.exists()


def test_register_reports_unusable_files(tmp_path):
    """Each kind of unusable file keeps its ERROR line and exit code."""
    cases = {
        "broken.py": ("def not valid\n", "Failed to import"),
        "wrong.py": ("class Other:\n    pass\n", "No class matching 'wrong'"),
        "dynamic.py": ("class Dynamic:\n    name = 'a' + 'b'\n", "plain string literal"),
        "notpython.txt": ("class Notpython:\n    pass\n", "Cannot load"),
    }
    for filename, (source, expected) in cases.items():
        player_file = tmp_path / filename
        player_file.write_text(source)
        rc, out = run_register(str(player_file), {"total_runs": 0, "players": {}}, tmp_path)
        assert rc == 1, out
        assert "ERROR: " in out and expected in out, out
