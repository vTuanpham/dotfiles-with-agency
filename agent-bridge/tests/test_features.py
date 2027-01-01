import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_bridge import agy, cli, codex, core, status
from agent_bridge.core import MESSAGING_RULE, human, tree_size, worker_env
from agent_bridge.peers import message_fields


def event(path, kind, **fields):
    with (path / "live.jsonl").open("a") as stream:
        stream.write(json.dumps({"kind": kind, **fields}) + "\n")


def test_gpu_request_releases_runner_without_auto_answering_or_granting(monkeypatch, tmp_path):
    from agent_bridge.status_inputs import unanswered

    monkeypatch.setenv("AGENT_BRIDGE_ROOT_WAIT", "0")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}")
    event(tmp_path, "message", text="URGENT: GPU access needed, /dev/dxg missing")
    event(tmp_path, "turn_completed")
    cli.linger(tmp_path, {}, state_path, None)
    assert unanswered(tmp_path, cli.events(tmp_path)) == 1
    assert core.load_state(tmp_path) == {}
    assert not (tmp_path / "steer").exists()


@pytest.mark.parametrize("args", [["--help"], ["guide"], ["guide", "workflow"]])
def test_worker_discovers_peer_workflow_without_job_launch_instructions(monkeypatch, capsys, args):
    monkeypatch.setenv(core.WORKER_FLAG, "1")
    monkeypatch.setattr(sys, "argv", ["agent-bridge", *args])
    cli.main()
    output = capsys.readouterr().out
    assert "agent-bridge peers" in output and "agent-bridge waiting" in output
    assert "agent-bridge start" not in output and "agent-resources cancel" in output


def test_linger_auto_answers_urgent_and_keeps_runner_until_resume(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_BRIDGE_ROOT_WAIT", "0")
    state_path = tmp_path / "state.json"
    (tmp_path / "steer").mkdir()
    state = {"autoAnswers": 0}
    state_path.write_text(json.dumps(state))
    calls = []

    class Backend:
        def run(self, job, state, path, prompt, resume=False):
            calls.append((prompt, resume, json.loads(path.read_text()).get("runnerPid")))
            if not resume:
                event(job, "message", level="urgent", text="Need a choice")
                event(job, "turn_completed")
            else:
                event(job, "steer_sent")
                event(job, "turn_completed")

    cli.run_with_linger(tmp_path, state, state_path, Backend(), "start", False, {})
    assert calls == [("start", False, None), ("", True, cli.os.getpid())]
    assert json.loads(state_path.read_text()).get("runnerPid") is None
    assert json.loads(state_path.read_text())["autoAnswers"] == 1
    assert "root_absent" in (tmp_path / "live.jsonl").read_text()


def test_linger_does_not_restart_after_stop(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_BRIDGE_ROOT_WAIT", "0")
    state_path = tmp_path / "state.json"
    state_path.write_text("{}")
    (tmp_path / "steer").mkdir()
    calls = []

    class Backend:
        def run(self, job, state, path, prompt, resume=False):
            calls.append(prompt)
            event(job, "message", level="urgent", text="Need a choice")
            event(job, "stopped")

    cli.run_with_linger(tmp_path, {}, state_path, Backend(), "start", False, {})
    assert calls == ["start"]


def test_agy_quota_error_does_not_switch_or_resume(monkeypatch, tmp_path):
    (tmp_path / "steer").mkdir()
    state = {"backend": "agy", "account": "a1"}
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state))
    calls = []

    def run(job, state, path, prompt, resume=False):
        calls.append((state["account"], resume))
        event(job, "turn_completed", error="quota reached")

    monkeypatch.setattr(agy, "run", run)
    monkeypatch.setattr(cli, "linger", lambda *args: None)
    cli.run_with_linger(tmp_path, state, path, agy, "start", False, {})
    assert calls == [("a1", False)]
    assert json.loads(path.read_text())["account"] == "a1"


def test_worker_env_and_peer_discovery_rule():
    current = Path("/jobs/owner/one")
    assert worker_env(current)["AGENT_BRIDGE_JOB"] == "owner/one"
    assert "agent-bridge peers shows sibling activity" in MESSAGING_RULE


