#!/usr/bin/env python3
"""Decide what register-player.yml should do with a pull request.

Reads the PR's changes from git, as data. Nothing from the PR is checked out, imported
or run. Run it from a checkout of the base branch, with the PR's head commit fetched.

Environment variables:
  HEAD_SHA                 the PR's head commit
  PR_NUMBER                the PR's number
  AUTHOR, AUTHOR_ID        who opened the PR
  SENDER, SENDER_ID        who caused this run, e.g. by pushing to the PR
  REPO_OWNER               the repository's owner, who may change any player
  AUTO_MERGE_USERS         accounts whose PRs merge once checks pass: "name:id, name:id"
  GITHUB_OUTPUT            file to write the decision to

Decision ("key=value" lines):
  action    skip    not a player PR, nothing to do
            reject  break it off, see reason
            review  a person has to merge it
            merge   merge it once checks pass
  reason    for reject, what to tell the author
  file      the player file added or modified, empty for a deletion
  blob      that file's content ID, empty for a deletion
  subject   the squash commit's title
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import yaml

_PLAYER_PATH = re.compile(r"players/[a-z][a-z0-9_]*\.py", re.ASCII)
_REGULAR_FILE = "100644"
_NO_FILE = "000000"


@dataclass(frozen=True)
class Change:
    old_mode: str
    new_mode: str
    blob: str
    status: str
    path: str

    @property
    def stem(self) -> str:
        return PurePosixPath(self.path).stem


@dataclass(frozen=True)
class Account:
    login: str
    id: str

    def is_trusted(self, trusted: set[tuple[str, str]]) -> bool:
        return (self.login.lower(), self.id) in trusted


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str = ""
    file: str = ""
    blob: str = ""
    subject: str = ""


@dataclass(frozen=True)
class PullRequest:
    number: str
    author: Account
    sender: Account
    changes: list[Change] = field(default_factory=list)


def parse_changes(raw: str) -> list[Change]:
    """Parse `git diff --raw -z --no-abbrev --no-renames`."""
    fields = raw.split("\0")
    if fields.pop() != "" or len(fields) % 2:
        raise ValueError("unexpected output from git diff")
    changes = []
    for meta, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, _old_blob, blob, status = meta.removeprefix(":").split(" ")
        changes.append(Change(old_mode, new_mode, blob, status, path))
    return changes


def parse_trusted(value: str) -> set[tuple[str, str]]:
    """Parse AUTO_MERGE_USERS. An entry without a numeric account ID is ignored.

    Usernames can be given up and claimed by somebody else; the ID can't.
    """
    trusted = set()
    for entry in value.split(","):
        login, _, account_id = entry.strip().partition(":")
        login, account_id = login.strip().lstrip("@"), account_id.strip()
        if login and account_id.isascii() and account_id.isdigit():
            trusted.add((login.lower(), account_id))
        elif entry.strip():
            print(f"AUTO_MERGE_USERS: ignoring {entry.strip()!r}, it must be username:id")
    return trusted


def decide(
    pr: PullRequest, players: dict[str, dict], repo_owner: str, trusted: set[tuple[str, str]]
) -> Decision:
    """What to do with `pr`, given the leaderboard's players on the base branch."""
    inside = [c for c in pr.changes if c.path.startswith("players/")]
    if not inside:
        return Decision("skip")
    if len(inside) != len(pr.changes):
        return _reject("Player files and other files must be in separate PRs.")

    for change in pr.changes:
        if not _PLAYER_PATH.fullmatch(change.path):
            return _reject(
                "A player PR may only change `players/<name>.py`, with a name in lowercase"
                " letters, digits and underscores."
            )
        modes = {change.old_mode, change.new_mode} - {_NO_FILE}
        if change.status not in ("A", "M", "D") or modes != {_REGULAR_FILE}:
            return _reject("A player must be a regular, non-executable file.")

    deleted = [c for c in pr.changes if c.status == "D"]
    if len(deleted) != len(pr.changes) and len(pr.changes) != 1:
        return _reject("Each PR must add or modify exactly one player, or only delete players.")

    owners = {name.lower(): p.get("github_username") or "" for name, p in players.items()}
    first = pr.changes[0]
    if first.status == "A":
        verb = "add"
        if first.stem in owners:
            return _reject("A player with that name already exists. Please choose another name.")
    else:
        verb = "remove" if deleted else "update"
        for change in pr.changes:
            if pr.author.login.lower() == repo_owner.lower():
                break
            if owners.get(change.stem, "").lower() != pr.author.login.lower():
                return _reject(f"You can only change your own players, and `{change.stem}` isn't.")

    # Whoever pushed last counts too: the author isn't the only one who may be able to.
    sender_ok = pr.sender.is_trusted(trusted) or pr.sender.login.lower() == repo_owner.lower()
    names = ", ".join(sorted(c.stem for c in pr.changes))
    return Decision(
        action="merge" if pr.author.is_trusted(trusted) and sender_ok else "review",
        file="" if deleted else first.path,
        blob="" if deleted else first.blob,
        subject=f"player: {verb} {names} (#{pr.number})",
    )


def _reject(reason: str) -> Decision:
    return Decision("reject", reason=reason)


def main() -> None:
    env = os.environ
    raw = subprocess.run(
        ["git", "diff", "--raw", "-z", "--no-abbrev", "--no-renames", f"HEAD...{env['HEAD_SHA']}"],
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8", "backslashreplace")
    with open("leaderboard.yaml") as f:
        players = (yaml.safe_load(f) or {}).get("players") or {}

    decision = decide(
        PullRequest(
            number=str(int(env["PR_NUMBER"])),
            author=Account(env["AUTHOR"], env["AUTHOR_ID"]),
            sender=Account(env["SENDER"], env["SENDER_ID"]),
            changes=parse_changes(raw),
        ),
        players,
        env["REPO_OWNER"],
        parse_trusted(env.get("AUTO_MERGE_USERS", "")),
    )
    lines = [f"{key}={value}" for key, value in vars(decision).items()]
    print("\n".join(lines))
    with open(env["GITHUB_OUTPUT"], "a") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
