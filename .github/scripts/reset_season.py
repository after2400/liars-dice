#!/usr/bin/env python3
"""Quarterly season reset — runs the tournament and re-seeds all tiers.

Run conditions (handled by run-season.yml):
  - The first run of a new quarter, from its first Monday on (automatic)
  - Any run when force_tournament=true is passed to the workflow

Idempotency: progress is tracked in leaderboard.yaml under `tournament_state`.
Re-running after a failure resumes from the last completed step.

Environment variables:
  N_GAMES           games per pool (default 1000)
  LEADERBOARD_PATH  path to leaderboard.yaml (default leaderboard.yaml)
  SUMMARY_FILE      path to write tournament summary markdown (default season_summary.md)
  SEASON_PHASE      play or save one half of the run (default: both; see game/season/phase.py)
  GH_TOKEN          GitHub token for issue creation (required in CI, except to play)
  GH_REPO           GitHub repo in owner/repo format (required in CI)
"""

import math
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

_SCRIPT_DIR = Path(__file__).parent
_REPO_ROOT = _SCRIPT_DIR.parent.parent

_repo_root_str = str(_REPO_ROOT)
if _repo_root_str not in sys.path:
    sys.path.insert(0, _repo_root_str)

from game.season.phase import season_phase  # noqa: E402
from game.season.results import LiveGames  # noqa: E402
from game.season.tracking import find_issue, post_summary  # noqa: E402
from game.season.utils import (  # noqa: E402
    _load_lb,
    _save_lb,
    _today,  # noqa: F401
    _update_readme,
    current_quarter,
    expel_player,
    form_pools,
    is_tournament_monday,  # noqa: F401
    remove_from_leaderboard,
    run_game_with_retry,
)

_DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")


def _seed_order(data: dict) -> list[str]:
    """Players strongest-first: by tier (PRM first → DED last), then win% within it."""
    from game.components.leaderboard import get_tier_players

    players = data.get("players", {})

    def _win_pct(name: str) -> float:
        ts = players[name].get("tier_stats", {})
        total_w = sum(t.get("wins", 0) for t in ts.values())
        total_g = sum(t.get("games", 0) for t in ts.values())
        return total_w / total_g if total_g else 0.0

    seeded: list[str] = []
    for tier in ("PRM", "CH", "L1", "DED", "inactive"):
        seeded.extend(sorted(get_tier_players(data, tier), key=_win_pct, reverse=True))
    return seeded


def zero_stats(lb_path: str, quarter: str) -> None:
    """Start a new quarter: zero all tier_stats and reset tournament_state. Idempotent.

    If tournament_state.quarter already matches quarter, this is a no-op.

    The state is replaced, not updated: the later steps skip when they find
    their own marker in it (pool_results, issue_created), so a marker left over
    from last quarter would turn this quarter's tournament into a no-op.
    """
    data = _load_lb(lb_path)
    state = data.get("tournament_state") or {}
    if state.get("quarter") == quarter:
        print(f"[skip] zero_stats: already zeroed for {quarter}")
        return

    # Seeding needs the win% that is about to be zeroed, so record it first.
    data["tournament_state"] = {"quarter": quarter, "seeding": _seed_order(data)}
    for player in data.get("players", {}).values():
        player["tier_stats"] = {}
    _save_lb(data, lb_path)
    print(f"[done] zero_stats: all tier_stats cleared for {quarter}")


def _run_pool(pool: list[str], n_games: int, lb_path: str) -> tuple[dict[str, int], list[str]]:
    """Run n_games games for the given pool.

    Returns (wins, offenders): wins is {class_name: win_count} (empty if
    unrecoverable); offenders is every security-violation offender detected
    (see run_game_with_retry). The caller is responsible for
    actually expelling each offender — lb_path is chmod'd read-only for the
    duration of run_pools()'s loop, so expulsion can't happen from in here.
    """
    env = {**os.environ, "LEADERBOARD_PATH": lb_path}
    base_cmd = [
        "uv",
        "run",
        "python",
        "-m",
        "game",
        str(n_games),
        str(len(pool)),
        "--no-game-results",
        "--players",
        *pool,
    ]
    return run_game_with_retry(base_cmd, env, _REPO_ROOT, warn_label=" for pool")