def test_worker_peers_are_limited_to_current_owner(monkeypatch, tmp_path, capsys):
    jobs = tmp_path / "jobs"
    current, sibling, other = (
        jobs / "owner" / "current",
        jobs / "owner" / "sibling",
        jobs / "other" / "hidden",
    )
    current.mkdir(parents=True)
    sibling.mkdir()
    other.mkdir(parents=True)
    for path, backend in ((sibling, "agy"), (other, "codex")):
        (path / "state.json").write_text(json.dumps({"backend": backend, "model": "m", "title": path.name}))
    monkeypatch.setattr("agent_bridge.core.JOBS", jobs)
    monkeypatch.setenv("AGENT_BRIDGE_WORKER", "1")
    monkeypatch.setenv("AGENT_BRIDGE_JOB", "owner/current")
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "peers"])
    monkeypatch.setattr("agent_bridge.status.running", lambda _: False)
    cli.main()
    output = capsys.readouterr().out
    assert "sibling  ○ idle  agy  m  sibling" in output
    assert "hidden" not in output


def test_owners_summarizes_root_activity_and_unanswered_questions(monkeypatch, tmp_path, capsys):
    jobs = tmp_path / "jobs"
    job = jobs / "owner" / "question"
    job.mkdir(parents=True)
    (job / "state.json").write_text(json.dumps({"runnerPid": None, "backend": "codex"}))
    event(job, "question", level="urgent")
    owner = job.parent
    cli.record_root(job)
    monkeypatch.setattr(cli, "JOBS", jobs)
    monkeypatch.setattr("agent_bridge.core.JOBS", jobs)
    monkeypatch.setattr("agent_bridge.watch.JOBS", jobs)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "owners"])
    monkeypatch.setattr("agent_bridge.status.running", lambda _: False)
    cli.main()
    (job / "home").mkdir()
    (job / "home/real").symlink_to(tmp_path)  # a link to a big tree must not be counted
    (job / "out.bin").write_bytes(b"x" * 3000)
    cli.main()
    assert "jobs=1 running=0 unanswered_urgent=1 size=" in capsys.readouterr().out.splitlines()[-1]
    assert tree_size(job) < 10_000 and human(3000) == "2.9K"
    assert {"at", "harness"} <= set(json.loads((owner / "root.json").read_text()))
    (job / "steer").mkdir()
    (job / "steer/001.md").write_text("answer")
    assert cli.unanswered_urgent(job) == 0


def test_result_joins_messages_from_last_turn_only(tmp_path):
    event(tmp_path, "message", text="old")
    event(tmp_path, "turn_completed")
    event(tmp_path, "message", text="part one")
    event(tmp_path, "message", text="part two")
    event(tmp_path, "turn_completed")
    assert cli.result_text(tmp_path) == "part one\n\npart two"
    assert cli.result_text(tmp_path, all_messages=True) == "old\n\npart one\n\npart two"
    event(tmp_path, "message", text="partial final turn")
    assert cli.result_text(tmp_path) == "partial final turn"


def test_result_does_not_treat_compaction_as_finished_worker_work(tmp_path):
    event(tmp_path, "message", text="work result")
    event(tmp_path, "turn_completed")
    event(tmp_path, "compact_started")
    event(tmp_path, "compacted")
    event(tmp_path, "turn_completed", status="completed", purpose="compact")
    assert cli.result_text(tmp_path) == "work result"


def test_help_is_compact_command_map(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "--help"])
    with pytest.raises(SystemExit) as done:
        cli.main()
    assert done.value.code == 0
    output = capsys.readouterr().out
    assert len(output.encode()) < 3000
    for command in ("start", "resume", "steer", "watch", "result", "retire", "restore", "purge",
                    "compact", "guide", "sessions",
                    "owners", "peers", "interrupt", "stop"):
        assert f"    {command} " in output
    assert "start ... --watch" in output and "resumes idle jobs" in output
    assert "guide workflow" in output and "model-guide" in output


@pytest.mark.parametrize("command", ["start", "resume", "steer", "watch", "owners", "retire"])
def test_every_subcommand_help_renders(monkeypatch, capsys, command):
    # argparse formats help with %, so a bare "400%" crashes --help.
    monkeypatch.setattr(sys, "argv", ["agent-bridge", command, "--help"])
    with pytest.raises(SystemExit) as done:
        cli.main()
    assert done.value.code == 0 and "usage:" in capsys.readouterr().out


@pytest.mark.parametrize("topic, names", [(None, ("overview",)),
                                        ("workflow", ("overview",)), ("status", ("status",))])
