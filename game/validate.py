"""Validate a player file via AST analysis then limited runtime checks.

Two-phase approach:
  Phase 1 (no code execution): import whitelist, absence of module-level
  executable statements, class structure, algo signature, display name.
  Phase 2 (runtime, only if Phase 1 passes): instantiation and tier=None
  probe — safe because Phase 1 already enforced the import whitelist.

Usage:
    uv run python -m game.validate players/fred.py

Exits 0 on success, 1 on any failure.
"""

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from game.components.isolation import protocol
from game.components.isolation.pool import WorkerPool
from game.components.isolation.worker import WorkerConfig

# Wall-clock budget for the isolated instantiate-and-probe worker. Replaces
# the old in-process SIGALRM-based _INSTANTIATION_TIMEOUT (10s) -- same
# magnitude, but enforced by WorkerPool's real process kill() rather than a
# signal handler, which can't interrupt a blocking native/C-level call.
_PROBE_TIMEOUT_S = 10.0

# Empty-history probe turn: (hand, prior_bet, total_dice, tier, round_players,
# log_len). Matches worker.py's _build_args turn-tuple shape. No shared
# read-model is wired up -- worker.py already falls back to empty
# bet_history/outcomes when WorkerConfig.readmodel_name is None.
_PROBE_TURN = ([], None, 10, None, [], 0)

# Fixed seed for the one-shot probe worker -- determinism doesn't matter here.
_PROBE_SEED = b"\x00" * 32

MAX_NAME_LEN = 25


# --- display-name rules (imported by registration and rename scripts) ---


def validate_display_name(name: str) -> str | None:
    """Return an error message if `name` is an invalid display name, else None.

    The single source of truth for the display-name rules. Imported by the
    registration and rename scripts so the length limit and the parenthesis
    rule can never drift apart across the three places that enforce them.
    """
    if len(name) > MAX_NAME_LEN:
        return f"name '{name}' exceeds {MAX_NAME_LEN} characters"
    if "(" in name or ")" in name:
        return "name may not contain parentheses (reserved for username suffix)"
    return None


# --- avatar rules (imported by registration and rename scripts) ---

_CLOUD_NAME_RE = re.compile(r"^[a-z0-9-]+\Z")
_PUBLIC_ID_EXT_RE = re.compile(r"^[A-Za-z0-9_./-]+\Z")
_AVATAR_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "gif", "webp"})


def validate_avatar(value: str) -> str | None:
    """Return an error message if `value` is not a valid avatar identifier, else None.

    Expects "cloud_name/public_id.ext" — the substring of a Cloudinary
    delivery URL that comes after ".../image/upload/". This is the single
    source of truth, imported by registration and sync scripts. The host
    (`res.cloudinary.com`) is always a literal in the code that renders this
    value, never derived from it, so no value that passes here can ever
    redirect an <img> tag off Cloudinary's domain.
    """
    if not isinstance(value, str) or "/" not in value:
        return f"avatar '{value}' must be in the form 'cloud_name/public_id.ext'"
    cloud_name, public_id_ext = value.split("/", 1)
    if not _CLOUD_NAME_RE.match(cloud_name):
        return (
            f"avatar cloud_name '{cloud_name}' is not valid "
            "(lowercase letters, digits, and hyphens only)"
        )
    if ".." in public_id_ext:
        return f"avatar public_id '{public_id_ext}' may not contain '..'"
    if not _PUBLIC_ID_EXT_RE.match(public_id_ext):
        return (
            f"avatar public_id '{public_id_ext}' is not valid "
            "(letters, digits, '_', '-', '.', '/' only)"
        )
    ext = public_id_ext.rsplit(".", 1)[-1] if "." in public_id_ext else ""
    if ext not in _AVATAR_EXTENSIONS:
        return f"avatar '{value}' must end with one of: {', '.join(sorted(_AVATAR_EXTENSIONS))}"
    return None


# --- import whitelist ---

# Allowed top-level stdlib packages. No network, no filesystem, no introspection.
_ALLOWED_STDLIB: frozenset[str] = frozenset(
    {
        "__future__",
        "abc",
        "collections",
        "copy",
        "dataclasses",
        "enum",
        "functools",
        "itertools",
        "logging",
        "math",
        "operator",
        "random",
        "types",
        "typing",
    }
)