def run_pools(
    lb_path: str, n_games: int, games: LiveGames | None = None, publish: bool = True
) -> None:
    """Form pools from last quarter's standings and run tournament games. Idempotent.

    Players are seeded in the order zero_stats() recorded (see _seed_order).
    Pools are distributed via S-curve. Results stored in
    tournament_state.pool_results. *games* supplies each pool's results, by default
    by playing it now; with *publish* False an offender only leaves this leaderboard.

    Raises if a pool ends without a result. Recording the tournament without that
    pool would make it count as played, so that no later run could make up for it.
    """
    games = games or LiveGames()
    data = _load_lb(lb_path)
    state = data.get("tournament_state") or {}

    if state.get("pool_results"):
        print("[skip] run_pools: pool_results already present")
        return

    # Start from the current roster, not the recorded list: if this run resumes
    # a failed one, players may have joined (they go last) or left since.
    rank = {name: i for i, name in enumerate(state.pop("seeding", []))}
    seeded = sorted(_seed_order(data), key=lambda name: rank.get(name, len(rank)))

    n_players = len(seeded)
    n_pools = max(1, math.ceil(n_players / 8))
    pools = form_pools(seeded, n_pools)

    pool_results: dict[str, dict[str, int]] = {}
    offenders: list[str] = []
    try:
        os.chmod(lb_path, 0o444)
        for i, pool in enumerate(pools):
            key = f"pool_{i}"
            print(f"[run] {key}: {pool}")
            wins, pool_offenders = games.batch(
                key, pool, n_games, lambda pool=pool: _run_pool(pool, n_games, lb_path)
            )
            if not wins:
                raise RuntimeError(f"{key} has no result, so the tournament is not recorded")
            offenders.extend(pool_offenders)
            pool_results[key] = wins
            print(f"[done] {key}: {wins}")
    finally:
        os.chmod(lb_path, 0o644)

    state["pool_results"] = pool_results
    data["tournament_state"] = state
    _save_lb(data, lb_path)
    print(f"[done] run_pools: {n_pools} pool(s) complete")

    # Expelling after the main save (rather than inside the loop, while
    # lb_path is still read-only) avoids a stale in-memory `data` clobbering
    # expel_player's own load/modify/save round-trip.
    for offender in offenders:
        if publish:
            expel_player(lb_path, offender, _REPO_ROOT, _DRY_RUN)
        else:
            remove_from_leaderboard(lb_path, offender)


def assign_placements(lb_path: str, n_games: int) -> None:
    """Assign tier placements from pool_results, top-down by win count.

    Always re-derives from pool_results — safe to re-run.
    """
    from game.components.leaderboard import tier_capacities

    data = _load_lb(lb_path)
    state = data.get("tournament_state") or {}
    pool_results = state.get("pool_results", {})

    if not pool_results:
        print(
            "[warn] assign_placements: no pool_results found — run run_pools() first",
            file=sys.stderr,
        )
        return

    # Flatten pool results: {player: total_wins}
    all_wins: dict[str, int] = {}
    for wins in pool_results.values():
        all_wins.update(wins)

    # Rank all players by wins descending
    ranked = [name for name, _ in sorted(all_wins.items(), key=lambda x: -x[1])]

    n_players = len(data.get("players", {}))
    caps = tier_capacities(n_players)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    idx = 0
    players = data.get("players", {})
    for tier in ("PRM", "CH", "L1", "DED"):
        cap = caps.get(tier, 0)
        for _ in range(cap):
            if idx >= len(ranked):
                break
            name = ranked[idx]
            if name in players:
                players[name]["tier"] = tier
                players[name]["tier_since"] = now
            idx += 1

    _save_lb(data, lb_path)
    print(f"[done] assign_placements: {n_players} players placed")


def _gh_create_issue(title: str, repo: str) -> int:
    """Create a GitHub issue and return its number."""
    if _DRY_RUN:
        print(f"[dry-run] would create issue: {title!r} in {repo}")
        return 0
    result = subprocess.run(
        ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", ""],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh issue create failed: {result.stderr}")
    # `gh issue create` has no --json support; on success it prints the new
    # issue's URL (e.g. https://github.com/owner/repo/issues/123) to stdout.
    url = result.stdout.strip()
    return int(url.rsplit("/", 1)[-1])


