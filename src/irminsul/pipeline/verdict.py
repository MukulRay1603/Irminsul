"""How did the daily check end, and does anyone need to know?

A check that can't finish (a source is down, a gate held the build) is not an emergency: the
site keeps serving its last good data and the next check tries again. So one bad run doesn't
fail the workflow or open an issue. This does, once:
- no check has finished for STUCK_AFTER: open one issue naming the steps that failed,
- no check has even started for SILENT_AFTER: the same issue. GitHub can run schedules hours
  late or drop them, and a check that never starts can't report itself, so the uptime check
  asks (`--watch`),
- a check finishes again: close that issue.

"Finished" means the job reached its last step, FINISHED: it published, found nothing new, or
opened a review PR. Runs from before that step existed count by their own result.

Needs only the standard library and the `gh` command line, so it still works when installing
the project is what broke.

Usage (GitHub Actions):
    python src/irminsul/pipeline/verdict.py --repo owner/name --run-id 123 [--dry-run]
    python src/irminsul/pipeline/verdict.py --repo owner/name --watch [--dry-run]
"""

import argparse
import json
import os
import subprocess
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta

WORKFLOW = "corpus-update.yml"
JOB = "update"
FINISHED = "Check finished"
STUCK_AFTER = timedelta(days=3)
SILENT_AFTER = timedelta(days=2)  # checks are due twice a day
TITLE = "Daily corpus check is stuck"


def finished(run: dict, jobs: Callable[[int], list[dict]]) -> bool:
    """Did this run's check get to the end?"""
    if run.get("conclusion") == "failure":
        return False
    steps = [s for j in jobs(run["id"]) if j["name"] == JOB for s in j.get("steps") or []]
    last = [s for s in steps if s["name"] == FINISHED]
    if last:
        return last[0]["conclusion"] == "success"
    # No such step: a run from before it existed (green meant finished), or a job that
    # stopped before its steps were listed
    return bool(steps) and all(s["conclusion"] in ("success", "skipped") for s in steps)


def failed_steps(jobs: list[dict]) -> list[str]:
    steps = [s for j in jobs if j["name"] == JOB for s in j.get("steps") or []]
    return [s["name"] for s in steps if s["conclusion"] in ("failure", "cancelled")]


def stuck_since(
    current: dict, earlier: Iterable[dict], jobs: Callable[[int], list[dict]]
) -> tuple[datetime, int]:
    """(start of the first check in the current run of unfinished ones, how many there are).
    `earlier` is newest first."""
    since, count = _when(current), 1
    for run in earlier:
        if run.get("status") != "completed" or _when(run) >= _when(current):
            continue  # this run itself, or a later one when an old run is repeated
        if run.get("conclusion") == "cancelled":  # stopped by hand: says nothing
            continue
        if finished(run, jobs):
            break
        since, count = _when(run), count + 1
    return since, count


def _when(run: dict) -> datetime:
    return datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))


def _gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        raise RuntimeError(f"gh {args[0]} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def _summary(text: str) -> None:
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--run-id", type=int, help="the check that just ended")
    what.add_argument("--watch", action="store_true", help="are checks still starting?")
    parser.add_argument("--dry-run", action="store_true", help="say what it would do")
    args = parser.parse_args()
    api = f"repos/{args.repo}/actions"

    def jobs(run_id: int) -> list[dict]:
        return json.loads(_gh("api", f"{api}/runs/{run_id}/jobs?per_page=100"))["jobs"]

    def history() -> Iterator[dict]:
        for page in (1, 2):
            path = f"{api}/workflows/{WORKFLOW}/runs?branch=main&per_page=100&page={page}"
            yield from json.loads(_gh("api", path))["workflow_runs"]

    issues = json.loads(_gh("api", f"repos/{args.repo}/issues?state=open&per_page=100"))
    is_open = [str(i["number"]) for i in issues if i["title"].startswith(TITLE)]

    def act(*command: str) -> None:
        if args.dry_run:
            print("would run: gh", *command[:3])
        else:
            _gh(*command, "-R", args.repo)

    if args.watch:
        last = next(history(), None)
        if last is None or datetime.now(UTC) - _when(last) < SILENT_AFTER:
            print("Checks are starting on schedule.")
        elif not is_open:
            body = (
                f"No daily check has started since {_when(last):%Y-%m-%d %H:%M} UTC, though two "
                "a day are due. GitHub may have dropped or switched off the schedule. Starting "
                "one by hand (Actions, Daily corpus check, Run workflow) also shows whether it "
                "works. This issue closes by itself when a check finishes."
            )
            act("issue", "create", "--title", TITLE, "--body", body)
        return

    current = json.loads(_gh("api", f"{api}/runs/{args.run_id}"))
    mine = jobs(args.run_id)
    done = finished(current, lambda _: mine)
    if done:
        _summary("**Check finished.**")
        for number in is_open:
            note = f"A check finished again: {current['html_url']}"
            act("issue", "close", number, "--comment", note)
        return

    since, count = stuck_since(current, history(), jobs)
    steps = ", ".join(failed_steps(mine)) or "the job stopped early"
    _summary(
        f"**This check didn't finish** (stopped at: {steps}). The site keeps serving its last "
        f"good data and the next check tries again. Unfinished in a row: {count}, since "
        f"{since:%Y-%m-%d %H:%M} UTC."
    )
    if datetime.now(UTC) - since < STUCK_AFTER or is_open:
        return
    body = (
        f"No daily check has finished since {since:%Y-%m-%d %H:%M} UTC ({count} in a row).\n\n"
        f"The latest stopped at: {steps}\nRun: {current['html_url']}\n\n"
        "The site keeps serving its last good data. This is a code or platform problem to fix, "
        "and this issue closes by itself when a check finishes."
    )
    act("issue", "create", "--title", TITLE, "--body", body)


if __name__ == "__main__":
    main()