# game.* submodules players are allowed to import from, and the names each one
# offers them. Anything else those modules happen to hold (their own imports,
# loggers, private helpers) is not part of the player API.
_ALLOWED_GAME_MODULES: dict[str, frozenset[str]] = {
    "game.components.bets": frozenset({"FACES", "Bet", "bet_grader", "bet_validator"}),
    "game.components.context": frozenset({"GameContext"}),
    "game.components.stats": frozenset({"GameStats"}),
}

# The only names players may use from `logging`, by import or as `logging.<name>`.
# Enough to get a logger and use it. The rest of the module opens files, exposes
# streams or, like logging.info(), installs a handler that does.
_ALLOWED_LOGGING_NAMES: frozenset[str] = frozenset(
    {
        "CRITICAL",
        "DEBUG",
        "ERROR",
        "INFO",
        "NOTSET",
        "WARNING",
        "Logger",
        "NullHandler",
        "getLogger",
    }
)

# Names a whitelisted stdlib module would hand over via `from X import name`
# although they are modules outside the whitelist. Import-only: unlike
# _BLOCKED_ATTRS these are not refused as attribute names, because nothing
# dangerous is reachable through them and bots may reasonably use e.g. `self.re`.
_BLOCKED_IMPORT_NAMES: frozenset[str] = frozenset(
    {"contextlib", "copyreg", "keyword", "re", "stdlib_re", "warnings"}
)


def _import_allowed(module: str) -> bool:
    if module.startswith("game"):
        return module in _ALLOWED_GAME_MODULES
    if module.split(".")[0] not in _ALLOWED_STDLIB:
        return False
    # Only top-level stdlib modules are importable. Dotted submodules can expose
    # capabilities the top-level package doesn't (e.g. logging.handlers brings
    # SocketHandler/HTTPHandler — outbound network); no whitelisted module needs
    # one, so the whole dotted form is refused rather than enumerated.
    return "." not in module


# --- AST phase ---

# Module-level node types that require no execution.
# Assignments are allowed because the import whitelist prevents dangerous symbols
# from being available (e.g. `logger = logging.getLogger(__name__)` is fine).
_SAFE_TOPLEVEL = (
    ast.Import,
    ast.ImportFrom,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Assign,
    ast.AnnAssign,
    ast.AugAssign,
)

# Module globals that lead back to the builtins or the import machinery. Blocked
# both as bare names and as attributes.
_BLOCKED_MODULE_GLOBALS: frozenset[str] = frozenset({"__builtins__", "__loader__", "__spec__"})

# Builtins that allow arbitrary code execution or unsafe I/O, or that expose a
# namespace as a dict (and so any name in it, past the attribute check) —
# blocked everywhere in the file so they can't be used inside algo() either.
# Any reference counts, not just a direct call: a builtin bound to another name
# is the same builtin.
_BLOCKED_BUILTINS: frozenset[str] = (
    frozenset({"exec", "eval", "__import__", "compile", "open", "globals", "locals", "vars"})
    | _BLOCKED_MODULE_GLOBALS
)

# Attribute names that expose interpreter internals — blocked anywhere in the
# file (as attribute access, as a call, or as a name imported from a module).
# Escape classes:
#   1. Call-frame / traceback / generator introspection: reaching the running
#      orchestrator's frame lets a bot read `hands` (every player's dice). This
#      needs no import — an exception's __traceback__ or a generator's gi_frame
#      is enough — so the import whitelist cannot stop it; the attribute names
#      must be. (See The Architect.)
#   2. Pivots into a dangerous module re-exported by an allowed one: whitelisting
#      `logging` otherwise hands a bot `logging.os` (env/secret read),
#      `logging.sys`, `logging.socket`, etc. Some re-exports are aliased, so
#      the alias must be listed as well as the module's own name.
#      tests/test_validate_player.py walks the whitelisted modules and fails if
#      a Python upgrade adds a re-export this list misses.
#   3. Indirect lookup: attributes and helpers that fetch another attribute by
#      string, or list every class in the process, bypassing the names above.
#   4. Stdlib helpers that evaluate strings or raw bytecode, or that read or
#      write another module's namespace.
# This is a denylist and cannot be exhaustive. It narrows what a player can reach;
# it is not a security boundary.
_BLOCKED_ATTRS: frozenset[str] = _BLOCKED_MODULE_GLOBALS | frozenset(
    {
        # frame / traceback / generator-coroutine frame introspection
        "f_back",
        "f_locals",
        "f_globals",
        "f_code",
        "f_builtins",
        "gi_frame",
        "cr_frame",
        "ag_frame",
        "tb_frame",
        "tb_next",
        "__traceback__",
        "_getframe",
        # function / class internals that reach module globals or code objects
        "__globals__",
        "__code__",
        "__closure__",
        "gi_code",
        "cr_code",
        "ag_code",
        # pivots into re-exported dangerous stdlib modules (e.g. logging.os)
        "os",
        "sys",
        "subprocess",
        "socket",
        "importlib",
        "builtins",
        "traceback",
        "ctypes",
        "marshal",
        "runpy",
        "pty",
        "_lazy_annotationlib",
        "_os",
        "_sys",
        "_thread",
        "annotationlib",
        "bltns",
        "inspect",
        "io",
        "threading",
        # indirect lookup
        "__dict__",
        "__getattribute__",
        "__self__",
        "__subclasses__",
        "attrgetter",
        "methodcaller",
        # evaluate strings / bytecode, or touch another module's namespace
        "CodeType",
        "ForwardRef",
        "_FuncBuilder",
        "_convert_",
        "_create_fn",
        "evaluate_forward_ref",
        "get_type_hints",
        "global_enum",
        "singledispatch",
        "singledispatchmethod",
    }
)

