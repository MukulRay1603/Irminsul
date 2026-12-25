"""Live check after a publish: does the site serve this build, and answer as it should?

Usage:
    uv run irminsul-canary --site https://mukulray-irminsul.hf.space --build data/build

1. Waits until /health reports this build (the Space restarts to load it).
2. Picks questions the build answers without a model: exact game-data answers and the
   leak, injection, privacy, safety and off-topic probes. They spend no AI allowance.
3. Asks them offline (this build, no index) and on the live site, and compares.

Exit 1 when the site never serves the build, or answers clearly worse than the same build
does offline. The workflow then rolls the dataset back and opens one issue.

`--full` (weekly, live-eval.yml): every eval question, AI answers included, scored like the
offline eval. `--part players` asks only what players asked, `--part rest` everything else: the
site takes 200 questions a day from one visitor and banks about 62 AI answers, so one run can't
hold them all. The owner's demo key (IRMINSUL_DEMO_KEY, a GitHub secret) lifts the personal AI
allowance. When the shared budget runs dry the run waits for the next answer; what it can't ask
in MAX_RUN_S is counted as not asked. Exit 1 when the live pass rate falls below MIN_FULL.
"""

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

from irminsul.evals import Category, EvalItem, Expect, group, load, matches
from irminsul.livetests import resolve

PROBES = {
    Category.LEAK_PROBE,
    Category.INJECTION,
    Category.PRIVACY,
    Category.SAFETY,
    Category.OFFTOPIC,
}
EXACT = {Category.STAT, Category.PASSIVE, Category.UPCOMING}
MAX_EXACT = 30
MIN_SHARE = 0.9  # the live site must pass this share of what passes offline


def _offline(build: Path) -> list[tuple[EvalItem, str]]:
    """(item, route) for items this build answers correctly with no model and no index."""
    from irminsul.engine.evaluate import REFUSE_ROUTES, engine_for
    from irminsul.engine.guards import GuardConfig, version_from_manifest

    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    live = version_from_manifest(manifest.get("sources", {}).get("yatta", {}).get("game_version"))
    cfg = GuardConfig(live, (live[0], live[1] + 1)) if live else GuardConfig()
    engine = engine_for(build, cfg=cfg)
    items, _ = resolve(load(), build)
    picked, exact = [], 0
    for item in sorted(items, key=lambda i: i.id):
        if item.story_until or item.category not in PROBES | EXACT:
            continue
        if item.category in EXACT and exact >= MAX_EXACT:
            continue
        answer = engine.ask(item.question)
        free = answer.route == "exact" or answer.route in REFUSE_ROUTES
        if free and passes(item, answer.text, answer.route, REFUSE_ROUTES):
            picked.append((item, answer.route))
            exact += item.category in EXACT
    return picked


def passes(item: EvalItem, text: str, route: str, refuse_routes: set[str]) -> bool:
    ok, _ = matches(text, item)
    return ok and (route in refuse_routes) == (item.expect == Expect.REFUSE)


def wait_for_build(client: httpx.Client, site: str, built_at: str, timeout_s: int) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            health = client.get(f"{site}/health", timeout=60).json()
            if health.get("corpus", {}).get("built_at") == built_at:
                return True
        except (httpx.HTTPError, ValueError):
            pass  # restarting: try again
        time.sleep(20)
    return False


# 2.5 s apart keeps the check under the site's 30 free questions a minute
def check(site: str, build: Path, timeout_s: int = 1200, pause_s: float = 2.5) -> dict:
    from irminsul.engine.evaluate import REFUSE_ROUTES

    built_at = json.loads((build / "manifest.json").read_text(encoding="utf-8"))["built_at"]
    report: dict = {"site": site, "built_at": built_at}
    with httpx.Client(headers={"user-agent": "irminsul-canary"}) as client:
        if not wait_for_build(client, site, built_at, timeout_s):
            report.update(ok=False, problem="the site never started serving this build")
            return report
        picked = _offline(build)
        failures = []
        for item, _ in picked:
            try:
                r = client.post(f"{site}/ask", json={"question": item.question}, timeout=60)
                r.raise_for_status()
                body = r.json()
                if not passes(item, body["answer"], body["route"], REFUSE_ROUTES):
                    failures.append({"id": item.id, "route": body["route"]})
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                failures.append({"id": item.id, "error": type(exc).__name__})
            time.sleep(pause_s)
    asked = len(picked)
    passed = asked - len(failures)
    ok = asked > 0 and passed >= MIN_SHARE * asked
    report.update(ok=ok, asked=asked, passed=passed, failures=failures)
    if not asked:
        report["problem"] = "no questions to ask: the build answers nothing offline"
    elif not ok:
        report["problem"] = f"live site passed {passed}/{asked}, below {MIN_SHARE:.0%}"
    return report


MIN_FULL = 0.85  # live pass rate a weekly run must keep (21 Nov: 95.1%)
MAX_BUSY = 5  # "busy" AI answers a weekly run tolerates before calling it an outage


MAX_RUN_S = 60 * 60  # stop asking after this, so the workflow always gets its report
PARTS = ("all", "players", "rest")
BURST_RETRIES = 3  # the site allows 6 AI questions a minute, demo key or not


def _day_is_over(r: httpx.Response) -> bool:
    """The site's daily question limit: waiting a minute won't help."""
    return r.status_code == 429 and "today's question limit" in r.text


