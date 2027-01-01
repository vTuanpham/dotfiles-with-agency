import multiprocessing
import os
import sys
import time
from pathlib import Path

import pytest

from agent_bridge import cli, core


@pytest.fixture
def job(tmp_path, monkeypatch):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    core.save(job / "state.json", {"backend": "codex", "threadId": "original", "autoAnswers": 2})
    monkeypatch.delenv(core.WORKER_FLAG, raising=False)
    monkeypatch.setattr(cli, "resolve_job", lambda _: job)
    monkeypatch.setattr(cli, "linger", lambda *args: None)
    return job


@pytest.mark.parametrize("decision", ["retry", "sent"])
def test_resolve_uncertain_agy_steer(job, monkeypatch, capfd, decision):
    from agent_bridge import agy_acp

    queued = core.make_steer(job, "original")
    marker = {"id": "steer-001", "file": queued.name}
    core.save(job / "state.json", {"backend": "agy", "conversationId": "original", "inflight": marker})
    (job / "runner.log").write_text("stale error\n")
    monkeypatch.setattr(cli.BACKENDS["agy"], "run", agy_acp.run)
    with pytest.raises(SystemExit):
        steer("second")
    error = capfd.readouterr().err
    assert "exit 1" in error and "stale error" not in error
    assert "resolve-steer owner/job 001" in error and "transcript_full.jsonl" in error
    argv = ["agent-bridge", "resolve-steer", "owner/job", "002", decision]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        cli.main()
    assert core.load_state(job)["inflight"] == marker
    argv[3] = "001"
    cli.main()
    assert core.load_state(job)["inflight"] is None
    assert queued.exists() == (decision == "retry")
    assert (job / "steer/sent/001.md").exists() == (decision == "sent")
    assert (job / "steer/002.md").read_text() == "second\n"


def test_agy_crash_after_move_only_allows_confirmation(job, monkeypatch):
    queued = core.make_steer(job, "original")
    marker = {"id": "steer-001", "file": queued.name}
    core.save(job / "state.json", {"backend": "agy", "conversationId": "original", "inflight": marker})
    (job / "steer/sent").mkdir()
    queued.rename(job / "steer/sent/001.md")
    argv = ["agent-bridge", "resolve-steer", "owner/job", "001", "retry"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        cli.main()
    assert core.load_state(job)["inflight"] == marker
    argv[-1] = "sent"
    cli.main()
    assert core.load_state(job)["inflight"] is None and not queued.exists()


def steer(text="follow up", *flags):
    argv = sys.argv
    sys.argv = ["agent-bridge", "steer", "owner/job", text, *flags]
    try:
        cli.main()
    finally:
        sys.argv = argv


def steer_argv(*args):
    argv = sys.argv
    sys.argv = ["agent-bridge", "steer", *args]
    try:
        cli.main()
    finally:
        sys.argv = argv


def deliver(job, state, path, prompt, resume=False):
    core.runner_started(state, path)
    core.log(job, "test_run", prompt=prompt, resume=resume, pid=os.getpid())
    while core.poll_steers(
        job, lambda text, cid: core.log(job, "test_delivery", text=text, cid=cid), state=state
    ):
        pass
    core.log(job, "turn_completed")
    core.runner_finished(state, path)


def wait_idle(job):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            fd = core.lock_runner(job)
        except RuntimeError:
            time.sleep(0.01)
        else:
            os.close(fd)
            for event in cli.events(job):
                if event["kind"] == "test_run":
                    try:
                        os.waitpid(event["pid"], 0)
                    except ChildProcessError:
                        pass
            return
    pytest.fail("runner did not finish")


@pytest.mark.parametrize("queued", [False, True])
def test_resume_continues_same_thread_or_delivers_queued_steer(job, monkeypatch, queued):
    if queued:
        core.make_steer(job, "queued instruction")
    monkeypatch.setattr(cli.codex, "run", deliver)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "resume", "owner/job",
                                     "--model", "replacement", "--effort", "high"])
    cli.main()
    events = cli.events(job)
    launch = next(event for event in events if event["kind"] == "test_run")
    assert launch["prompt"] == ("" if queued else "Continue.")
    assert launch["resume"] is True
    state = core.load_state(job)
    assert state["threadId"] == "original" and state["model"] == "replacement" and state["effort"] == "high"
    delivered = [event["text"] for event in events if event["kind"] == "test_delivery"]
    assert delivered == (["queued instruction"] if queued else [])


