"""Which half of a season run this process is: play, save, or both.

run-season.yml sets SEASON_PHASE; game/season/results.py explains the split. Unset
means both, which is what local simulations and direct runs do.

  SEASON_PHASE    "play", "save" or unset
  SEASON_RESULTS  play: the file to write the results to
                  save: the results themselves
"""

import contextlib
import os
import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from game.season.results import LiveGames, RecordedGames, ReplayedGames


@dataclass(frozen=True)
class Phase:
    lb_path: str  # the leaderboard to work on
    games: LiveGames
    publish: bool  # False: only play. Leave the summary, README and issue alone.


@contextlib.contextmanager
def season_phase(lb_path: str) -> Iterator[Phase]:
    name = os.environ.get("SEASON_PHASE", "")
    if name == "":
        yield Phase(lb_path, LiveGames(), publish=True)
    elif name == "play":
        # Playing moves players between tiers as it goes, so it needs a leaderboard to
        # write to. A throwaway one: save works out the real one for itself.
        games = RecordedGames()
        with tempfile.TemporaryDirectory(prefix="ld-season-") as folder:
            copy = os.path.join(folder, "leaderboard.yaml")
            shutil.copyfile(lb_path, copy)
            yield Phase(copy, games, publish=False)
        Path(os.environ["SEASON_RESULTS"]).write_text(games.to_json())
    elif name == "save":
        yield Phase(lb_path, ReplayedGames(os.environ["SEASON_RESULTS"]), publish=True)
    else:
        raise SystemExit(f"SEASON_PHASE must be 'play', 'save' or unset, not {name!r}")
