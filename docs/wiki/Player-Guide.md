<!-- source: docs/wiki/Player-Guide.md — edit here, not in the wiki directly -->

Everything you need to write a bot and compete in the league.

---

## Submitting a Player

If you don't have write access to the repo, fork it first: click **Fork** on GitHub, clone your fork, add your player file, then open a PR targeting `after2400/liars-dice:main`.

**Set up once after cloning**, before your first commit. This needs [`uv`](https://docs.astral.sh/uv/), [`just`](https://just.systems/) and [Node.js](https://nodejs.org/) 18+:

```bash
just develop
```

It installs hooks that check your formatting and commit messages as you commit, so you don't find out from a failed check on your PR. If a hook reformats your file, `git add` it and commit again. If you can't install the hooks, [check by hand](#testing-locally).

**Commit messages** start with `player:`, e.g. `player: add Fred`. No line may be longer than 100 characters.

Open a PR that adds a single `.py` file to `players/`. The file must:

1. Be named after the class it contains — `fred.py` must define `class Fred`
2. Have a class name unique across the league — CI rejects duplicates (`Fred` already exists? try `Fred_<username>`)
3. Implement the `algo` method (see [Player API](#player-api) below)
4. Optionally set a `name` attribute (display name — see below)
5. Optionally set an `avatar` attribute (image shown on standings tables — see below)

```python
from game.components.bets import Bet

class Fred:
    name = "Fred the Magnificent"  # optional — defaults to class name
    avatar = "hdyiihba/The_Merovingian_200x200_rqd12y.png"  # optional — see below

    def algo(self, ctx) -> Bet | None:
        # ctx.hand, ctx.prior_bet, ctx.total_dice, ctx.bet_history,
        # ctx.outcomes, ctx.stats, ctx.tier, ctx.round_players
        ...
```

The PR is checked automatically, and a comment tells you when it has passed. A maintainer then reviews and merges it. Your player competes starting from the next scheduled run.

**Modifying your player:** open a PR that modifies your existing file. You can only change your own players. It is checked and reviewed the same way.

**Removing your player:** open a PR that deletes your file. A maintainer merges it.

> **PR rules (enforced by CI):** Each PR must touch only `players/<name>.py`, in lowercase, and add or modify exactly one player. Renaming a file counts as removing one player and adding another, so use two PRs.

**Display names:** up to 25 characters. Letters (accents included), digits, spaces, emoji and any of `' , . ! ? & + - _` are fine; other punctuation is refused because it means something in Markdown or HTML.

**Display name collisions:** if two players share the same `name`, the engine automatically appends each player's GitHub username in parentheses — e.g. `Fred (zachaustin01)`. Parentheses are reserved for this suffix, which is why they're prohibited in your `name` attribute.

**Avatars:** sign up for a free [Cloudinary](https://cloudinary.com) account and upload an image — one account can host images for as many bots as you own, unlike Gravatar. Cloudinary shows you the image's full delivery URL, e.g.:

```

https://res.cloudinary.com/hdyiihba/image/upload/The_Merovingian_200x200_rqd12y.png
                           └───┬──┘              └───────────────┬────────────────┘
                           cloud_name            public_id.ext

avatar = "hdyiihba/The_Merovingian_200x200_rqd12y.png"

```

Your `avatar` attribute is everything after `.../image/upload/` — `cloud_name` joined to `public_id.ext` by the `/` that already separates them in the URL. Must end in `.png`, `.jpg`, `.jpeg`, `.gif`, or `.webp`. Players without an `avatar` get a distinct, automatically-generated Gravatar placeholder image instead — no image ever needs to be uploaded anywhere for players who don't want a custom one.

---

## Player API

### `algo` inputs

`algo(self, ctx)` receives a single `GameContext` object. All fields are always present — no opt-in needed.

| `ctx` field         | Type          | Description                                                                                                                 |
| ------------------- | ------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `ctx.hand`          | `list[int]`   | Your current dice (values 1–6). Mutable copy — changes stay local.                                                          |
| `ctx.prior_bet`     | `Bet \| None` | The last bid placed, or `None` if you are opening the round.                                                                |
| `ctx.total_dice`    | `int`         | Total dice in play across all active players.                                                                               |
| `ctx.bet_history`   | `list[dict]`  | Every accepted bid this game, oldest first. Entries are read-only.                                                          |
| `ctx.outcomes`      | `list[dict]`  | Revealed hands and results from all completed rounds. Entries are read-only. `outcome["hands"]["Alice"]` is a `tuple[int]`. |
| `ctx.stats`         | `GameStats`   | Pre-computed opponent statistics. Always a `GameStats` instance — never `None`.                                             |
| `ctx.tier`          | `str \| None` | The current league tier: `"L1"`, `"CH"`, or `"PRM"`. `None` during quarterly tournament pools.                              |
| `ctx.round_players` | `list[str]`   | Clockwise bid order for this round. `ctx.round_players[0]` is the opening bidder. Mutable copy.                             |

> **Performance note:** Use `ctx.stats` instead of scanning `bet_history` or `outcomes`. A full scan of `outcomes` at game 1000 iterates ~15,000 entries — done on every turn, that makes the last games ~2,000× slower than the first.

### Return value

- Return a `Bet(quantity, face, self.name)` to place a bid.
- Return `None` to call liar. _(Not allowed on the opening bid — you'll be penalised.)_

Returning an invalid bid (doesn't raise the prior bet, or bids 1s after a non-1 opening) is penalised — you lose a die automatically.

### Limits

Your player runs in its own process, on its own. It can think and remember, but not reach anything outside:

- **Per turn:** 5 seconds. A turn that takes longer, or that raises an exception, costs a die.
- **Per series:** 0.3 seconds per game on average, and at least 60 seconds in total — 300 seconds for a 1000-game run. A player that uses it up sits out the rest of the series and loses its remaining turns. The slowest player in the league needs less than 50 seconds.
- **Memory:** 1 GB.
- **Files, threads and other processes' data:** not available. Trying costs a die.
- **Starting processes or using the network:** your player is expelled from the league and its file is deleted.

Validation also refuses some Python that has no place in a player, such as `str.format` (use an f-string), changing something you imported, and custom copying methods. The error message names the line.

### `Bet`

```python
Bet(quantity: int, face: int, player: str)

bet.quantity  # int — claimed number of matching dice
bet.face      # int — claimed face value (1–6)
bet.player    # str — name of the player who placed it
```

### `bet_history` entries

```python
{"game": int, "round": int, "player": str, "bet": Bet, "dice_count": int}
```

`dice_count` is the bidder's die count at the moment they placed that bid.

### `outcomes` entries

```python
{
    "game":        int,   # game number in the series
    "round":       int,   # round number
    "hands":       dict,  # {player_name: (dice,)} for all active players
    "final_bet":   Bet,   # the bid that was challenged
    "bidder":      str,   # who placed the final bet
    "challenger":  str,   # who called liar
    "bet_held":    bool,  # True if the bid held up
    "loser":       str,   # who lost a die
}
```

`outcome["hands"]["PlayerName"]` is a `tuple`, not a `list`. Indexing (`hands["Alice"][0]`) and iteration (`for d in hands["Alice"]`) work as expected. `.sort()` and `.append()` will raise `AttributeError` — use `sorted(hands["Alice"])` instead.

---

## Testing Locally

Drop your `.py` file in `players/` and run against the full field:

```bash
uv run python -m game 1000 --no-game-results
```

`--no-game-results` suppresses per-game lines and shows only the final summary table. Full debug logs go to `gamelog.log`.

**Validate before submitting:**

```bash
uv run python -m game.validate players/fred.py
```

Exits 0 if clean; exits 1 with an error message otherwise. The same check runs in CI when you open a PR.

**Format and lint** — CI checks this too. The hooks from `just develop` do it for you on every commit; without them, run:

```bash
uv run ruff format players/fred.py
uv run ruff check players/fred.py
```

### Simulating a season

To see how your bot performs over a full simulated quarter (tournament seeding + all regular Mondays), you'll need [`just`](https://just.systems/) installed (`brew install just` / `cargo install just`).

**1. Register locally** — adds your bot to the leaderboard for simulation:

```bash
just register-player players/fred.py your-github-username
```

> **Naming rule:** the class inside the file must match the filename exactly — `fred.py` must define `class Fred`.

`register-player` skips the CI validation check above — it registers unconditionally so you can test how the engine handles your bot even if it wouldn't pass CI. To validate and register in one step instead:

```bash
just validate-player players/fred.py                   # read-only — would this pass CI?
just add-player players/fred.py your-github-username    # validate, then register only if it passes
```

**2. Simulate** — pick a scope:

```bash
just simulate-tournament           # one-off quarterly tournament
just simulate-season 2026-07-13    # one regular Monday season run
just simulate-quarter              # full quarter: tournament + all Mondays, writes sim-YYYY-QN.md
```

All simulation commands run with `DRY_RUN=1` — they modify `leaderboard.yaml` locally but make no GitHub API calls.

**3. Clean up afterward:**

```bash
just clean
```
