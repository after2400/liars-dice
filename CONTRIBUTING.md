# Contributing

**Looking to submit a player bot?** Do the setup below, then see the **[Wiki](https://github.com/after2400/liars-dice/wiki)** — rules, player API, and how to join.

The setup is for everyone, on forks too. Most of the rest is about working on the engine itself.

---

## Setup

- [uv](https://docs.astral.sh/uv/) — Python package manager; also manages the Python version
- [just](https://just.systems/) — task runner (`brew install just` / `cargo install just` / [other](https://just.systems/man/en/packages.html))
- [Node.js](https://nodejs.org/) 18+ — required for the commitlint pre-commit hook
- [Prettier](https://prettier.io/) — only for changes to Markdown, YAML or JSON files (`npm install -g prettier`)

Run `just develop` once after cloning, before your first commit. It installs the remaining tools and activates the pre-commit hooks, which check formatting and commit messages the same way CI does.

---

## Submitting a PR

Always submit PRs from a **feature branch**, not from your fork's `main`. PRing from `main` prevents the repo's auto-update bot from rebasing your branch when it falls behind — GitHub won't push a merge commit onto a fork's `main`.

```bash
git checkout -b my-player-name
# make your changes
git push origin my-player-name
# open the PR from that branch
```

A branch for a player can have any name. For changes to anything else, start it with `breaking/`, `feature/`, `fix/` or `chore/`, for the version bump it should cause: major, minor, patch or none (e.g. `fix/security-hardening`, or `fix/250-security-hardening` if it is for issue 250).

---

## Running Locally

Requires [`uv`](https://docs.astral.sh/uv/) and [`just`](https://just.systems/).

```bash
# one-time dev setup
just develop
```

### Tests and linting

```bash
just pytest tests/test_main.py   # targeted run — pass any path or node id
just pytest-players              # player sandbox tests (player_tests/ only)
just pytest-all                  # full engine + integration test suite
just lint                        # ruff check + format check
```

### Registering a player locally

Before simulating against a new bot, register it in `leaderboard.yaml`:

```bash
just register-player players/foo.py your-github-username
```

**Naming rule:** the class inside the file must match the filename exactly — `players/foo.py` must define `class Foo`.

This runs with `DRY_RUN=1`: it writes to `leaderboard.yaml` locally but makes no GitHub API calls. Use `just clean` afterward to restore it.

**Note:** `register-player` skips the registration CI check (`game.validate`) entirely — useful for seeing how the engine handles a bot that wouldn't pass CI, but it means the bot runs for real with no gate in place. To check first:

```bash
just validate-player players/foo.py                   # read-only — would this pass CI?
just add-player players/foo.py your-github-username    # validate, then register only if it passes
```

### Simulating runs

```bash
just simulate-season               # dry run with today's date
just simulate-season 2026-07-13    # dry run with a specific Monday date
just simulate-tournament           # dry run the next quarterly tournament

# Full quarter — runs tournament + all Mondays in sequence, writes sim-YYYY-QN.md
just simulate-quarter              # next upcoming tournament Monday
just simulate-quarter 2026-07-06   # specific start date
just simulate-quarter 2026-07-06 500  # with custom game count
just simulate-quarter --tui        # with live Textual TUI display

just clean                         # reset leaderboard.yaml and season_summary.md afterward
```

### Running games directly

```bash
uv run python -m game [N_GAMES] [TOP_N] [--tier TIER]
```

Examples:

```bash
uv run python -m game              # 1 game, every player file in players/
uv run python -m game 100 4        # 100 games, all players
uv run python -m game 50 4 --tier PRM   # 50 games, PRM players only
```