def test_start_saves_pass_env_names_and_resume_uses_current_values(job, monkeypatch, tmp_path):
    (job / "state.json").unlink()
    (job / "prompt.md").write_text("start fixture")
    monkeypatch.setattr(cli.codex, "active_account", lambda: "")
    monkeypatch.setattr(cli.login, "current", lambda _: None)
    monkeypatch.delenv(core.DENY_ENV, raising=False)
    monkeypatch.setenv(core.PASS_ENV, "FIXTURE_API_KEY")
    monkeypatch.setenv("FIXTURE_API_KEY", "original-fixture-value")
    observed = []

    def launch(job, state, path, prompt, resume=False):
        observed.append(core.worker_env(job, state=state).get("FIXTURE_API_KEY"))
        deliver(job, state, path, prompt, resume)

    monkeypatch.setattr(cli.codex, "run", launch)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "start", "owner/job", "--backend", "codex",
                                     "--title", "Fixture", "--cwd", str(tmp_path), "--sandbox", "read-only"])
    cli.main()
    assert core.load_state(job)["passEnv"] == "FIXTURE_API_KEY"
    assert "original-fixture-value" not in (job / "state.json").read_text()

    monkeypatch.delenv(core.PASS_ENV)
    monkeypatch.setenv("FIXTURE_API_KEY", "rotated-fixture-value")
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "resume", "owner/job"])
    cli.main()

    monkeypatch.setenv(core.DENY_ENV, "FIXTURE_API_KEY")
    cli.main()
    assert core.load_state(job)["passEnv"] == "FIXTURE_API_KEY"
    monkeypatch.delenv(core.DENY_ENV)
    monkeypatch.setenv(core.PASS_ENV, "")
    cli.main()
    assert "passEnv" not in core.load_state(job)
    assert observed == ["original-fixture-value", "rotated-fixture-value", None, None]


@pytest.mark.parametrize("command", ["resume", "steer", "compact"])
def test_missing_saved_env_stops_launch_without_changing_queue(job, monkeypatch, capsys, command):
    core.save(job / "state.json", {**core.load_state(job), "passEnv": "FIXTURE_API_KEY"})
    monkeypatch.delenv(core.PASS_ENV, raising=False)
    monkeypatch.delenv(core.DENY_ENV, raising=False)
    monkeypatch.delenv("FIXTURE_API_KEY", raising=False)
    monkeypatch.setattr(cli.login, "current", lambda _: None)
    queued = core.make_steer(job, "already queued")
    args = ["agent-bridge", command, "owner/job"]
    if command == "steer":
        args.append("new message")
    monkeypatch.setattr(sys, "argv", args)

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1
    assert "missing worker environment variables: FIXTURE_API_KEY" in capsys.readouterr().err
    assert list((job / "steer").glob("*.md")) == [queued]
    assert queued.read_text() == "already queued\n"


@pytest.mark.parametrize("args,timeout,text", [
    (("owner/job", "--watch", "after flag"), 1800, "after flag"),
    (("owner/job", "--watch", "20", "after timeout"), 20, "after timeout"),
    (("owner/job", "--watch=20", "after equals"), 20, "after equals"),
    (("owner/job", "before flag", "--watch"), 1800, "before flag"),
    (("owner/job", "123", "--watch"), 1800, "123"),
])
def test_steer_watch_positionals(job, monkeypatch, args, timeout, text):
    monkeypatch.setattr(cli.codex, "run", deliver)
    seen = []
    monkeypatch.setattr(cli, "watch", lambda *args, **kwargs: seen.append(kwargs) or True)
    steer_argv(*args)
    wait_idle(job)
    assert (job / "steer/sent/001.md").read_text() == text + "\n"
    assert seen[0]["timeout"] == timeout


