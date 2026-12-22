import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agent_bridge import acknowledgements, cleanup, cli, core, retirement, watch


@pytest.fixture
def world(tmp_path, monkeypatch):
    jobs = tmp_path / "jobs"
    for module in (cli, core, watch):
        monkeypatch.setattr(module, "JOBS", jobs)
    monkeypatch.setattr(cli, "ARCHIVE", tmp_path / "archive.jsonl")
    monkeypatch.delenv(core.WORKER_FLAG, raising=False)
    monkeypatch.setattr(cli, "linger", lambda *args: None)
    return jobs


def job_at(jobs, name="owner/job", **fields):
    job = jobs / name
    job.mkdir(parents=True)
    core.save(job / "state.json", {"backend": "codex", "threadId": "original-thread", **fields})
    (job / "prompt.md").write_text("original brief")
    core.log(job, "message", text="original report")
    return job


def command(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["agent-bridge", *args])
    cli.main()


@pytest.fixture
def completed(world, monkeypatch):
    class Later(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.now(tz) + timedelta(days=15)

    monkeypatch.setattr(cleanup, "datetime", Later)
    monkeypatch.setattr(cleanup, "live_roots", lambda backend: set())
    job = job_at(world)
    core.log(job, "turn_completed", status="completed")
    core.log(job, "root_prompt", recorded_at=core.stamp())
    acknowledgements.acknowledge(job, (job / "live.jsonl").stat().st_size)
    return job


def test_gc_expires_stranded_peer_mail_without_rebinding_or_extra_retention(completed, monkeypatch, capsys):
    job = completed
    root = job.parent / "root.json"
    core.save(root, {"backend": "claude", "session_id": "original", "at": core.stamp()})
    original = root.read_bytes()
    sender = job_at(job.parent.parent, "owner/sender")
    core.route_to_peers(sender, "TO job: old review")
    command(monkeypatch, "gc")
    assert "would purge owner/job" in capsys.readouterr().out
    assert job.exists() and not cli.ARCHIVE.exists()
    command(monkeypatch, "gc", "--apply")
    assert not job.exists() and sender.exists() and root.read_bytes() == original
    assert retirement.archived_result(cli.ARCHIVE, "owner/job") == "original report"
    command(monkeypatch, "gc", "--apply")
    assert "0 jobs purged" in capsys.readouterr().out


@pytest.mark.parametrize("reason", [
    "fresh", "recent-sibling", "live-root", "unread", "failed", "question", "inflight", "root",
    "fresh-peer", "dirty", "symlink", "broken-log", "unconfirmed", "locked-sibling", "new-prompt",
])
def test_gc_protects_work(completed, monkeypatch, reason):
    job = completed
    fd = None
    if reason == "fresh":
        monkeypatch.setattr(cleanup, "datetime", datetime)
    elif reason == "recent-sibling":
        sibling = job_at(job.parent.parent, "owner/other")
        os.utime(sibling / "state.json", (cleanup.datetime.now(timezone.utc).timestamp(),) * 2)
    elif reason == "live-root":
        core.save(job.parent / "root.json", {"backend": "agy", "session_id": "open"})
        monkeypatch.setattr(cleanup, "live_roots", lambda backend: {backend + ":open"})
    elif reason == "unread":
        (job.parent / "ack.json").unlink()
    elif reason == "new-prompt":
        core.log(job, "prompt_accepted")
    elif reason in ("failed", "question"):
        if reason == "question":
            core.log(job, "message", text="URGENT: Need input")
        core.log(job, "turn_completed", status="failed" if reason == "failed" else "completed")
        acknowledgements.displayed(job, (job / "live.jsonl").stat().st_size)
        acknowledgements.acknowledge(job)
    elif reason == "inflight":
        core.save(job / "state.json", {**core.load_state(job), "inflight": ["001.md"]})
    elif reason in ("root", "fresh-peer", "unconfirmed"):
        path = core.make_steer(job, "[from other] help")
        if reason == "root":
            core.log(job, "root_steer", file=path.name)
        elif reason == "fresh-peer":
            os.utime(path, (cleanup.datetime.now(timezone.utc).timestamp(),) * 2)
        else:
            path.with_suffix(".queue").touch()
    elif reason == "dirty":
        wt = job / "out/wt"
        wt.mkdir(parents=True)
        (wt / ".git").write_text("gitdir: missing")
    elif reason == "symlink":
        (job / "out").symlink_to(job.parent)
    elif reason == "broken-log":
        with (job / "live.jsonl").open("a") as stream:
            stream.write("partial")
    elif reason == "locked-sibling":
        fd = core.lock_runner(job_at(job.parent.parent, "owner/other"))
    try:
        command(monkeypatch, "gc", "--apply")
        assert job.exists() and not cli.ARCHIVE.exists()
    finally:
        if fd is not None:
            os.close(fd)


def test_gc_respects_manual_dates_archive_and_worker_boundary(completed, monkeypatch):
    job = completed
    other = job_at(job.parent.parent, "owner/later")
    retirement.retire(other, cli.ARCHIVE, cli.result_text, keep_days=30)
    retirement.retire(job, cli.ARCHIVE, cli.result_text)
    with monkeypatch.context() as worker:
        worker.setenv(core.WORKER_FLAG, "1")
        with pytest.raises(SystemExit):
            command(worker, "gc", "--apply")
    archive = cli.ARCHIVE.read_bytes()
    cli.ARCHIVE.unlink()
    command(monkeypatch, "gc", "--apply")
    assert job.exists()
    cli.ARCHIVE.write_bytes(archive)
    command(monkeypatch, "gc", "--apply")
    assert not job.exists() and other.exists()


@pytest.mark.parametrize("backend,key", [
    ("codex", "threadId"), ("claude", "sessionId"),
    ("agy", "conversationId"), ("opencode", "sessionId"),
])
def test_restore_resume_preserves_native_session_and_home(world, monkeypatch, capsys, backend, key):
    job = job_at(world, backend=backend, **{key: "original-session"})
    native = job / "home/threads/original"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"native session data")
    original = core.load_state(job)
    command(monkeypatch, "retire", "owner/job", "--keep-days", "7")
    retired = core.load_state(job)
    assert (datetime.fromisoformat(retired["purgeAfter"])
            - datetime.fromisoformat(retired["retiredAt"])) == timedelta(days=7)
    assert native.read_bytes() == b"native session data"
    assert all(retired[k] == value for k, value in original.items())
    assert list(watch.job_dirs(["owner", "owner/job"])) == []
    assert cli.session_bindings()["sessions"] == []
    capsys.readouterr()
    command(monkeypatch, "peers", "owner/job")
    assert capsys.readouterr().out == ""
    command(monkeypatch, "owners")
    assert "jobs=0 running=0 unanswered_urgent=0 size=0B" in capsys.readouterr().out
    monkeypatch.setattr(watch.time, "sleep", lambda _: None)
    command(monkeypatch, "watch", "owner/job", "--until-event")
    assert "original report" not in capsys.readouterr().out
    command(monkeypatch, "result", "owner/job")
    assert "original report" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        command(monkeypatch, "resume", "owner/job")
    assert "job is retired" in capsys.readouterr().err
    command(monkeypatch, "retire", "owner/job")
    assert core.load_state(job) == retired  # idempotent: do not extend retention
    assert len(cli.ARCHIVE.read_text().splitlines()) == 1
    command(monkeypatch, "restore", "owner/job")
    assert core.load_state(job) == original
    assert list(watch.job_dirs(["owner"])) == [job]
    assert cli.session_bindings()["sessions"][0]["session_id"] == "original-session"
    calls = []

    def run(actual_job, state, path, prompt, resume=False):
        assert actual_job == job and resume and state[key] == "original-session"
        assert native.read_bytes() == b"native session data"
        calls.append(state[key])

    monkeypatch.setattr(cli.BACKENDS[backend], "run", run)
    command(monkeypatch, "resume", "owner/job")
    assert calls == ["original-session"]