def test_long_guidance_remains_reachable(monkeypatch, capsys, topic, names):
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "guide", *([topic] if topic else [])])
    cli.main()
    assert capsys.readouterr().out == cli.guide(*names) + "\n"


@pytest.mark.parametrize("argv, hint", [
    (["backends"], "invalid choice"),
    (["steer", "owner/job", "--message", "follow up"], "positional argument"),
    (["steer", "owner/job", "--message=follow up"], "positional argument"),
])
def test_guessed_commands_fail_with_hints(monkeypatch, capsys, argv, hint):
    monkeypatch.delenv("AGENT_BRIDGE_WORKER", raising=False)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", *argv])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert hint in capsys.readouterr().err


def test_queue_only_and_resume_queue_count(monkeypatch, tmp_path, capsys):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    now = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(core, "stamp", lambda: now)
    monkeypatch.setattr(status.time, "time", lambda: datetime.fromisoformat(now).timestamp())
    state = {"backend": "codex", "activeTurnId": None}
    (job / "state.json").write_text(json.dumps(state))
    monkeypatch.delenv("AGENT_BRIDGE_WORKER", raising=False)
    monkeypatch.setattr(cli, "resolve_job", lambda _: job)
    monkeypatch.setattr(cli.os, "fork", lambda: pytest.fail("--queue must not start a runner"))
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "steer", "owner/job", "follow up", "--queue"])
    cli.main()
    output = capsys.readouterr().out
    assert "queued:" in output and "agent-bridge resume owner/job" in output
    assert (job / "steer/001.md").read_text().strip() == "follow up"
    root_steer = next(
        json.loads(line)
        for line in (job / "live.jsonl").read_text().splitlines()
        if json.loads(line)["kind"] == "root_steer"
    )
    assert "preview" not in root_steer and "size" not in root_steer
    assert "text" not in root_steer
    second = core.make_steer(job, "another follow up")
    core.log(
        job,
        "root_steer",
        level="info",
        file=second.name,
        **message_fields("another follow up"),
    )
    (job / "steer/sent").mkdir()
    (job / "steer/sent/000.md").write_text("already sent")
    delivered = []

    def run(job, state, path, prompt, resume=False):
        from agent_bridge.core import poll_steers

        assert resume and prompt == ""
        while poll_steers(job, lambda text, cid: delivered.append(text), state=state):
            pass

    monkeypatch.setattr(codex, "run", run)
    monkeypatch.setattr(cli, "linger", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "resume", "owner/job"])
    cli.main()
    assert "resume: delivering 2 queued steer(s)" in capsys.readouterr().out
    assert delivered == ["follow up", "another follow up"]
    messages = status.Collector(jobs_root=tmp_path).collect().direct_messages
    assert [message.preview for message in messages if message.kind == "steer"] == [
        "follow up",
        "another follow up",
    ]


def test_root_steer_event_never_logs_a_secret_value(monkeypatch, tmp_path, capsys):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    state = {"backend": "codex", "activeTurnId": None}
    (job / "state.json").write_text(json.dumps(state))
    monkeypatch.setenv("SERVICE_TOKEN", "hidden-value")
    monkeypatch.delenv("AGENT_BRIDGE_WORKER", raising=False)
    monkeypatch.setattr(cli, "resolve_job", lambda _: job)
    monkeypatch.setattr(cli.os, "fork", lambda: pytest.fail("--queue must not start a runner"))
    text = "SERVICE_TOKEN=hidden-value"
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "steer", "owner/job", text, "--queue"])

    cli.main()

    root_steer = next(
        json.loads(line)
        for line in (job / "live.jsonl").read_text().splitlines()
        if json.loads(line)["kind"] == "root_steer"
    )
    assert "preview" not in root_steer and "size" not in root_steer
    assert text not in json.dumps(root_steer)
    assert (job / "steer/001.md").read_text().strip() == text
    assert "queued:" in capsys.readouterr().out
    assert status.Collector(jobs_root=tmp_path).collect().direct_messages == ()


@pytest.mark.parametrize("backend", ["codex", "claude", "agy", "opencode"])
def test_compact_cli_routes_only_supported_backends(monkeypatch, tmp_path, capsys, backend):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    (job / "state.json").write_text(json.dumps({"backend": backend}))
    monkeypatch.delenv("AGENT_BRIDGE_WORKER", raising=False)
    monkeypatch.setattr(cli, "resolve_job", lambda _: job)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "compact", "owner/job"])
    calls = []
    monkeypatch.setattr(cli.BACKENDS[backend], "run", lambda *a, **kw: calls.append(kw))
    monkeypatch.setattr(cli, "linger", lambda *a: pytest.fail("compaction must not resume queued steers"))
    cli.main()
    assert calls == [{"resume": True, "compact": True}]