def _gh_post_comment(issue_number: int, body_file: str, repo: str) -> None:
    """Post a comment to a GitHub issue from a file."""
    if _DRY_RUN:
        print(f"[dry-run] would post comment to issue #{issue_number} in {repo}")
        return
    post_summary(issue_number, body_file)


def create_season_issue(lb_path: str, quarter: str, summary_file: str) -> None:
    """Create the quarter's tracking issue and post tournament summary. Idempotent."""
    data = _load_lb(lb_path)
    state = data.get("tournament_state") or {}

    if state.get("issue_created"):
        print(f"[skip] create_season_issue: already created for {quarter}")
        return

    repo = os.environ.get("GH_REPO", "")
    if not repo:
        print("[warn] GH_REPO not set — skipping issue creation", file=sys.stderr)
        return

    title = f"{quarter} Season"
    issue_number = None if _DRY_RUN else find_issue(title)
    if issue_number is None:
        issue_number = _gh_create_issue(title, repo)
        print(f"[done] Created issue #{issue_number}: {title}")
    else:
        print(f"[skip] An earlier attempt already created issue #{issue_number}: {title}")

    if os.path.exists(summary_file):
        _gh_post_comment(issue_number, summary_file, repo)
        print(f"[done] Posted tournament summary to #{issue_number}")
    else:
        print(
            f"[warn] summary_file not found — skipping comment on #{issue_number}", file=sys.stderr
        )

    if not _DRY_RUN:
        data["current_season_issue"] = issue_number
        state["issue_created"] = True
        data["tournament_state"] = state
        _save_lb(data, lb_path)
        print(f"[done] current_season_issue set to {issue_number}")


def _write_tournament_summary(summary_file: str, lb_path: str, quarter: str) -> None:
    """Write a markdown summary of tournament results."""
    from game.components.leaderboard import build_display_names

    data = _load_lb(lb_path)
    state = data.get("tournament_state") or {}
    pool_results = state.get("pool_results", {})
    players = data.get("players", {})

    display_names = build_display_names(players)

    lines = [f"# Tournament Summary — {quarter}", ""]

    lines += ["## Tier Placements", ""]
    for tier in ("PRM", "CH", "L1", "DED"):
        in_tier = [n for n, p in players.items() if p.get("tier") == tier]
        if in_tier:
            label = {
                "PRM": "Premier",
                "CH": "Championship",
                "L1": "League One",
                "DED": "Dead Letter",
            }.get(tier, tier)

            def _q(name: str) -> str:
                return f'"{name}"' if "," in name else name

            lines.append(f"**{label}:** " + ", ".join(_q(display_names.get(n, n)) for n in in_tier))
    lines.append("")

    if pool_results:
        lines += ["## Pool Results", ""]
        for pool_key, wins in pool_results.items():
            lines.append(f"### {pool_key.replace('_', ' ').title()}")
            lines.append("| Player | Wins |")
            lines.append("|--------|------|")
            for name, w in sorted(wins.items(), key=lambda x: -x[1]):
                lines.append(f"| {display_names.get(name, name)} | {w} |")
            lines.append("")

    with open(summary_file, "w") as f:
        f.write("\n".join(lines))


def main() -> None:
    n_games = int(os.environ.get("N_GAMES", "1000"))
    lb_path = os.environ.get("LEADERBOARD_PATH", "leaderboard.yaml")
    summary_file = os.environ.get("SUMMARY_FILE", "season_summary.md")
    readme_path = os.environ.get("README_PATH", str(_REPO_ROOT / "README.md"))

    quarter = current_quarter()
    print(f"[reset_season] quarter={quarter} n_games={n_games} lb={lb_path}")

    with season_phase(lb_path) as phase:
        zero_stats(phase.lb_path, quarter=quarter)
        run_pools(phase.lb_path, n_games=n_games, games=phase.games, publish=phase.publish)
        phase.games.finish()
    if not phase.publish:
        print("[done] Games played.")
        return

    assign_placements(lb_path, n_games=n_games)
    _write_tournament_summary(summary_file, lb_path, quarter)
    print(open(summary_file).read())
    create_season_issue(lb_path, quarter=quarter, summary_file=summary_file)
    _update_readme(readme_path, lb_path, dry_run=_DRY_RUN)
    print(
        "[done] README standings updated."
        if not _DRY_RUN
        else "[dry-run] would update README standings."
    )
    print("[done] Quarterly reset complete.")


if __name__ == "__main__":
    main()