def test_purge_window_and_legacy_jobs(world, monkeypatch, capsys):
    active = job_at(world, "owner/legacy")
    future = job_at(world, "owner/future")
    expired = job_at(world, "owner/expired")
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(retirement, "stamp", lambda: (now - timedelta(days=15)).isoformat())
    command(monkeypatch, "retire", "owner/expired")
    assert datetime.fromisoformat(core.load_state(expired)["purgeAfter"]) == now - timedelta(days=1)
    monkeypatch.setattr(retirement, "stamp", lambda: now.isoformat())
    command(monkeypatch, "retire", "owner/future")
    with pytest.raises(SystemExit):
        command(monkeypatch, "purge", "owner/future")
    assert "not eligible" in capsys.readouterr().err
    command(monkeypatch, "purge")
    assert active.exists() and future.exists() and not expired.exists()
    command(monkeypatch, "result", "owner/expired")
    assert "original report" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        command(monkeypatch, "restore", "owner/expired")
    assert "purged; cannot restore" in capsys.readouterr().err
    assert not expired.exists()


def test_retire_accepts_multiple_jobs_with_one_retention_policy(world, monkeypatch, capsys):
    first = job_at(world, "owner/first")
    second = job_at(world, "owner/second")

    command(monkeypatch, "retire", "owner/first", "owner/second", "--keep-days", "7")

    output = capsys.readouterr().out
    assert "retired owner/first" in output and "retired owner/second" in output
    for job in (first, second):
        state = core.load_state(job)
        assert state["retiredAt"] and state["purgeAfter"]
    assert len(cli.ARCHIVE.read_text().splitlines()) == 2