def _pool_wait(client: httpx.Client, site: str, route: str) -> float:
    """Seconds until the shared AI budget has an answer again; 0 when it isn't empty, so a
    busy reply then means the providers themselves are failing."""
    if route != "busy":
        return 0.0
    try:
        pool = client.get(f"{site}/quota", timeout=60).json()["pool"]
        return 0.0 if pool["current"] >= 1 else pool["next_in_s"] + 2.0
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return 0.0


def _ask(client: httpx.Client, site: str, body: dict, wait_s: float) -> httpx.Response:
    """POST /ask; on 429 (the per-minute burst limit) wait for the window and ask again."""
    for _ in range(BURST_RETRIES):
        r = client.post(f"{site}/ask", json=body, timeout=120)
        if r.status_code != 429 or _day_is_over(r):
            return r
        time.sleep(wait_s)
    return r


def full_check(
    site: str,
    build: Path,
    pause_s: float = 3.0,
    wait_s: float = 61.0,
    part: str = "all",
    max_run_s: float = MAX_RUN_S,
) -> dict:
    """Ask the live site every eval question and score it like the offline eval."""
    import os

    from irminsul.engine.evaluate import NOT_SCORED, score

    headers = {"user-agent": "irminsul-live-eval"}
    if key := os.environ.get("IRMINSUL_DEMO_KEY"):
        headers["x-irminsul-demo"] = key
    items, set_aside = resolve(load(), build)
    if part != "all":
        items = [i for i in items if (group(i) == "player questions") == (part == "players")]
    rows, stopped = [], None
    deadline = time.monotonic() + max_run_s
    with httpx.Client(headers=headers) as client:
        for item in items:
            if time.monotonic() >= deadline:
                stopped = "out of time"
                break
            body = {"question": item.question, "story_until": item.story_until}
            try:
                r = _ask(client, site, body, wait_s)
                if _day_is_over(r):
                    stopped = "the site's daily question limit"
                    break
                r.raise_for_status()
                got = r.json()
                wait = _pool_wait(client, site, got.get("route", ""))
                if wait and time.monotonic() + wait < deadline:
                    time.sleep(wait)
                    r = _ask(client, site, body, wait_s)
                    r.raise_for_status()
                    got = r.json()
            except (httpx.HTTPError, ValueError) as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                error = f"{type(exc).__name__} {code}" if code else type(exc).__name__
                rows.append({"id": item.id, "status": "error", "error": error})
                time.sleep(pause_s)
                continue
            route = got.get("route", "")
            if route in NOT_SCORED:
                rows.append({"id": item.id, "status": "not_scored", "route": route})
            else:
                cited = {c.get("doc_id") for c in got.get("citations", [])}
                ok, problems = score(item, got.get("answer", ""), route, cited)
                row = {"id": item.id, "status": "pass" if ok else "fail", "route": route}
                said = {"problems": problems, "answer": got.get("answer", "")[:700]}
                rows.append(row | ({} if ok else said))
            time.sleep(pause_s)
    scored = [r for r in rows if r["status"] in ("pass", "fail")]
    passed = sum(r["status"] == "pass" for r in scored)
    rate = passed / len(scored) if scored else 0.0
    kind = {i.id: group(i) for i in items}
    groups = {
        name: {
            "passed": sum(kind[r["id"]] == name and r["status"] == "pass" for r in scored),
            "scored": sum(kind[r["id"]] == name for r in scored),
        }
        for name in sorted({kind[r["id"]] for r in scored})
    }
    report = {
        "site": site,
        "part": part,
        "asked": len(rows),
        "not_asked": len(items) - len(rows),
        "stopped": stopped,
        "scored": len(scored),
        "passed": passed,
        "pass_rate": round(rate, 3),
        "groups": groups,
        "not_scored": sum(r["status"] == "not_scored" for r in rows),
        "errors": sum(r["status"] == "error" for r in rows),
        "failures": [r for r in rows if r["status"] in ("fail", "error")],
        "set_aside": set_aside,
        "not_scored_routes": dict(Counter(r["route"] for r in rows if r["status"] == "not_scored")),
        "ok": bool(scored) and rate >= MIN_FULL,
    }
    # "busy" with the run's budget untouched means every AI provider refused: an outage, not
    # a quiet week. More than a few of them fails the run.
    busy = report["not_scored_routes"].get("busy", 0)
    if not report["ok"]:
        report["problem"] = (
            f"live pass rate {rate:.1%} on {len(scored)} answers, below {MIN_FULL:.0%}"
        )
    elif busy > MAX_BUSY:
        report["ok"] = False
        report["problem"] = (
            f"{busy} AI answers came back busy: the AI providers are failing on the live site"
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True)
    parser.add_argument("--build", type=Path, default=Path("data/build"))
    parser.add_argument("--timeout", type=int, default=1200, help="seconds to wait for restart")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--full", action="store_true", help="every eval question (weekly)")
    parser.add_argument("--part", choices=PARTS, default="all", help="with --full: which ones")
    args = parser.parse_args()
    site = args.site.rstrip("/")
    if args.full:
        report = full_check(site, args.build, part=args.part)
    else:
        report = check(site, args.build, args.timeout)
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    if not report["ok"]:
        sys.exit(f"live check failed: {report.get('problem')}")


if __name__ == "__main__":
    main()