_BLOCKED_NAMES: frozenset[str] = _BLOCKED_ATTRS | _BLOCKED_BUILTINS


def _imported_name_allowed(module: str, name: str) -> bool:
    """Whether `from <module> import <name>` is acceptable, `module` itself being allowed.

    `name` is the name in the source module, so an `as` alias has no bearing.
    """
    if name == "*":
        return False  # binds names this check would never see
    if module in _ALLOWED_GAME_MODULES:
        return name in _ALLOWED_GAME_MODULES[module]
    if module == "logging":
        return name in _ALLOWED_LOGGING_NAMES
    return not name.startswith("_") and name not in _BLOCKED_NAMES | _BLOCKED_IMPORT_NAMES


def _is_checkable_getattr(call: ast.Call) -> bool:
    """Whether a getattr() call names its attribute with a string literal.

    Only then can the name be held to the same rule as `obj.name`.
    """
    return (
        len(call.args) >= 2
        and isinstance(call.args[1], ast.Constant)
        and isinstance(call.args[1].value, str)
    )


_V2_ALGO_ARGS = ("self", "ctx")

_CLASS_STR_ATTR_VALIDATORS = {
    "name": validate_display_name,
    "avatar": validate_avatar,
}


def _find_class_node(tree: ast.Module, stem: str) -> ast.ClassDef | None:
    """The top-level class whose name matches the filename stem (case-insensitive)."""
    return next(
        (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name.lower() == stem.lower()),
        None,
    )


def _class_str_attrs(class_node: ast.ClassDef) -> Iterator[tuple[str, ast.expr]]:
    """Yield (attribute, value node) for each class-level name/avatar assignment, in order."""
    for node in class_node.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in _CLASS_STR_ATTR_VALIDATORS:
                yield target.id, node.value


@dataclass(frozen=True)
class PlayerMetadata:
    class_name: str  # exact case, as written in the file
    name: str  # display name; the class name if the class sets none
    avatar: str | None


def read_player_metadata(source: str | bytes, stem: str) -> PlayerMetadata | None:
    """Read a player's class name, display name and avatar without running the file.

    For callers that hold credentials (the registration and sync scripts), which
    must never import a contributor's file. Returns None if no class matches
    `stem`. Raises SyntaxError if the source does not parse, and ValueError if
    `name` or `avatar` is not a plain string literal, which Phase 1 refuses too.
    The values are not checked against validate_display_name/validate_avatar.

    Pass the file's bytes rather than its text, so that an encoding declaration
    is honoured as Python itself would.
    """
    class_node = _find_class_node(ast.parse(source), stem)
    if class_node is None:
        return None
    attrs: dict[str, str] = {}
    for attr_name, value_node in _class_str_attrs(class_node):
        if not (isinstance(value_node, ast.Constant) and isinstance(value_node.value, str)):
            raise ValueError(_not_a_literal(attr_name))
        attrs[attr_name] = value_node.value  # a later assignment wins, as at runtime
    return PlayerMetadata(
        class_name=class_node.name,
        name=attrs.get("name", class_node.name),
        avatar=attrs.get("avatar"),
    )


def _not_a_literal(attr_name: str) -> str:
    return f"Class '{attr_name}' attribute must be a plain string literal"


def _check_str_literal(attr_name: str, value_node: ast.expr, errors: list[str]) -> None:
    """Validate a class-level attribute's AST value is a string literal passing its rule."""
    validator = _CLASS_STR_ATTR_VALIDATORS[attr_name]
    if isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
        err = validator(value_node.value)
        if err:
            errors.append(err)
    else:
        errors.append(_not_a_literal(attr_name))


