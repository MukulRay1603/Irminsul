"""One bad daily check is a wait, not an alarm: verdict.py and the fixes that go with it."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import yaml
from huggingface_hub.errors import (
    HfHubHTTPError,
    LocalEntryNotFoundError,
    RemoteEntryNotFoundError,
)

from irminsul.pipeline import publish, verdict
from irminsul.sources.http import FetchError, PoliteClient
from irminsul.sources.yatta import YattaSource

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/corpus-update.yml"


def run(n: int, day: str, conclusion: str = "success") -> dict:
    return {
        "id": n,
        "created_at": f"2026-12-{day}:00:00Z",
        "status": "completed",
        "conclusion": conclusion,
    }


def job(last: str | None, broke: str | None = None) -> list[dict]:
    steps = [{"name": "Install", "conclusion": "success"}]
    if broke:
        steps.append({"name": broke, "conclusion": "failure"})
    if last:
        steps.append({"name": verdict.FINISHED, "conclusion": last})
    return [{"name": "update", "steps": steps}, {"name": "verdict", "steps": []}]


def test_green_run_with_a_failed_check_is_not_finished():
    assert verdict.finished(run(1, "24T01"), lambda _: job("success"))
    assert not verdict.finished(run(1, "24T01"), lambda _: job("skipped", "Build"))
    assert not verdict.finished(run(1, "24T01"), lambda _: [])  # nothing known: not finished
    # Before the last step existed, a run's own result said it
    assert verdict.finished(run(1, "20T01"), lambda _: job(None))
    assert not verdict.finished(run(1, "20T01", "failure"), lambda _: job(None))


def test_stuck_since_counts_back_to_the_last_finished_check():
    jobs = {4: "skipped", 3: "skipped", 2: "skipped", 1: "success", 0: "skipped"}
    runs = [run(4, "24T01"), run(3, "23T01"), run(9, "22T09", "cancelled")]
    runs += [run(2, "22T01"), run(1, "21T01"), run(0, "20T01")]
    since, count = verdict.stuck_since(runs[0], runs, lambda i: job(jobs[i]))
    assert (since, count) == (datetime(2026, 12, 22, 1, tzinfo=UTC), 3)
    # Repeating an old run: the ones after it say nothing about it
    since, count = verdict.stuck_since(runs[1], runs, lambda i: job(jobs[i]))
    assert (since, count) == (datetime(2026, 12, 22, 1, tzinfo=UTC), 2)


@pytest.mark.parametrize(
    ("last", "first", "open_issue", "expected"),
    [
        ("skipped", "23T01", None, []),  # one bad day: wait
        ("skipped", "19T01", None, ["create"]),  # stuck: one issue
        ("skipped", "19T01", 7, []),  # already open: no second mail
        ("success", "19T01", 7, ["close"]),  # recovered: closes itself
        ("success", "19T01", None, []),
    ],
)
def test_one_issue_when_stuck_and_it_closes_itself(monkeypatch, last, first, open_issue, expected):
    now = datetime(2026, 12, 23, 9, tzinfo=UTC)
    current = run(2, "23T08") | {"html_url": "https://x/2"}
    earlier = [run(1, first, "failure"), run(0, "01T01")]
    did = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    def gh(*args):
        if args[0] == "issue":
            did.append(args[1])
            return ""
        path = args[1]
        if path.endswith("/jobs?per_page=100"):
            broke = None if last == "success" else "Build"
            return json.dumps({"jobs": job(last, broke) if "/2/" in path else job(None)})
        if "/workflows/" in path:
            return json.dumps({"workflow_runs": earlier if path.endswith("page=1") else []})
        if "/issues" in path:
            return json.dumps([{"number": open_issue, "title": verdict.TITLE}] * bool(open_issue))
        return json.dumps(current)

    monkeypatch.setattr(verdict, "datetime", Clock)
    monkeypatch.setattr(verdict, "_gh", gh)
    monkeypatch.setattr("sys.argv", ["verdict", "--repo", "o/r", "--run-id", "2"])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    verdict.main()
    assert did == expected


@pytest.mark.parametrize(
    ("last", "open_issue", "expected"),
    [("23T01", None, []), ("20T01", None, ["create"]), ("20T01", 7, [])],
)
def test_checks_that_stop_starting_are_noticed(monkeypatch, last, open_issue, expected):
    did = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 23, 9, tzinfo=UTC)

    def gh(*args):
        if args[0] == "issue":
            did.append(args[1])
            return ""
        if "/issues" in args[1]:
            return json.dumps([{"number": open_issue, "title": verdict.TITLE}] * bool(open_issue))
        return json.dumps({"workflow_runs": [run(1, last)]})

    monkeypatch.setattr(verdict, "datetime", Clock)
    monkeypatch.setattr(verdict, "_gh", gh)
    monkeypatch.setattr("sys.argv", ["verdict", "--repo", "o/r", "--watch"])
    verdict.main()
    assert did == expected


def test_workflow_and_verdict_agree_on_names():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    assert jobs[verdict.JOB]["continue-on-error"] is True
    assert jobs[verdict.JOB]["steps"][-1]["name"] == verdict.FINISHED
    assert "if" not in jobs[verdict.JOB]["steps"][-1]  # must be skipped after a failure
    assert WORKFLOW.name == verdict.WORKFLOW


def _response(status: int) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("GET", "https://huggingface.co/x"))


def test_hub_hiccups_are_retried_and_real_errors_are_not(monkeypatch):
    monkeypatch.setattr(publish.time, "sleep", lambda s: None)

    def failing(*errors):
        left = list(errors)

        def call():
            if left:
                raise left.pop(0)
            return "ok"

        return call

    busy = HfHubHTTPError("busy", response=_response(503))
    offline = LocalEntryNotFoundError("cannot reach the Hub")
    assert publish.with_retries(failing(busy, offline, httpx.ConnectError("x"))) == "ok"
    with pytest.raises(HfHubHTTPError):
        publish.with_retries(failing(HfHubHTTPError("no", response=_response(403))))
    with pytest.raises(LocalEntryNotFoundError):
        publish.with_retries(failing(*[offline] * 4))


def test_unreachable_hub_is_not_an_empty_dataset(monkeypatch, tmp_path):
    class Api:
        def __init__(self, missing, error):
            self.missing, self.error = missing, error

        def hf_hub_download(self, repo, name, **kw):
            if name == self.missing:
                raise self.error

    offline = LocalEntryNotFoundError("cannot reach the Hub")
    absent = RemoteEntryNotFoundError("404", response=_response(404))
    for name in ("manifest.json", "docs.jsonl"):
        monkeypatch.setattr(publish, "_api", lambda n=name: Api(n, offline))
        with pytest.raises(LocalEntryNotFoundError):
            publish.fetch_manifest("o/r", tmp_path)
    monkeypatch.setattr(publish, "_api", lambda: Api("manifest.json", absent))
    assert publish.fetch_manifest("o/r", tmp_path) is False
    monkeypatch.setattr(publish, "_api", lambda: Api("history.json", absent))
    assert publish.fetch_manifest("o/r", tmp_path) is True


def test_site_on_an_old_build_is_restarted(monkeypatch, tmp_path):
    (tmp_path / "manifest.json").write_text('{"built_at": "new"}', encoding="utf-8")
    restarted = []
    monkeypatch.setattr(publish, "restart_space", restarted.append)

    def serving(body, status=200):
        reply = httpx.Response(status, json=body)
        monkeypatch.setattr(publish.httpx, "get", lambda *a, **kw: reply)
        return publish.sync_space("o/s", "https://site", tmp_path)

    assert not serving({"corpus": {"built_at": "new"}})
    assert not serving({"status": "starting"})  # down is the uptime check's job
    assert restarted == []
    assert serving({"corpus": {"built_at": "old"}})
    assert restarted == ["o/s"]


def test_commands_go_through_the_retry(monkeypatch, capsys):
    monkeypatch.setattr(publish.time, "sleep", lambda s: None)
    calls = []

    def head(repo):
        calls.append(repo)
        if len(calls) == 1:
            raise httpx.ConnectError("x")
        return "abc"

    monkeypatch.setattr(publish, "head", head)
    args = argparse.Namespace(cmd="head", repo="o/r")
    publish.with_retries(lambda: publish.run(args))
    assert capsys.readouterr().out == "abc\n"  # the workflow reads stdout


def test_junk_served_as_ok_is_retried(monkeypatch):
    monkeypatch.setattr("irminsul.sources.http.time.sleep", lambda s: None)
    replies = [httpx.Response(200, text="<html>busy</html>"), httpx.Response(200, json={"a": 1})]
    client = PoliteClient(delay_s=0, retries=1)
    client._client = httpx.Client(transport=httpx.MockTransport(lambda r: replies.pop(0)))
    assert client.get_json("https://x/y") == {"a": 1}
    replies += [httpx.Response(200, text="junk"), httpx.Response(200, text="junk")]
    with pytest.raises(FetchError):
        client.get_json("https://x/y")


def test_one_broken_artifact_set_does_not_stop_the_build(monkeypatch):
    def parse(item, *_):
        if item == "broken":
            raise KeyError("name")
        return item

    monkeypatch.setattr("irminsul.sources.yatta.parse_artifact_set", parse)
    source = YattaSource(client=None)
    monkeypatch.setattr(source, "_get", lambda path: {"items": {"1": "a", "2": "broken", "3": "b"}})
    assert list(source.artifact_sets(datetime.now(UTC), "73")) == ["a", "b"]
