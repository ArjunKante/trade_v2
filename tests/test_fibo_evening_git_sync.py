import json

import pytest

from fibo_live import git_sync
from test_git_sync_pull import _git, _init_repo_with_commit


EVENTS = "data/fibo_live/v1/events.jsonl"


def append(repo, event_id, timestamp="2026-12-08T20:00:00+05:30"):
    with (repo / EVENTS).open("a", encoding="utf-8") as file:
        file.write(json.dumps({
            "event_id": event_id, "ts": timestamp,
            "kind": "notification", "notif_type": "watchlist_digest",
            "trade_date": "2026-12-09",
        }) + "\n")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    remote, laptop, runner = (tmp_path / name for name in ("remote.git", "laptop", "runner"))
    _git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    _init_repo_with_commit(laptop)
    _git(laptop, "branch", "-M", "main")
    (laptop / EVENTS).parent.mkdir(parents=True)
    (laptop / ".gitattributes").write_text(f"{EVENTS} merge=union\n", encoding="utf-8")
    append(laptop, "base", timestamp="2026-12-07T20:00:00")
    _git(laptop, "add", ".")
    _git(laptop, "commit", "-m", "seed")
    _git(laptop, "remote", "add", "origin", str(remote))
    _git(laptop, "push", "-u", "origin", "main")
    _git(tmp_path, "clone", str(remote), str(runner))
    _git(runner, "config", "user.name", "Fibo Test")
    _git(runner, "config", "user.email", "fibo@example.invalid")
    monkeypatch.setattr(git_sync, "ROOT", laptop)
    monkeypatch.setattr(git_sync.time, "sleep", lambda _: None)
    return remote, laptop, runner


def publish(runner, event_id):
    append(runner, event_id)
    _git(runner, "commit", "-am", event_id)
    _git(runner, "push")


@pytest.mark.parametrize("state", ["clean", "remote", "local", "diverged", "pending"])
def test_reconciles_valid_histories(repos, state):
    remote, laptop, runner = repos
    expected = {"base"}
    if state in {"remote", "diverged", "pending"}:
        publish(runner, "morning")
        expected.add("morning")
    if state in {"local", "diverged", "pending"}:
        append(laptop, "evening")
        expected.add("evening")
        if state != "pending":
            _git(laptop, "commit", "-am", "evening")
    git_sync.sync_evening_events(print)
    assert _git(laptop, "rev-parse", "HEAD").stdout == _git(remote, "rev-parse", "main").stdout
    assert not _git(laptop, "status", "--porcelain").stdout
    assert set(git_sync._event_records(_git(laptop, "show", f"HEAD:{EVENTS}").stdout)) == expected


@pytest.mark.parametrize(
    "problem", ["duplicate", "malformed", "modified", "unrelated", "network", "staged", "naive"],
)
def test_rejects_unsafe_state(repos, problem):
    remote, laptop, _ = repos
    head = _git(laptop, "rev-parse", "HEAD").stdout
    if problem == "duplicate":
        append(laptop, "base")
    elif problem == "unrelated":
        (laptop / "unrelated.txt").touch()
    elif problem == "network":
        _git(laptop, "remote", "set-url", "origin", str(remote / "missing"))
        append(laptop, "pending")
    elif problem == "staged":
        append(laptop, "pending")
        _git(laptop, "add", EVENTS)
    elif problem == "naive":
        append(laptop, "pending", timestamp="2026-12-08T20:00:00")
    elif problem == "modified":
        (laptop / EVENTS).write_text("", encoding="utf-8")
    else:
        with (laptop / EVENTS).open("a", encoding="utf-8") as file:
            file.write("{\n")
    with pytest.raises(git_sync.GitPullError):
        git_sync.sync_evening_events(print)
    assert _git(laptop, "rev-parse", "HEAD").stdout == head == _git(remote, "rev-parse", "main").stdout


def test_retries_concurrent_publication(repos, monkeypatch):
    remote, laptop, runner = repos
    append(laptop, "evening")
    checked_git = git_sync._checked_git
    published = False

    def concurrent_git(*args):
        nonlocal published
        if args[0] == "push" and not published:
            published = True
            publish(runner, "concurrent")
        return checked_git(*args)

    monkeypatch.setattr(git_sync, "_checked_git", concurrent_git)
    git_sync.sync_evening_events(print)
    assert published
    assert _git(laptop, "rev-parse", "HEAD").stdout == _git(remote, "rev-parse", "main").stdout
    assert set(git_sync._event_records(_git(laptop, "show", f"HEAD:{EVENTS}").stdout)) == {
        "base", "evening", "concurrent",
    }