def _check_algo_signature(node: ast.FunctionDef, errors: list[str]) -> None:
    args = [a.arg for a in node.args.args]
    if args != list(_V2_ALGO_ARGS):
        errors.append(f"algo() must be defined as algo(self, ctx) — got algo({', '.join(args)})")
    if node.args.kwonlyargs:
        errors.append("algo() must not declare keyword-only arguments")


def _ast_errors(source: str | bytes, stem: str) -> list[str]:
    errors: list[str] = []

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"Syntax error at line {exc.lineno}: {exc.msg}"]

    # Only imports, class/function definitions, and a module docstring are
    # permitted at the top level. Bare statements (calls, assignments, raises,
    # etc.) can execute arbitrary code at import time.
    for node in tree.body:
        if isinstance(node, _SAFE_TOPLEVEL):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue  # module-level docstring
        errors.append(f"Line {node.lineno}: executable statement at module level is not allowed")

    # Import whitelist and blocked names — both checked everywhere in the file
    # so a bot cannot smuggle violations inside a method body.
    # ast.walk is breadth-first, so a parent can approve a Name before it is visited.
    approved_names: set[ast.Name] = set()
    logging_names = {
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "logging"
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _import_allowed(alias.name):
                    errors.append(f"Line {node.lineno}: import '{alias.name}' is not allowed")
                elif alias.name in _ALLOWED_GAME_MODULES:
                    # `import game.x.y` binds the whole `game` package, and with
                    # it every engine module already loaded in the process.
                    errors.append(
                        f"Line {node.lineno}: import '{alias.name}' is not allowed"
                        f" — use 'from {alias.name} import ...'"
                    )
                elif alias.name == "logging" and node not in tree.body:
                    # In a class body it would become an attribute of the class,
                    # which the rule on using the module could not follow.
                    errors.append(
                        f"Line {node.lineno}: import 'logging' is not allowed here"
                        " — import it at the top of the file"
                    )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if not _import_allowed(module):
                errors.append(f"Line {node.lineno}: import from '{module}' is not allowed")
                continue
            for alias in node.names:
                if not _imported_name_allowed(module, alias.name):
                    errors.append(
                        f"Line {node.lineno}: import of '{alias.name}' from '{module}'"
                        " is not allowed"
                    )
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in _BLOCKED_BUILTINS:
                errors.append(f"Line {node.lineno}: call to '{func.attr}' is not allowed")
            elif (
                isinstance(func, ast.Name) and func.id == "getattr" and _is_checkable_getattr(node)
            ):
                approved_names.add(func)
                attr = node.args[1].value
                if attr in _BLOCKED_NAMES:
                    errors.append(f"Line {node.lineno}: access to '{attr}' is not allowed")
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in _BLOCKED_BUILTINS:
                errors.append(f"Line {node.lineno}: use of '{node.id}' is not allowed")
            elif node.id in logging_names and node not in approved_names:
                errors.append(
                    f"Line {node.lineno}: use of the 'logging' module is not allowed"
                    f" except as '{node.id}.<name>'"
                )
            elif node.id == "getattr" and node not in approved_names:
                errors.append(
                    f"Line {node.lineno}: use of 'getattr' is not allowed unless called"
                    " directly with a string literal as the attribute name"
                )
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in logging_names:
                approved_names.add(node.value)
                if node.attr not in _ALLOWED_LOGGING_NAMES:
                    errors.append(
                        f"Line {node.lineno}: access to 'logging.{node.attr}' is not allowed"
                        f" — only {', '.join(sorted(_ALLOWED_LOGGING_NAMES))}"
                    )
            elif node.attr in _BLOCKED_ATTRS:
                errors.append(f"Line {node.lineno}: access to '{node.attr}' is not allowed")
        elif isinstance(node, ast.MatchClass):
            # `case C(attr=x)` reads `.attr` without an ast.Attribute node.
            for attr in node.kwd_attrs:
                if attr in _BLOCKED_ATTRS:
                    errors.append(f"Line {node.lineno}: access to '{attr}' is not allowed")

    class_node = _find_class_node(tree, stem)
    if class_node is None:
        errors.append(f"No class named '{stem}' (case-insensitive) found")
        return errors

    # Check algo method.
    algo_node = next(
        (n for n in class_node.body if isinstance(n, ast.FunctionDef) and n.name == "algo"),
        None,
    )
    if algo_node is None:
        errors.append("Player class does not define an 'algo' method")
    else:
        _check_algo_signature(algo_node, errors)

    # Check name/avatar if present as class-level attributes. Must be plain
    # string literals — dynamic values cannot be validated without execution.
    for attr_name, value_node in _class_str_attrs(class_node):
        _check_str_literal(attr_name, value_node, errors)

    return errors


# --- runtime phase (only reached after AST phase passes) ---


def _find_class_name(source: str | bytes, stem: str) -> str | None:
    """Re-parse (pure syntax, no execution) to recover the exact-case class name.

    Phase 1 (_ast_errors) already confirmed a matching class with an algo
    method exists before Phase 2 ever runs; this is a second, independent,
    cheap parse rather than threading extra return state through
    _ast_errors -- simpler to keep the two phases decoupled.
    """
    class_node = _find_class_node(ast.parse(source), stem)
    if class_node is None:
        return None
    algo_node = next(
        (n for n in class_node.body if isinstance(n, ast.FunctionDef) and n.name == "algo"),
        None,
    )
    if algo_node is None:
        return None
    return class_node.name


def _runtime_errors(
    player_file: str, class_name: str, timeout_s: float = _PROBE_TIMEOUT_S
) -> list[str]:
    """Instantiate the candidate and run one probe algo() turn inside an
    isolated worker process (WorkerPool/worker_main -- already scrubs env,
    chdirs to an ephemeral dir, and applies enforce() before import).

    This replaces the old in-process importlib.exec_module + player_class()
    + SIGALRM-guarded instantiation: that ran untrusted __init__ code (and,
    for tier-declaring bots, algo()) directly in the validator's own process,
    the exact "unguarded __init__ window" this branch closes everywhere else.

    A worker that crashes or hangs during import/instantiation/the probe call
    dies before it can report back a structured reason -- the parent only
    observes WORKER_ERROR (never-ready bootstrap, or a per-turn crash/
    timeout), so the rejection message here is deliberately less specific
    than the old differentiated messages ("crashed on import" vs "crashed
    during instantiation" vs "timed out"). The real traceback still reaches
    the CI log via the worker process's own inherited stderr.
    """
    cfg = WorkerConfig(
        player_file=str(Path(player_file).resolve()),
        player_class=class_name,
        name=class_name,
        global_random_seed=_PROBE_SEED,
    )
    with WorkerPool([cfg], timeout_s=timeout_s) as pool:
        result = pool.call(0, _PROBE_TURN)
        ready_info = pool.workers[0].ready_info

    if result is protocol.WORKER_ERROR:
        return [
            "Player crashed or timed out during isolated instantiation or probe call"
            " — see traceback above"
        ]

    # Display name/avatar validated via AST for the common literal case;
    # this runtime check is the fallback for dynamically-computed values
    # (e.g. set inside __init__). ready_info is ("ready", name, avatar) as
    # reported by the worker before its bootstrap overwrites .name with the
    # placeholder passed in via WorkerConfig.name above.
    _, live_name, live_avatar = ready_info
    if live_name is None:
        live_name = class_name  # mirrors the old getattr(..., player_class.__name__) fallback
    name_error = validate_display_name(live_name)
    if name_error:
        return [name_error]

    if live_avatar is not None:
        avatar_error = validate_avatar(live_avatar)
        if avatar_error:
            return [avatar_error]

    return []


# --- entry point ---


def validate(player_file: str) -> None:
    path = Path(player_file)
    if not path.exists():
        print(f"ERROR: File not found: {player_file}")
        sys.exit(1)

    stem = path.stem
    # Bytes, not text: ast.parse then honours a declared encoding, so the checks
    # see the same source Python will run.
    source = path.read_bytes()

    ast_errs = _ast_errors(source, stem)
    if ast_errs:
        for err in ast_errs:
            print(f"ERROR: {err}")
        sys.exit(1)

    class_name = _find_class_name(source, stem)
    if class_name is None:
        # Unreachable in practice: Phase 1 already required a matching class
        # with an algo method. Defensive only.
        print(f"ERROR: No class named '{stem}' (case-insensitive) with an 'algo' method found")
        sys.exit(1)

    runtime_errs = _runtime_errors(str(path), class_name)
    if runtime_errs:
        for err in runtime_errs:
            print(f"ERROR: {err}")
        sys.exit(1)

    print(f"OK: {stem} imported and instantiated successfully")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python -m game.validate <player_file>")
        sys.exit(1)
    validate(sys.argv[1])