def test_retire_validates_every_job_path_before_changing_any_job(world, monkeypatch):
    first = job_at(world, "owner/first")
    with pytest.raises(SystemExit):
        command(monkeypatch, "retire", "owner/first", "not-a-job")
    assert not core.load_state(first).get("retiredAt")
    assert not cli.ARCHIVE.exists()


def test_retire_rejects_duplicate_job_paths_before_changing_them(world, monkeypatch):
    job = job_at(world)
    with pytest.raises(SystemExit):
        command(monkeypatch, "retire", "owner/job", str(job))
    assert not core.load_state(job).get("retiredAt")
    assert not cli.ARCHIVE.exists()


def test_immediate_purge_keeps_archive_and_old_archives_stay_readable(world, monkeypatch, capsys):
    job = job_at(world)
    command(monkeypatch, "retire", "owner/job", "--purge")
    assert not job.exists()
    command(monkeypatch, "result", "owner/job")
    assert "original report" in capsys.readouterr().out
    cli.ARCHIVE.write_text('{"job":"older/deleted","at":"old","final":"old report"}\n{broken\n')
    command(monkeypatch, "result", "older/deleted")
    assert "old report" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        command(monkeypatch, "restore", "older/deleted")
    assert "purged; cannot restore" in capsys.readouterr().err


@pytest.mark.parametrize("fields", [
    {"retiredAt": "bad", "purgeAfter": "2020-01-01T00:00:00+00:00"},
    {"retiredAt": "2020-01-01T00:00:00", "purgeAfter": "2020-01-02T00:00:00"},
    {"retiredAt": "2020-01-02T00:00:00+00:00", "purgeAfter": "2020-01-01T00:00:00+00:00"},
    {"retiredAt": "2020-01-01T00:00:00+00:00"},
])
def test_purge_refuses_invalid_dates(world, monkeypatch, capsys, fields):
    job = job_at(world, **fields)
    with pytest.raises(SystemExit):
        command(monkeypatch, "purge")
    assert "invalid retirement dates" in capsys.readouterr().err
    assert job.exists()


def test_purge_boundary_and_restore_after_deadline(world, monkeypatch):
    at = datetime.now(timezone.utc)
    fields = {"retiredAt": (at - timedelta(days=14)).isoformat(), "purgeAfter": at.isoformat()}
    assert not retirement.purge_due(fields, at - timedelta(microseconds=1))
    assert retirement.purge_due(fields, at)
    job = job_at(world, **fields)
    command(monkeypatch, "restore", "owner/job")
    command(monkeypatch, "purge")
    assert job.exists() and not core.load_state(job).get("retiredAt")


def test_locks_prevent_retire_restore_and_purge(world, monkeypatch):
    job = job_at(world)
    fd = core.lock_runner(job)
    try:
        for args in [("retire", "owner/job"), ("restore", "owner/job"), ("purge", "owner/job")]:
            with pytest.raises(SystemExit):
                command(monkeypatch, *args)
        assert not core.load_state(job).get("retiredAt")
        assert not cli.ARCHIVE.exists()
    finally:
        os.close(fd)