def resume_with_switch(monkeypatch, tmp_path, *flags, fail=False, context=90_000, logins=(None, None),
                       confirm_compaction=True):
    job = tmp_path / "owner/job"
    job.mkdir(parents=True)
    state = {"backend": "codex", "model": "old", "effort": "low"}
    if context is not None:
        state["contextTokens"] = context
    if logins[0]:
        state["loginKey"] = logins[0]
    monkeypatch.setattr(cli.login, "current", lambda backend: logins[1])
    (job / "state.json").write_text(json.dumps(state))
    monkeypatch.delenv("AGENT_BRIDGE_WORKER", raising=False)
    monkeypatch.setattr(cli, "resolve_job", lambda _: job)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "resume", "owner/job", *flags])
    calls = []

    def run(job, state, path, prompt, resume=False, compact=False):
        stored = json.loads(Path(path).read_text())
        calls.append((compact, prompt, state["model"], state.get("effort"), stored.get("pendingSwitch")))
        if compact and fail:
            raise RuntimeError("compaction failed")
        if compact and confirm_compaction:
            event(job, "compacted")

    monkeypatch.setattr(cli.BACKENDS["codex"], "run", run)
    monkeypatch.setattr(cli, "linger", lambda *a: None)
    return job, calls


def test_resume_compact_compacts_on_the_current_model_before_switching(monkeypatch, tmp_path, capsys):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "new", "--effort", "high", "--compact")
    cli.main()
    assert calls == [
        (True, "", "old", "low", {"model": "new", "effort": "high"}),
        (False, "Continue.", "new", "high", None),
    ]
    assert json.loads((job / "state.json").read_text())["model"] == "new"
    output = capsys.readouterr().out
    assert ("compacting on the current model, then switch to model=new, effort=high and continue "
            "the same native session") in output
    assert "model_switch_ready" in (job / "live.jsonl").read_text()


def test_choosing_to_compact_a_large_context_just_runs_in_order(monkeypatch, tmp_path, capsys):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "new", "--compact", context=200_000)
    cli.main()
    assert calls[0][0] is True and calls[0][2] == "old" and calls[1][2] == "new"
    assert "switch:" not in capsys.readouterr().out


def test_failed_compaction_leaves_the_model_unchanged(monkeypatch, tmp_path):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "new", "--compact", fail=True)
    with pytest.raises(SystemExit):
        cli.main()
    assert calls == [(True, "", "old", "low", {"model": "new", "effort": None})]
    state = json.loads((job / "state.json").read_text())
    assert state["model"] == "old" and "pendingSwitch" not in state


def test_unconfirmed_compaction_does_not_apply_pending_switch(monkeypatch, tmp_path):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "new", "--compact",
                                    confirm_compaction=False)
    cli.main()
    state = json.loads((job / "state.json").read_text())
    assert calls == [(True, "", "old", "low", {"model": "new", "effort": None})]
    assert state["model"] == "old" and "pendingSwitch" not in state
    assert "model switch and follow-up were not applied" in (job / "live.jsonl").read_text()


def test_compact_noop_without_a_switch_still_continues_the_same_session(monkeypatch, tmp_path):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--compact", confirm_compaction=False)
    cli.main()
    assert calls == [
        (True, "", "old", "low", None),
        (False, "Continue.", "old", "low", None),
    ]
    assert json.loads((job / "state.json").read_text())["model"] == "old"


def test_resume_requires_a_choice_after_an_interrupted_compact_switch(monkeypatch, tmp_path):
    job, calls = resume_with_switch(monkeypatch, tmp_path)
    state = json.loads((job / "state.json").read_text())
    state["pendingSwitch"] = {"model": "new", "effort": "high"}
    (job / "state.json").write_text(json.dumps(state))

    with pytest.raises(SystemExit):
        cli.main()

    assert calls == []
    assert json.loads((job / "state.json").read_text())["pendingSwitch"] == {
        "model": "new", "effort": "high"}


