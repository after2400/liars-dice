#!/usr/bin/env python3
"""Validate a modified player file and sync display_name/avatar in leaderboard.yaml.

The player file is only parsed, never imported: this runs in a job that holds
GitHub credentials, so contributor code must not execute here.

Usage: lb_update_player.py <player_file>
Exits 0 on success (prints updated line or no-change line).
Exits 1 on validation failure (prints ERROR line).
"""

import sys
from pathlib import Path

import yaml

# Ensure the repo root is importable so 'game' resolves.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from game.validate import (  # noqa: E402
    read_player_metadata,
    validate_avatar,
    validate_display_name,
)

player_file = sys.argv[1]
p = Path(player_file)

if p.suffix != ".py":
    print(f"ERROR: Cannot load {player_file}")
    sys.exit(1)
try:
    metadata = read_player_metadata(p.read_bytes(), p.stem)
except (OSError, SyntaxError, ValueError) as e:
    print(f"ERROR: Failed to import {player_file}: {e}")
    sys.exit(1)

if metadata is None:
    print(f"ERROR: No class matching {p.stem} found")
    sys.exit(1)

class_name = metadata.class_name
display_name = metadata.name

name_error = validate_display_name(display_name)
if name_error:
    print(f"ERROR: {name_error}")
    sys.exit(1)

avatar = metadata.avatar
if avatar is not None:
    avatar_error = validate_avatar(avatar)
    if avatar_error:
        print(f"ERROR: {avatar_error}")
        sys.exit(1)

with open("leaderboard.yaml") as f:
    data = yaml.safe_load(f) or {}

if class_name in data.get("players", {}):
    data["players"][class_name]["display_name"] = display_name
    if avatar is not None:
        data["players"][class_name]["avatar"] = avatar
    else:
        data["players"][class_name].pop("avatar", None)
    with open("leaderboard.yaml", "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)
    print(f"Updated {class_name}: display_name='{display_name}', avatar={avatar!r}")
else:
    print(f"WARNING: {class_name} not found in leaderboard; no update made")