def test_immediate_purge_refuses_dirty_worktree(world, monkeypatch, capsys):
    job = job_at(world)
    wt = job / "out/wt"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: missing")
    command(monkeypatch, "retire", "owner/job")
    with pytest.raises(SystemExit):
        command(monkeypatch, "retire", "owner/job", "--purge")
    assert "dirty or unreadable" in capsys.readouterr().err
    assert job.exists()


def test_purge_removes_clean_git_worktree_and_preserves_dirty_one(world, monkeypatch, tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "initial"],
                   check=True)
    for name in ("clean", "dirty"):
        job = job_at(world, f"owner/{name}")
        wt = job / "out/wt"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(wt)], check=True)
        if name == "dirty":
            (wt / "keep.txt").write_text("unfinished work")
            with pytest.raises(SystemExit):
                command(monkeypatch, "retire", f"owner/{name}", "--purge")
            assert "dirty or unreadable" in capsys.readouterr().err
            assert (wt / "keep.txt").read_text() == "unfinished work"
        else:
            command(monkeypatch, "retire", f"owner/{name}", "--purge")
            assert not job.exists()
    listed = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"],
                            capture_output=True, text=True, check=True).stdout
    assert str(world / "owner/clean/out/wt") not in listed
    assert str(world / "owner/dirty/out/wt") in listed


@pytest.mark.parametrize("link_out", [False, True])
def test_purge_does_not_follow_worktree_symlinks(world, monkeypatch, tmp_path, link_out):
    job = job_at(world)
    external = tmp_path / "external"
    external.mkdir()
    target = external / "wt" if link_out else external
    target.mkdir(exist_ok=True)
    (target / ".git").write_text("gitdir: missing")
    (target / "keep.txt").write_text("external data")
    if link_out:
        (job / "out").symlink_to(external, target_is_directory=True)
    else:
        (job / "out").mkdir()
        (job / "out/wt").symlink_to(external, target_is_directory=True)
    command(monkeypatch, "retire", "owner/job", "--purge")
    assert not job.exists() and (target / "keep.txt").read_text() == "external data"


@pytest.mark.parametrize("days", ["0", "-1", "999999999999999999999999"])
def test_invalid_retention_does_not_retire(world, monkeypatch, days):
    job = job_at(world)
    with pytest.raises(SystemExit):
        command(monkeypatch, "retire", "owner/job", "--keep-days", days)
    assert not core.load_state(job).get("retiredAt")
    assert not cli.ARCHIVE.exists()


def test_expired_job_with_live_runner_is_not_purged(world, monkeypatch, capsys):
    job = job_at(world, retiredAt="2020-01-01T00:00:00+00:00", purgeAfter="2020-01-15T00:00:00+00:00")
    monkeypatch.setattr(watch.status, "running", lambda _: True)
    with pytest.raises(SystemExit):
        command(monkeypatch, "purge")
    assert "live runner" in capsys.readouterr().err
    assert job.exists()


def test_peer_messages_do_not_target_retired_jobs(world, monkeypatch):
    sender = job_at(world, "owner/sender")
    peer = job_at(world, "owner/peer", retiredAt="2026-01-01T00:00:00+00:00")
    core.route_to_peers(sender, "TO peer: follow up")
    assert not (peer / "steer").exists()
    assert '"kind":"peer_unknown"' in (sender / "live.jsonl").read_text()


@pytest.mark.parametrize("raw", ['[]', '{broken'])
def test_malformed_state_is_not_purged_or_messaged(world, monkeypatch, raw):
    sender = job_at(world, "owner/sender")
    peer = job_at(world, "owner/peer")
    (peer / "state.json").write_text(raw)
    with pytest.raises(SystemExit):
        command(monkeypatch, "purge")
    assert peer.exists()
    core.route_to_peers(sender, "TO peer: follow up")
    assert not (peer / "steer").exists()


@pytest.mark.parametrize("action", ["retire", "restore", "purge"])
def test_workers_cannot_change_retirement(world, monkeypatch, action):
    monkeypatch.setenv(core.WORKER_FLAG, "1")
    with pytest.raises(SystemExit) as error:
        command(monkeypatch, action, "owner/job")
    assert error.value.code == 2