def test_invalid_watch_with_existing_text_errors_helpfully(job, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        steer_argv("owner/job", "first message", "--watch", "a long invalid watch value")
    message = capsys.readouterr().err
    assert error.value.code == 2
    assert "put text before --watch" in message
    assert "use --watch=SECONDS" in message
    assert "or use --prompt-file" in message
    assert "a long invalid watch value" not in message
    assert not (job / "steer").exists()


@pytest.mark.parametrize("backend,key", [
    ("codex", "threadId"), ("claude", "sessionId"),
    ("agy", "conversationId"), ("opencode", "sessionId"),
])
def test_idle_steer_resumes_detached_and_delivers(job, monkeypatch, capfd, backend, key):
    core.save(job / "state.json", {"backend": backend, key: "original", "activeTurnId": None,
                                  "passEnv": "FIXTURE_API_KEY"})
    monkeypatch.delenv(core.PASS_ENV, raising=False)
    monkeypatch.delenv(core.DENY_ENV, raising=False)
    monkeypatch.setenv("FIXTURE_API_KEY", "fixture")

    def launch(job, state, path, prompt, resume=False):
        assert core.worker_env(job, state=state)["FIXTURE_API_KEY"] == "fixture"
        deliver(job, state, path, prompt, resume)

    monkeypatch.setattr(cli.BACKENDS[backend], "run", launch)
    steer()
    wait_idle(job)
    output = capfd.readouterr()
    assert output.out.strip() == str(job / "steer/001.md")
    assert "steer 001" in output.err and "session=original" in output.err
    runs = [e for e in cli.events(job) if e["kind"] == "test_run"]
    assert len(runs) == 1 and runs[0]["resume"] and runs[0]["prompt"] == ""
    assert runs[0]["pid"] != os.getpid()
    assert (job / "steer/sent/001.md").read_text() == "follow up\n"
    state = core.load_state(job)
    assert state[key] == "original" and state["autoAnswers"] == 0


@pytest.mark.parametrize("matching_receipt", [False, True])
def test_live_steer_receipt_requires_its_own_native_confirmation(job, monkeypatch, capsys, matching_receipt):
    core.log(job, "steer_sent", file="001.md")  # Before this submission.
    make_steer = cli.make_steer

    def enqueue(job, text):
        path = make_steer(job, text)
        # A busy runner can log delivery before the root logs its enqueue event.
        core.log(job, "steer_sent", file=path.name if matching_receipt else "002.md")
        return path

    monkeypatch.setattr(cli, "make_steer", enqueue)
    fd = core.lock_runner(job)
    try:
        steer()
    finally:
        os.close(fd)
    output = capsys.readouterr()
    assert output.out.strip() == str(job / "steer/001.md")
    receipt = "accepted" if matching_receipt else "awaiting native confirmation"
    assert f"existing runner; steer 001 {receipt}" in output.err


@pytest.mark.parametrize("backend,key", [
    ("codex", "threadId"), ("claude", "sessionId"), ("opencode", "sessionId"),
])
def test_steer_gpu_grants_access_on_idle_launch(job, monkeypatch, backend, key):
    state = {"backend": backend, key: "original", "sandbox": "workspace-write",
             "cwd": str(job), "writableRoots": []}
    core.save(job / "state.json", state)
    monkeypatch.setattr(cli.gpu, "DEVICE", Path("/dev/null"))
    monkeypatch.setattr(cli.gpu, "SYSTEM_TOOLS", ())

    def run(job, state, path, prompt, resume=False):
        assert state["gpu"] is True
        path_entries = core.worker_env(job, state=state)["PATH"].split(os.pathsep)
        assert path_entries[0] == str(cli.gpu.LAUNCHER.parent)
        deliver(job, state, path, prompt, resume)

    monkeypatch.setattr(cli.BACKENDS[backend], "run", run)
    steer("Run the CUDA check", "--gpu")
    wait_idle(job)
    assert (job / "steer/sent/001.md").read_text() == "Run the CUDA check\n"
    state = core.load_state(job)
    assert state["gpu"] is True and state[key] == "original"


def test_steer_gpu_rejects_changing_live_runner_before_queueing(job, monkeypatch, capsys):
    state = core.load_state(job)
    monkeypatch.setattr(cli.gpu, "launcher", lambda state: Path("/test/bwrap"))
    with pytest.raises(SystemExit) as error:
        fd = core.lock_runner(job)
        try:
            steer("Run CUDA", "--gpu")
        finally:
            os.close(fd)
    assert error.value.code == 1
    assert "agent-bridge resume owner/job --gpu" in capsys.readouterr().err
    assert not (job / "steer").exists()
    assert core.load_state(job) == state


@pytest.mark.parametrize("backend,key", [
    ("codex", "threadId"), ("claude", "sessionId"), ("agy", "conversationId"), ("opencode", "sessionId"),
])
def test_resume_and_idle_steer_change_roots_in_the_same_session(job, monkeypatch, tmp_path, backend, key):
    old, extra, alias = [tmp_path / name for name in ("old", "extra folder", "alias")]
    old.mkdir()
    extra.mkdir()
    alias.symlink_to(extra, target_is_directory=True)
    core.save(job / "state.json", {"backend": backend, key: "original", "sandbox": "workspace-write",
                                   "cwd": str(job), "writableRoots": [str(job), str(old)]})
    monkeypatch.setattr(cli.login, "current", lambda _: None)

    def run(job, state, path, prompt, resume=False):
        core.log(job, "test_roots", roots=state["writableRoots"], session=state[key], resume=resume)
        deliver(job, state, path, prompt, resume)

    monkeypatch.setattr(cli.BACKENDS[backend], "run", run)
    monkeypatch.setattr(sys, "argv", [
        "agent-bridge", "resume", "owner/job", "--writable-root", str(alias), "--writable-root", str(extra),
    ])
    cli.main()
    # A grant can still be removed after the directory has gone away.
    old.rmdir()
    steer("follow up", "--remove-writable-root", str(old))
    wait_idle(job)
    launches = [event for event in cli.events(job) if event["kind"] == "test_roots"]
    assert [event["roots"] for event in launches] == [
        [str(job), str(old), str(extra)], [str(job), str(extra)]
    ]
    assert all(event["session"] == "original" and event["resume"] for event in launches)
    assert core.load_state(job)["writableRoots"] == [str(job), str(extra)]
    assert (job / "steer/sent/001.md").read_text().endswith("follow up\n")


@pytest.mark.parametrize("condition,flag,expected", [
    ("live", "--writable-root", "change at launch"),
    ("queued", "--remove-writable-root", "cannot be used with --queue"),
    ("read-only", "--writable-root", "require workspace-write"),
    ("missing", "--writable-root", "not an existing directory"),
    ("cwd", "--remove-writable-root", "working directory is always writable"),
    ("conflict", "--writable-root", "cannot add and remove the same writable root"),
])
def test_invalid_writable_root_steer_keeps_state_and_queue(job, tmp_path, capsys, condition, flag, expected):
    path = tmp_path / "extra"
    if condition != "missing":
        path.mkdir()
    state = core.load_state(job)
    state.update({"sandbox": "read-only" if condition == "read-only" else "workspace-write",
                  "cwd": str(job), "writableRoots": [str(job)]})
    core.save(job / "state.json", state)
    flags = [flag, str(job if condition == "cwd" else path)]
    if condition == "queued":
        flags.append("--queue")
    if condition == "conflict":
        flags.extend(("--remove-writable-root", str(path)))
    fd = core.lock_runner(job) if condition == "live" else None
    try:
        with pytest.raises(SystemExit):
            steer("follow up", *flags)
    finally:
        if fd is not None:
            os.close(fd)
    assert expected in capsys.readouterr().err
    assert core.load_state(job) == state
    assert not (job / "steer").exists()


def test_steer_without_gpu_guides_root_and_existing_worker(job, monkeypatch, capsys):
    state = core.load_state(job)
    state["sandbox"] = "workspace-write"
    core.save(job / "state.json", state)
    monkeypatch.setattr(cli.gpu, "DEVICE", Path("/dev/null"))
    steer("Run the CUDA check", "--queue")
    hint = "agent-bridge resume owner/job --gpu"
    assert hint in capsys.readouterr().err
    prompt = (job / "steer/001.md").read_text()
    assert hint not in prompt and "/dev/dxg is missing" in prompt and "URGENT: GPU access" in prompt
    assert prompt.endswith("Run the CUDA check\n")
    assert not core.load_state(job).get("gpu")


def test_idle_steer_watch_reads_from_before_enqueue(job, monkeypatch, capfd):
    core.log(job, "old")
    before = (job / "live.jsonl").stat().st_size
    monkeypatch.setattr(cli.codex, "run", deliver)
    seen = []
    monkeypatch.setattr(cli, "watch", lambda *args, **kwargs: seen.append((args, kwargs)) or True)
    steer("follow up", "--watch", "20")
    wait_idle(job)
    assert seen == [((["owner/job"], True), {"timeout": 20, "offsets": {job: before}})]


def test_idle_steer_watch_releases_the_owner_lock_while_it_follows(job, monkeypatch, capfd):
    import fcntl

    monkeypatch.setattr(cli.codex, "run", deliver)
    free = []

    def watch(*args, **kwargs):
        # Another steer, ack or watch on this owner must not queue behind a 30-minute follow.
        fd = os.open(job.parent / "root.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            free.append(True)
        except BlockingIOError:
            free.append(False)
        finally:
            os.close(fd)
        return True

    monkeypatch.setattr(cli, "watch", watch)
    steer("follow up", "--watch", "20")
    wait_idle(job)
    assert free == [True]


def test_concurrent_steers_share_one_resume_and_deliver_in_queue_order(job, monkeypatch, capfd):
    ctx = multiprocessing.get_context("fork")
    release = ctx.Event()

    def run(*args, **kwargs):
        core.runner_started(args[1], args[2])
        assert release.wait(5)
        deliver(*args, **kwargs)

    monkeypatch.setattr(cli.codex, "run", run)
    done = [ctx.Event(), ctx.Event()]

    def command(text, returned):
        steer(text)
        returned.set()

    workers = [ctx.Process(target=command, args=(text, returned))
               for text, returned in zip(("first", "second"), done)]
    try:
        for worker in workers:
            worker.start()
        for returned in done:
            assert returned.wait(5)
    finally:
        release.set()
        for worker in workers:
            worker.join(5)
            if worker.is_alive():
                worker.terminate()
                worker.join()
    assert all(worker.exitcode == 0 for worker in workers)
    wait_idle(job)
    events = cli.events(job)
    assert len([e for e in events if e["kind"] == "test_run"]) == 1
    deliveries = [e for e in events if e["kind"] == "test_delivery"]
    assert [e["cid"] for e in deliveries] == ["steer-001", "steer-002"]
    assert {e["text"] for e in deliveries} == {"first", "second"}
    assert [e["text"] for e in deliveries] == [
        p.read_text().strip() for p in sorted((job / "steer/sent").glob("*.md"))
    ]
    assert capfd.readouterr().err.count("runner started") == 1


def test_steer_while_runner_finishes_is_delivered_by_that_runner(job, monkeypatch):
    ctx = multiprocessing.get_context("fork")
    ready, finish, finished = ctx.Event(), ctx.Event(), ctx.Event()

    def run(job, state, path, prompt, resume=False):
        if resume:
            return deliver(job, state, path, prompt, resume)
        core.runner_started(state, path)
        core.runner_finished(state, path)  # backend cleanup precedes runner lock release
        ready.set()
        assert finish.wait(5)
        finished.set()

    def start():
        fd = core.lock_runner(job)
        cli.run_with_linger(job, core.load_state(job), job / "state.json", cli.codex, "work", False, {}, fd)

    make_steer = cli.make_steer

    def enqueue(*args):
        finish.set()
        assert finished.wait(5)
        return make_steer(*args)

    monkeypatch.setattr(cli.codex, "run", run)
    worker = ctx.Process(target=start)
    worker.start()
    try:
        assert ready.wait(5)
        monkeypatch.setattr(cli, "make_steer", enqueue)
        monkeypatch.setattr(cli.os, "fork", lambda: pytest.fail("existing runner must own delivery"))
        steer()
        worker.join(5)
        assert worker.exitcode == 0
        assert (job / "steer/sent/001.md").read_text() == "follow up\n"
        runs = [e for e in cli.events(job) if e["kind"] == "test_run"]
        assert len(runs) == 1 and runs[0]["resume"]
    finally:
        finish.set()
        if worker.is_alive():
            worker.terminate()
            worker.join()


@pytest.mark.parametrize("active,question", [(True, False), (False, False), (True, True)])
def test_live_runner_steer_preserves_turn_and_question(job, monkeypatch, active, question):
    state = core.load_state(job)
    state.update(activeTurnId="turn" if active else None, runnerPid=os.getpid())
    core.save(job / "state.json", state)
    original = (job / "state.json").read_bytes()
    if question:
        core.log(job, "question", requestId="pending")
    fd = core.lock_runner(job)
    monkeypatch.setattr(cli.os, "fork", lambda: pytest.fail("live runner must not be duplicated"))
    try:
        steer()
    finally:
        os.close(fd)
    assert (job / "state.json").read_bytes() == original
    assert (job / "steer/001.md").read_text() == "follow up\n"
    assert not (job / "inbox").exists()


def test_live_agy_steer_is_not_queued(job, monkeypatch, capsys):
    state = core.load_state(job)
    state.update(backend="agy", activeTurnId="turn", runnerPid=os.getpid())
    core.save(job / "state.json", state)
    fd = core.lock_runner(job)
    monkeypatch.setattr(cli.os, "fork", lambda: pytest.fail("live runner must own delivery"))
    try:
        steer()
    finally:
        os.close(fd)
    assert "queued for the next turn" not in capsys.readouterr().out
    assert (job / "steer/001.md").read_text() == "follow up\n"


@pytest.mark.parametrize("backend", ["opencode", "agy"])
def test_explicit_queue_keeps_next_turn_marker(job, backend):
    state = core.load_state(job)
    state["backend"] = backend
    core.save(job / "state.json", state)
    steer("later", "--queue")
    assert (job / "steer/001.md").read_text() == "later\n"
    assert (job / "steer/001.queue").is_file()


def test_steer_retired_job_requires_restore(job, capsys):
    state = core.load_state(job)
    state["retiredAt"] = core.stamp()
    core.save(job / "state.json", state)
    with pytest.raises(SystemExit) as error:
        steer()
    assert error.value.code == 1
    assert "agent-bridge restore owner/job" in capsys.readouterr().err
    assert not (job / "steer").exists()
    assert core.load_state(job) == state


def test_runner_resets_auto_answers_after_delivering_root_steer(job, monkeypatch):
    def run(job, state, path, prompt, resume=False):
        steer()
        deliver(job, state, path, prompt, resume)

    def linger(job, state, *args):
        assert state["autoAnswers"] == 0

    monkeypatch.setattr(cli.codex, "run", run)
    monkeypatch.setattr(cli, "linger", linger)
    cli.run_with_linger(job, core.load_state(job), job / "state.json", cli.codex, "work", False, {},
                        core.lock_runner(job))
    assert core.load_state(job)["autoAnswers"] == 0


@pytest.mark.parametrize("flags", [("--queue", "--watch"), ("--queue", "--gpu"), ()])
def test_invalid_steer_does_not_queue(job, flags):
    with pytest.raises(SystemExit):
        steer("" if not flags else "follow up", *flags)
    assert not (job / "steer").exists()


@pytest.mark.parametrize("ending", ["stopped", "compact", "error"])
def test_runner_leaves_queue_on_stop_compact_or_error(job, ending):
    core.make_steer(job, "later")
    calls = []

    class Backend:
        def run(self, job, state, path, prompt, **kwargs):
            calls.append(kwargs)
            if ending == "error":
                raise RuntimeError("backend failed")
            core.log(job, ending)

    fd = core.lock_runner(job)
    extra = {"compact": True} if ending == "compact" else {}
    if ending == "error":
        with pytest.raises(RuntimeError, match="backend failed"):
            cli.run_with_linger(job, core.load_state(job), job / "state.json", Backend(), "", True, extra, fd)
    else:
        cli.run_with_linger(job, core.load_state(job), job / "state.json", Backend(), "", True, extra, fd)
    assert len(calls) == 1
    assert (job / "steer/001.md").read_text() == "later\n"
    os.close(core.lock_runner(job))
