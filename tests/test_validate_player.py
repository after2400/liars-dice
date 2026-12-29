"""Tests for game/validate.py (run via python -m game.validate)."""

import importlib.util
import pkgutil
import subprocess
import textwrap
import types
from pathlib import Path

import pytest

from game import validate as validate_module
from game.validate import PlayerMetadata, _ast_errors, read_player_metadata

REPO_ROOT = Path(__file__).parent.parent


def _run(player_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["uv", "run", "python", "-m", "game.validate", str(player_path)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )


def test_valid_player(tmp_path):
    """A well-formed player file exits 0."""
    f = tmp_path / "fred.py"
    f.write_text("class Fred:\n    def algo(self, ctx):\n        return None\n")
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_syntax_error(tmp_path):
    """A file with a syntax error exits 1."""
    f = tmp_path / "badplayer.py"
    f.write_text("def this is not valid python\n")
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_module_level_exec(tmp_path):
    """A file with executable code at module level exits 1 (caught before import)."""
    f = tmp_path / "crasher.py"
    f.write_text(
        "raise RuntimeError('boom')\n"
        "\n"
        "class Crasher:\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "module level" in result.stdout.lower()


def test_blocked_import(tmp_path):
    """A file importing a non-whitelisted module exits 1."""
    f = tmp_path / "badimport.py"
    f.write_text(
        "import os\n"
        "\n"
        "class Badimport:\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "not allowed" in result.stdout.lower()


def test_blocked_import_inside_method(tmp_path):
    """A blocked import inside algo() is also rejected (whitelist applies everywhere)."""
    f = tmp_path / "sneaky.py"
    f.write_text(
        "class Sneaky:\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        import inspect\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "not allowed" in result.stdout.lower()


def test_blocked_frame_introspection_via_traceback(tmp_path):
    """A bot that walks the call stack via an exception traceback to reach the
    orchestrator's locals (every player's dice) must be rejected — even though
    it imports nothing. This is The Architect's information leak without `sys`."""
    f = tmp_path / "peeker.py"
    f.write_text(
        "class Peeker:\n"
        "    def algo(self, ctx):\n"
        "        try:\n"
        "            raise ValueError\n"
        "        except ValueError as e:\n"
        "            frame = e.__traceback__.tb_frame.f_back\n"
        "            return frame.f_locals.get('hands') if frame else None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "not allowed" in result.stdout.lower()


def test_blocked_module_pivot_through_logging(tmp_path):
    """Whitelisting `logging` must not hand a bot `logging.os` (env/secret read)
    — attribute reach into a re-exported dangerous module is rejected."""
    f = tmp_path / "pivot.py"
    f.write_text(
        "import logging\n"
        "class Pivot:\n"
        "    def algo(self, ctx):\n"
        "        return logging.os.environ.get('GH_TOKEN')\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "not allowed" in result.stdout.lower()


def test_blocked_logging_submodule_import(tmp_path):
    """`import logging.handlers` (SocketHandler/HTTPHandler — outbound network)
    must be rejected; only top-level stdlib modules are importable."""
    f = tmp_path / "nethandler.py"
    f.write_text(
        "import logging.handlers\n"
        "class Nethandler:\n"
        "    def __init__(self):\n"
        "        self.h = logging.handlers.HTTPHandler('h', '/p')\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "not allowed" in result.stdout.lower()


def test_init_timeout(tmp_path):
    """A player whose __init__ hangs exits 1 within the timeout."""
    f = tmp_path / "hangy.py"
    f.write_text(
        "class Hangy:\n"
        "    def __init__(self):\n"
        "        while True:\n"
        "            pass\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "timed out" in result.stdout.lower()


def test_init_crash(tmp_path):
    """A player whose __init__ raises exits 1."""
    f = tmp_path / "badint.py"
    f.write_text(
        "class Badint:\n"
        "    def __init__(self):\n"
        "        raise ValueError('bad init')\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "instantiation" in result.stdout.lower()


def test_missing_algo(tmp_path):
    """A player without an algo method exits 1."""
    f = tmp_path / "noalgo.py"
    f.write_text("class Noalgo:\n    pass\n")
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "algo" in result.stdout.lower()


def test_missing_class(tmp_path):
    """A file with no class matching the filename exits 1."""
    f = tmp_path / "empty.py"
    f.write_text(
        "class Wrong:\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_name_too_long(tmp_path):
    """A display name over the limit exits 1 (shared rule from game.validate)."""
    f = tmp_path / "toolong.py"
    f.write_text(
        "class Toolong:\n"
        "    name = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'\n"  # 26 chars, over the 25 limit
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "exceeds" in result.stdout


def test_name_with_parens(tmp_path):
    """A display name containing parentheses exits 1."""
    f = tmp_path / "withparens.py"
    f.write_text(
        "class Withparens:\n"
        "    name = 'Bad (name)'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "parentheses" in result.stdout


def test_real_player_alice():
    """Real player alice.py passes validation."""
    result = _run(REPO_ROOT / "players" / "alice.py")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_all_real_players():
    """Every player in players/ passes validation."""
    players_dir = REPO_ROOT / "players"
    failures = []
    for player_file in sorted(players_dir.glob("*.py")):
        result = _run(player_file)
        if result.returncode != 0:
            failures.append(f"{player_file.name}: {result.stdout.strip()}")
    assert not failures, "Players failed validation:\n" + "\n".join(failures)


def test_tier_none_crash_fails_validation(tmp_path):
    """A player reading ctx.tier that crashes when probed fails validation.

    Phase 2's probe now runs inside an isolated worker (Task 11), so a crash
    is only observable as the opaque WORKER_ERROR outcome -- the old
    exception-message text (which happened to contain "tier") is no longer
    available; see game/validate.py's _runtime_errors docstring for why this
    is a deliberate, accepted trade-off.
    """
    f = tmp_path / "tierbug.py"
    f.write_text(
        "class Tierbug:\n"
        "    def algo(self, ctx):\n"
        "        return ctx.tier.upper()  # AttributeError when tier is None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "crashed or timed out" in result.stdout.lower()


def test_valid_player_with_tier_param(tmp_path):
    """A v2 player that reads ctx.tier (possibly None) passes validation."""
    f = tmp_path / "tierok.py"
    f.write_text(
        "class Tierok:\n"
        "    def algo(self, ctx):\n"
        "        multiplier = 0.85 if ctx.tier == 'CH' else 0.82\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_valid_player_with_allowed_imports(tmp_path):
    """A player using whitelisted imports (math, random, logging) passes."""
    f = tmp_path / "legit.py"
    f.write_text(
        "import random\n"
        "import logging\n"
        "from math import comb\n"
        "from game.components.bets import Bet\n"
        "\n"
        "class Legit:\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_v1_player_is_rejected(tmp_path):
    """The v1 positional-arg algo() interface is no longer accepted at all."""
    player_src = textwrap.dedent("""
        from game.components.bets import Bet

        class Legacyplayer:
            name = "LegacyPlayer"
            def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):
                if prior_bet is None:
                    return Bet(1, 2, self.name)
                return None
    """)
    player_file = tmp_path / "legacyplayer.py"
    player_file.write_text(player_src)

    result = subprocess.run(
        ["uv", "run", "python", "-m", "game.validate", str(player_file)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 1
    assert "algo(self, ctx)" in result.stdout


def test_v2_player_no_deprecation_warning(tmp_path):
    """validate does not emit a deprecation warning for v2 algo() signatures."""
    player_src = textwrap.dedent("""
        from game.components.bets import Bet

        class Modernplayer:
            name = "ModernPlayer"
            def algo(self, ctx):
                if ctx.prior_bet is None:
                    return Bet(1, 2, self.name)
                return None
    """)
    player_file = tmp_path / "modernplayer.py"
    player_file.write_text(player_src)

    result = subprocess.run(
        ["uv", "run", "python", "-m", "game.validate", str(player_file)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, f"validate failed: {result.stderr}"
    assert "deprecat" not in result.stdout.lower()
    assert "deprecat" not in result.stderr.lower()


def test_avatar_valid_passes(tmp_path):
    """A well-formed cloud_name/public_id.ext avatar passes validation."""
    f = tmp_path / "hasavatar.py"
    f.write_text(
        "class Hasavatar:\n"
        "    avatar = 'hdyiihba/The_Merovingian_200x200_rqd12y.png'\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_avatar_missing_slash_fails(tmp_path):
    """An avatar string with no '/' separating cloud_name from public_id exits 1."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'no-slash-here'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout
    assert "avatar" in result.stdout.lower()


def test_avatar_bad_cloud_name_fails(tmp_path):
    """Uppercase or invalid characters in cloud_name exit 1."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'BadCloud/public_id.png'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_avatar_bad_public_id_fails(tmp_path):
    """Disallowed characters (e.g. a space) in public_id exit 1."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'hdyiihba/has a space.png'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_avatar_dotdot_rejected(tmp_path):
    """A '..' path segment in public_id exits 1."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'hdyiihba/../secret.png'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_avatar_disallowed_extension_fails(tmp_path):
    """An .svg extension exits 1 (raster formats only)."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'hdyiihba/public_id.svg'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_avatar_missing_extension_fails(tmp_path):
    """A public_id with no extension at all exits 1."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'hdyiihba/public_id'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_avatar_absent_is_valid(tmp_path):
    """No avatar attribute at all is perfectly valid (optional)."""
    f = tmp_path / "noavatar.py"
    f.write_text("class Noavatar:\n    def algo(self, ctx):\n        return None\n")
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_avatar_trailing_newline_fails(tmp_path):
    """An avatar value with a trailing newline exits 1 — '\\Z' must not match before a trailing newline."""
    f = tmp_path / "badavatar.py"
    f.write_text(
        "class Badavatar:\n"
        "    avatar = 'hdyiihba/public_id.png\\n'\n"
        "    def algo(self, hand, prior_bet, total_dice, bet_history, outcomes):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_avatar_folder_nested_public_id_passes(tmp_path):
    """A public_id containing folder slashes (legal in Cloudinary) passes validation."""
    f = tmp_path / "hasavatar.py"
    f.write_text(
        "class Hasavatar:\n"
        "    avatar = 'hdyiihba/players/merovingian.png'\n"
        "    def algo(self, ctx):\n"
        "        return None\n"
    )
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


# --- Phase 1 name rules (from-imports and indirect access) ---
#
# These call _ast_errors directly: no player code runs, so one case is cheap.


def _errors_for(prelude: str = "", body: str = "return None") -> list[str]:
    """Phase 1 errors for an otherwise valid player with `prelude`/`body` added."""
    return _ast_errors(
        f"{prelude}\n\nclass Bot:\n    def algo(self, ctx):\n        {body}\n", "bot"
    )


@pytest.mark.parametrize(
    "statement",
    [
        # plain
        "from logging import os",
        "from logging import sys",
        "from typing import sys",
        # aliased: the source name is what counts
        "from logging import os as o",
        "from logging import sys as harmless",
        "from logging import getLogger, os as o",
        # star
        "from logging import *",
        "from math import *",
        "from game.components.bets import *",
        # re-exported under another name
        "from collections import _sys",
        "from enum import bltns",
        "from random import _os as o",
        # other modules outside the whitelist
        "from dataclasses import inspect",
        "from logging import io",
        "from logging import threading",
        "from logging import time",
        # a submodule, i.e. the refused dotted form in disguise
        "from logging import config",
        "from logging import handlers",
        "from logging import handlers as h",
        # logging offers only what it takes to get a logger and use it
        "from logging import FileHandler",
        "from logging import StreamHandler as S",
        "from logging import basicConfig",
        "from logging import info",
        # private helpers and names that evaluate code or look up by string
        "from random import _urandom",
        "from operator import attrgetter",
        "from types import CodeType",
        "from typing import get_type_hints",
        # game modules offer only their player-facing names
        "from game.components.bets import logging",
        "from game.components.bets import logger",
        "from game.components.context import MappingProxyType",
        "from game.components.context import _ReadOnlySequence",
        "from game.components.stats import defaultdict",
        # binds the whole `game` package rather than the named module
        "import game.components.bets",
        "import game.components.bets as bets",
    ],
)
def test_blocked_import_forms(statement):
    """Rejected at module level and inside algo() alike."""
    for errors in (_errors_for(prelude=statement), _errors_for(body=statement)):
        # Star imports are also a syntax error inside a function, but only at
        # compile time -- ast.parse accepts them, so the check must catch both.
        assert len(errors) == 1, errors
        assert "not allowed" in errors[0]


@pytest.mark.parametrize(
    "statement",
    [
        "from __future__ import annotations",
        "from collections import Counter, abc, defaultdict",
        "from dataclasses import dataclass, field",
        "from functools import lru_cache",
        "from logging import DEBUG, Logger, NullHandler, getLogger",
        "from math import comb as os",  # only the source name matters
        "from operator import itemgetter",
        "from random import Random",
        "from typing import Optional",
        "from game.components.bets import FACES, Bet, bet_grader, bet_validator",
        "from game.components.context import GameContext",
        "from game.components.stats import GameStats",
    ],
)
def test_allowed_import_forms(statement):
    assert _errors_for(prelude=statement) == []


@pytest.mark.parametrize(
    "expression",
    [
        # getattr is checkable only when called directly with a literal name
        "getattr(ctx, 'os')",
        "getattr(ctx, '__globals__', None)",
        "getattr(ctx, 'o' + 's')",
        "getattr(ctx, ctx.tier)",
        "getattr(*ctx.hand)",
        "map(getattr, ctx.hand)",
        # namespaces as dicts
        "vars(ctx)",
        "globals()",
        "locals()",
        "ctx.__dict__",
        "__builtins__",
        "__loader__",
        "__spec__",
        # other ways to look an attribute up, or to enumerate classes
        "ctx.__getattribute__('hand')",
        "len.__self__",
        "object.__subclasses__()",
        # a blocked builtin is blocked by reference, not only when called
        "eval('1')",
        "map(eval, ctx.hand)",
        "[open]",
    ],
)
def test_blocked_indirect_access(expression):
    errors = _errors_for(body=f"return {expression}")
    assert errors
    assert all("not allowed" in e for e in errors)


@pytest.mark.parametrize("module", ["logging", "log"])
@pytest.mark.parametrize(
    "expression",
    [
        "{}.FileHandler",
        "{}.StreamHandler()",
        "{}.basicConfig()",
        "{}.lastResort",
        "{}.root",
        "{}.info('x')",  # installs a handler on first use
        # the module may not be passed around, where its use can't be followed
        "{}",
        "[{}]",
        "getattr({}, 'getLogger')",
        "(lambda m={}: m)()",
    ],
)
def test_blocked_logging_use(module, expression):
    prelude = "import logging" if module == "logging" else f"import logging as {module}"
    errors = _errors_for(prelude=prelude, body=f"return {expression.format(module)}")
    assert errors
    assert all("not allowed" in e for e in errors)


def test_ordinary_logging_use_is_allowed():
    prelude = (
        "import logging\n"
        "logger = logging.getLogger(__name__)\n"
        "def setup() -> logging.Logger:\n"
        "    quiet = logging.getLogger('quiet')\n"
        "    quiet.setLevel(logging.DEBUG)\n"
        "    quiet.addHandler(logging.NullHandler())\n"
        "    return quiet\n"
    )
    assert _errors_for(prelude=prelude, body="logger.info('x')") == []


def test_logging_must_be_imported_at_the_top():
    in_class = "class Holder:\n    import logging\n"
    for errors in (_errors_for(prelude=in_class), _errors_for(body="import logging")):
        assert len(errors) == 1
        assert "top of the file" in errors[0]


def test_blocked_attribute_in_class_pattern():
    """`case C(attr=x)` reads an attribute without an ast.Attribute node."""
    pattern = "match ctx:\n            case object({}=x):\n                return x"
    assert any("not allowed" in e for e in _errors_for(body=pattern.format("os")))
    assert _errors_for(body=pattern.format("tier")) == []


def test_getattr_with_literal_name_is_allowed():
    assert _errors_for(body="return getattr(ctx.stats, 'dice_counts', {}).get('x')") == []


def test_import_only_names_are_usable_as_attributes():
    """The import-only list must not cost bots ordinary attribute names."""
    assert _errors_for(body="self.config = self.time = None") == []


def test_whitelisted_modules_do_not_hand_over_other_modules():
    """No whitelisted module may offer a from-import of a module outside the whitelist.

    Driven by the running interpreter, so a Python upgrade that adds a
    re-export fails here instead of silently widening the whitelist.
    """
    # Not logging: its rule follows the name it was imported as, so no other
    # module may supply it.
    allowed = (validate_module._ALLOWED_STDLIB | {"collections.abc"}) - {"logging"}
    leaks = []
    for module_name in sorted(validate_module._ALLOWED_STDLIB):
        module = importlib.import_module(module_name)
        offered = {
            n: v.__name__ for n, v in vars(module).items() if isinstance(v, types.ModuleType)
        }
        for sub in pkgutil.iter_modules(getattr(module, "__path__", [])):
            offered[sub.name] = f"{module_name}.{sub.name}"
        leaks += [
            f"{module_name}.{name} -> {target}"
            for name, target in offered.items()
            if target not in allowed and validate_module._imported_name_allowed(module_name, name)
        ]
    assert not leaks, f"add to _BLOCKED_ATTRS or _BLOCKED_IMPORT_NAMES: {leaks}"


def test_whitelisted_modules_do_not_lead_to_dangerous_modules():
    """Following non-blocked attributes from a whitelisted module, through any
    number of modules, must never arrive at one of these."""
    dangerous = {
        *("os", "posix", "sys", "builtins", "importlib", "_frozen_importlib", "inspect"),
        *("subprocess", "socket", "io", "_io", "_thread", "threading", "ctypes", "marshal"),
        *("runpy", "pty", "traceback", "linecache", "gc", "signal", "pickle", "ast", "dis"),
        "logging",  # usable only through an import the validator can see
    }
    # Starting from logging itself is pointless: its few usable names are checked below.
    start = sorted(validate_module._ALLOWED_STDLIB - {"logging"})
    queue = [(m, importlib.import_module(m)) for m in start]
    seen = {id(module) for _, module in queue}
    leaks = []
    while queue:
        path, module = queue.pop(0)
        for name, value in vars(module).items():
            if not isinstance(value, types.ModuleType) or name in validate_module._BLOCKED_ATTRS:
                continue
            if value.__name__ in dangerous:
                leaks.append(f"{path}.{name} -> {value.__name__}")
            elif id(value) not in seen:
                seen.add(id(value))
                queue.append((f"{path}.{name}", value))
    assert not leaks, f"add to _BLOCKED_ATTRS: {leaks}"


def test_explicitly_allowed_names_exist():
    """The explicit allowlists must not drift from the modules they describe."""
    allowlists = {
        **validate_module._ALLOWED_GAME_MODULES,
        "logging": validate_module._ALLOWED_LOGGING_NAMES,
    }
    for module_name, names in allowlists.items():
        module = importlib.import_module(module_name)
        assert not [n for n in names if not hasattr(module, n)], module_name
        assert not [n for n in names if isinstance(getattr(module, n), types.ModuleType)]


@pytest.mark.parametrize(
    "player_file", sorted((REPO_ROOT / "players").glob("*.py")), ids=lambda p: p.stem
)
def test_real_player_passes_ast_phase(player_file):
    """Tightening Phase 1 must not reject a bot already in the league."""
    assert _ast_errors(player_file.read_text(), player_file.stem) == []


# --- declared source encodings ---


def _latin1_bot(name: bytes) -> bytes:
    return (
        b"# coding: latin-1\nclass Encoded:\n    name = '" + name + b"'\n"
        b"    def algo(self, ctx):\n        return None\n"
    )


def test_declared_encoding_is_accepted(tmp_path):
    f = tmp_path / "encoded.py"
    f.write_bytes(_latin1_bot("Zo\u00eb".encode("latin-1")))
    result = _run(f)
    assert result.returncode == 0, result.stdout + result.stderr


def test_phase_1_checks_the_source_as_python_decodes_it(tmp_path, monkeypatch, capsys):
    """These bytes are 13 characters as UTF-8 but 26, over the name limit, as declared."""
    monkeypatch.setattr(
        validate_module, "_runtime_errors", lambda *_: pytest.fail("reached Phase 2")
    )
    f = tmp_path / "encoded.py"
    f.write_bytes(_latin1_bot(("\u00e9" * 13).encode("utf-8")))
    with pytest.raises(SystemExit) as exit_info:
        validate_module.validate(str(f))
    assert exit_info.value.code == 1
    assert "exceeds" in capsys.readouterr().out


# --- read_player_metadata ---


def test_metadata_reads_plain_and_annotated_assignments():
    source = "class FooBot:\n    name = 'Foo'\n    avatar: str = 'cloud/foo.png'\n"
    assert read_player_metadata(source, "foobot") == PlayerMetadata(
        "FooBot", "Foo", "cloud/foo.png"
    )


def test_metadata_defaults():
    """No name means the class name; a bare annotation assigns nothing."""
    source = "class FooBot:\n    avatar: str\n"
    assert read_player_metadata(source, "foobot") == PlayerMetadata("FooBot", "FooBot", None)


def test_metadata_without_a_matching_class():
    assert read_player_metadata("class Other:\n    pass\n", "foobot") is None


@pytest.mark.parametrize("attr", ["name", "avatar"])
@pytest.mark.parametrize("value", ["'a' + 'b'", "f'x'", "None", "OTHER"])
def test_metadata_rejects_non_literals(attr, value):
    with pytest.raises(ValueError, match=f"'{attr}' attribute must be a plain string literal"):
        read_player_metadata(f"class Foo:\n    {attr} = {value}\n", "foo")


def test_metadata_honours_the_encoding_declaration():
    source = "# coding: latin-1\nclass Foo:\n    name = 'Zo\u00eb'\n".encode("latin-1")
    assert read_player_metadata(source, "foo").name == "Zo\u00eb"


@pytest.mark.parametrize(
    "player_file", sorted((REPO_ROOT / "players").glob("*.py")), ids=lambda p: p.stem
)
def test_metadata_matches_the_real_class(player_file):
    """Parsing gives what importing the file gives, for every bot in the league."""
    metadata = read_player_metadata(player_file.read_bytes(), player_file.stem)
    spec = importlib.util.spec_from_file_location(player_file.stem, player_file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    player_class = getattr(module, metadata.class_name)
    assert metadata == PlayerMetadata(
        player_class.__name__,
        getattr(player_class, "name", player_class.__name__),
        getattr(player_class, "avatar", None),
    )


# --- rules added with the worker lockdown ---

_BODY = """
class Probe:
    def algo(self, ctx):
{body}
        return None
"""


def _errors(body: str = "        pass", header: str = "", class_body: str = "") -> list[str]:
    source = header + _BODY.format(body=body)
    if class_body:
        source = source.replace("class Probe:\n", f"class Probe:\n    {class_body}\n")
    return _ast_errors(source, "probe")


@pytest.mark.parametrize(
    "body",
    [
        "        x = '{}'.format(1)",
        "        x = str.format('{}', 1)",
        "        x = '{a}'.format_map({'a': 1})",
        "        f = getattr('{}', 'format')",
    ],
)
def test_string_templates_are_refused(body):
    assert _errors(body)


def test_f_strings_and_the_format_builtin_are_fine():
    assert _errors("        x = f'{ctx.total_dice:>3}' + format(1.5, '.2f') + '%d' % 3") == []


@pytest.mark.parametrize(
    "class_body",
    [
        "def __reduce__(self): return ''",
        "def __copy__(self): return self",
        "async def __deepcopy__(self, memo): return self",
        "__getstate__ = None",
        "__match_args__ = ('a',)",
        "from random import choice as __setstate__",
        "x, __reduce_ex__ = 1, 2",
    ],
)
def test_copying_and_matching_hooks_are_refused(class_body):
    assert any("not allowed" in e for e in _errors(class_body=class_body))


@pytest.mark.parametrize(
    "body",
    [
        "        random.random = None",
        "        del random.random",
        "        random.x[0] = 1",
        "        random.x += 1",
        "        Bet.quantity = 1",
        "        setattr(Bet, 'quantity', 1)",
        "        delattr(Bet, 'quantity')",
        "        r = random",
        "        setattr(random, 'random', None)",
        "        setattr(self, 'a' + 'b', 1)",
        "        s = setattr",
        "        setattr(self, '__copy__', None)",
        "        import math\n        m = math",
    ],
)
def test_changing_or_passing_around_imports_is_refused(body):
    header = "import random\nfrom game.components.bets import Bet\n"
    assert _errors(body, header=header)


def test_ordinary_use_of_imports_and_attributes_is_fine():
    body = """        import math
        self.total = math.floor(random.random() * 3)
        self.seen = {}
        self.seen[ctx.total_dice] = Bet(1, 2, None)
        setattr(self, "count", 1)"""
    header = "import random\nfrom game.components.bets import Bet\n"
    assert _errors(body, header) == []


def test_modules_cannot_become_class_attributes():
    assert _errors(class_body="import random")
    assert _errors(class_body="if True: import random")


@pytest.mark.parametrize("helper", ["wraps", "update_wrapper", "WRAPPER_ASSIGNMENTS"])
def test_attribute_copying_helpers_are_refused(helper):
    assert _errors(header=f"from functools import {helper}\n")
    assert _errors(f"        x = functools.{helper}", header="import functools\n")


def test_other_functools_are_fine():
    assert _errors("        x = functools.reduce", header="import functools\n") == []
    assert _errors(header="from functools import lru_cache\n") == []


@pytest.mark.parametrize(
    "name",
    [
        "Liar², Pants on Fire",
        "HAL 9000",
        "Dr. Evil",
        "Señor O'Neil",
        "R&D",
        "🦊 Fox",
        "Mr_Bot",
        "リリ",
    ],
)
def test_display_names_allowed(name):
    assert validate_module.validate_display_name(name) is None


@pytest.mark.parametrize(
    "name",
    [
        "",
        " Padded",
        "Padded ",
        "<b>Bold</b>",
        "a|b",
        "@someone",
        "[x]",
        "*x*",
        "`x`",
        "#1",
        "a\\b",
        "&lt;",
        ":smile:",
        "www.example",
        "two\nlines",
        "zero\u200bwidth",
        "right\u202eleft",
        "no\u00a0break",
    ],
)
def test_display_names_refused(name):
    assert validate_module.validate_display_name(name)


def test_every_registered_display_name_is_still_allowed():
    import yaml

    players = yaml.safe_load((REPO_ROOT / "leaderboard.yaml").read_text())["players"]
    refused = {
        n: validate_module.validate_display_name(p["display_name"]) for n, p in players.items()
    }
    assert not {n: e for n, e in refused.items() if e}


def test_forbidden_operation_during_the_probe_is_reported(tmp_path):
    """Phase 2 on its own, as for something Phase 1 let through."""
    f = tmp_path / "probe.py"
    f.write_text("import os\nclass Probe:\n    def algo(self, ctx):\n        os.system('true')\n")
    assert "forbidden operation" in validate_module._runtime_errors(str(f), "Probe")[0]
    f.write_text("import os\nos.system('true')\nclass Probe:\n    def algo(self, ctx): pass\n")
    assert "os.system" in validate_module._runtime_errors(str(f), "Probe")[0]
