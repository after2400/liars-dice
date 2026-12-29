"""Post a season's results to its tracking issue on GitHub, once per run.

Results are posted before the leaderboard is pushed, and leaderboard.yaml only remembers
what was posted once that push has gone through. If it fails, a re-run starts from the old
file. So these functions ask GitHub what an earlier attempt already posted.
"""

import json
import os
import subprocess
import sys

# Anybody can open an issue or write a comment. Only the workflow's own ones count.
_BOT = "github-actions[bot]"

# `gh` fills in {owner} and {repo} from GH_REPO.
_REPO = "repos/{owner}/{repo}"


def find_issue(title: str) -> int | None:
    """Return the number of the open issue the workflow created as *title*, if any."""
    for issue in _list(f"{_REPO}/issues?state=open&per_page=100"):
        if issue["title"] == title:
            return issue["number"]
    return None


def post_summary(issue_number: int, summary_file: str) -> None:
    """Comment on the issue, or update the comment an earlier attempt of this run made."""
    with open(summary_file) as f:
        body = f.read()

    method, path = "POST", f"{_REPO}/issues/{issue_number}/comments"
    if run_id := os.environ.get("GITHUB_RUN_ID"):  # stays the same when a run is re-run
        marker = f"<!-- season-run: {run_id} -->"
        for comment in _list(f"{path}?per_page=100"):
            if marker in comment["body"]:
                method, path = "PATCH", f"{_REPO}/issues/comments/{comment['id']}"
        body = f"{body.rstrip()}\n\n{marker}\n"

    result = subprocess.run(
        ["gh", "api", "--method", method, path, "--input", "-"],
        input=json.dumps({"body": body}),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"[warn] could not post the summary: {result.stderr}", file=sys.stderr)


def _list(path: str) -> list[dict]:
    """Return the workflow's own issues or comments at *path*, on every page.

    Raises if GitHub can't be asked: posting anyway could post twice, and a run that stops
    here can simply be run again.
    """
    fields = "{id, number, title, body, author: .user.login}"
    result = subprocess.run(
        ["gh", "api", "--paginate", path, "--jq", f".[] | {fields}"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"could not look up what was already posted: {result.stderr}")
    items = [json.loads(line) for line in result.stdout.split("\n") if line]
    return [item for item in items if item["author"] == _BOT]