def test_plain_switch_of_a_small_context_says_nothing(monkeypatch, tmp_path, capsys):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "new")
    cli.main()
    assert calls == [(False, "Continue.", "new", "low", None)]
    assert "switch:" not in capsys.readouterr().out
    job, calls = resume_with_switch(monkeypatch, tmp_path / "effort", "--effort", "high")
    cli.main()
    assert capsys.readouterr().out.count("switch:") == 0


def test_plain_switch_of_a_large_context_asks_for_a_choice_first(monkeypatch, tmp_path, capsys):
    big = 200_000
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "new", context=big)
    with pytest.raises(SystemExit):
        cli.main()
    err = capsys.readouterr().err
    assert "about 200k tokens" in err and "--compact" in err and "--no-compact" in err
    assert calls == [] and json.loads((job / "state.json").read_text())["model"] == "old"
    for flags in (("--no-compact",), ("--compact",)):  # either answer is accepted
        where = tmp_path / flags[0]
        job, calls = resume_with_switch(monkeypatch, where, "--model", "new", *flags, context=big)
        cli.main()
        assert calls and json.loads((job / "state.json").read_text())["model"] == "new"


def test_unchanged_model_or_unknown_context_needs_no_choice(monkeypatch, tmp_path):
    job, calls = resume_with_switch(monkeypatch, tmp_path, "--model", "old", context=900_000)
    cli.main()
    assert calls == [(False, "Continue.", "old", "low", None)]
    job, calls = resume_with_switch(monkeypatch, tmp_path / "unknown", "--model", "new", context=None)
    cli.main()
    assert calls == [(False, "Continue.", "new", "low", None)]


def test_retire_archives_report_and_keeps_job(tmp_path, monkeypatch, capsys):
    jobs = tmp_path / "jobs"
    job = jobs / "owner" / "done"
    job.mkdir(parents=True)
    (job / "state.json").write_text(json.dumps({"backend": "codex", "model": "m", "title": "Done"}))
    (job / "prompt.md").write_text("prompt body")
    event(job, "message", text="Final report")
    archive = tmp_path / "archive.jsonl"
    monkeypatch.setattr("agent_bridge.core.JOBS", jobs)
    monkeypatch.setattr(cli, "ARCHIVE", archive)
    monkeypatch.delenv("AGENT_BRIDGE_WORKER", raising=False)
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "retire", "owner/done"])
    monkeypatch.setattr("agent_bridge.status.running", lambda _: True)
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1 and job.exists() and not archive.exists()
    monkeypatch.setattr("agent_bridge.status.running", lambda _: False)
    cli.main()
    assert "retired owner/done; purge after " in capsys.readouterr().out
    row = json.loads(archive.read_text())
    assert row["job"] == "owner/done" and row["prompt"] == "prompt body"
    assert row["final"] == "Final report"
    assert job.exists()
    state = json.loads((job / "state.json").read_text())
    assert state["retiredAt"] == row["retiredAt"]
    assert state["purgeAfter"] == row["purgeAfter"]


def test_a_changed_login_is_noted_like_a_model_change_for_a_large_context_only(monkeypatch, tmp_path, capsys):
    job, calls = resume_with_switch(monkeypatch, tmp_path / "small", logins=("a", "b"))
    cli.main()
    assert calls and "switch:" not in capsys.readouterr().out  # a small context moves quietly
    assert json.loads((job / "state.json").read_text())["loginKey"] == "b"

    job, calls = resume_with_switch(monkeypatch, tmp_path / "large", context=200_000, logins=("a", "b"))
    with pytest.raises(SystemExit):
        cli.main()
    err = capsys.readouterr().err
    assert "The login changed" in err and "about 200k tokens" in err and "out of quota" in err
    assert "agent-bridge compact owner/job" in err and "Switch back to the previous login" in err
    assert "--no-compact" in err and "--compact (" not in err and calls == []
    assert json.loads((job / "state.json").read_text())["loginKey"] == "a"  # nothing recorded before a choice

    where = tmp_path / "ack"
    job, calls = resume_with_switch(monkeypatch, where, "--no-compact", context=200_000, logins=("a", "b"))
    cli.main()
    assert calls and json.loads((job / "state.json").read_text())["loginKey"] == "b"

    job, calls = resume_with_switch(monkeypatch, tmp_path / "same", context=200_000, logins=("a", "a"))
    cli.main()  # the same login, or one never recorded, asks for nothing
    job, calls = resume_with_switch(monkeypatch, tmp_path / "new", context=200_000, logins=(None, "b"))
    cli.main()
    assert calls
