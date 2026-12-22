import json
import os
import sqlite3
import sys
import threading
from datetime import datetime
from pathlib import Path

import jsonschema
import pytest
from agent_accounts import codex
from agent_accounts.models import Quota, QuotaWindow
from agent_accounts.readers import agy_quota
from agent_resources import heavy

from agent_bridge import cli, core, owner_binding, peers, status, status_model, status_render, watch
from agent_bridge.acknowledgements import acknowledge, displayed, event_lines, urgent
from agent_bridge.status_model import HeavyQueue, HeavyRequest, HostPressure

NOW = "2026-10-27T00:00:00+00:00"
SCHEMA = json.loads(Path(status.__file__).with_name("status.schema.json").read_text())
VALIDATE = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    monkeypatch.setattr(core, "JOBS", root)
    monkeypatch.setattr(cli, "JOBS", root)
    monkeypatch.setattr(watch, "JOBS", root)
    monkeypatch.setattr(status, "running", lambda s: bool(s.get("runnerPid")))
    monkeypatch.setattr(status, "tree_cpu", lambda _: None)
    monkeypatch.setattr(status, "quotas", lambda *_: ())
    monkeypatch.setattr(core, "stamp", lambda: NOW)
    monkeypatch.setattr(status.time, "time", lambda: datetime.fromisoformat(NOW).timestamp())
    return root


def job_at(root, name="owner/a", **state):
    job = root / name
    job.mkdir(parents=True)
    core.save(job / "state.json", {"backend": "codex", "title": "Check status", **state})
    return job


def event(job, kind, **fields):
    core.append(job / "live.jsonl", {"at": NOW, "kind": kind, **fields})


def test_status_root_filter_follows_handoff(world, monkeypatch, capsys):
    bound = job_at(world, "bound/worker").parent
    other = job_at(world, "other/worker").parent
    job_at(world, "unbound/worker")
    owner_binding.record(bound, {"backend": "codex", "session_id": "current"})
    owner_binding.record(other, {"backend": "claude", "session_id": "current"})
    monkeypatch.setattr(
        sys, "argv", ["agent-bridge", "status", "--json", "--no-quotas", "--root", "codex:current"],
    )

    cli.main()
    snapshot = json.loads(capsys.readouterr().out)
    assert [job["id"] for job in snapshot["jobs"]] == ["bound/worker"]
    assert [owner["id"] for owner in snapshot["owners"]] == ["bound"]

    owner_binding.handoff(bound, {"backend": "codex", "session_id": "new"})
    cli.main()
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["jobs"] == snapshot["owners"] == []


def test_native_question_stops_waking_after_answer_without_an_ack(world):
    job = job_at(world, runnerPid=12)
    collector = status.Collector()
    event(job, "question", inputId="form", question="Pick one.")
    assert [item.kind for item in collector.collect().wake_events] == ["question"]

    event(job, "question_answered", inputId="form")
    snapshot = collector.collect()
    assert not snapshot.wake_events
    assert any(item.kind == "question" for item in snapshot.events)


@pytest.mark.parametrize("backend", ["codex", "claude", "agy", "opencode"])
def test_status_prefers_native_reported_effort_without_changing_request(world, backend):
    job = job_at(world, backend=backend, model=None, resolvedModel="native-model",
                 effort=None, effectiveEffort="medium")
    snapshot = status.Collector().collect()
    assert snapshot.jobs[0].effort == "medium"
    assert snapshot.jobs[0].model == "native-model"
    assert json.loads((job / "state.json").read_text())["effort"] is None
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


@pytest.mark.parametrize("options,valid", [
    (["quiet", "steady", "deep"], True), (["quiet"], False), (["steady", "steady"], False), ([3], False),
])
def test_status_only_publishes_usable_worker_scales(world, options, valid):
    job_at(world, backend="agy", resolvedModel="native-model", effectiveEffort="steady", effortLevels=options)
    snapshot = status.Collector().collect()
    assert snapshot.jobs[0].effort_levels == (options if valid else None)
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_codex_status_recovers_omitted_defaults_from_its_own_native_thread_index(world):
    job = job_at(world, model=None, effort=None, threadId="worker")
    home = job / "home/codex"
    home.mkdir(parents=True)
    with sqlite3.connect(home / "state_5.sqlite") as database:
        database.execute("CREATE TABLE threads (id TEXT, model TEXT, reasoning_effort TEXT)")
        database.executemany("INSERT INTO threads VALUES (?, ?, ?)", [
            ("another-thread", "wrong-model", "low"), ("worker", "native-model", "high")])
    collector = status.Collector()
    observed = collector.collect().jobs[0]
    assert (observed.model, observed.effort) == ("native-model", "high")
    assert json.loads((job / "state.json").read_text())["model"] is None
    with sqlite3.connect(home / "state_5.sqlite") as database:
        database.execute("UPDATE threads SET model = ?, reasoning_effort = ? WHERE id = ?",
                         ("changed", "medium", "worker"))
    observed = collector.collect().jobs[0]
    assert (observed.model, observed.effort) == ("changed", "medium")


def test_a_large_context_is_marked_on_the_status_and_owner_lines_and_a_small_one_is_not(world):
    big = job_at(world, contextTokens=210_000)
    snapshot = status.Collector().collect()
    assert snapshot.jobs[0].context_tokens == 210_000
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))
    assert status_render.job_status(snapshot.jobs[0]).endswith(" ctx=210k")
    watch_line = status_render.job_status(snapshot.jobs[0], include_resources=False)
    assert watch_line.startswith("status:")
    assert all(field not in watch_line for field in ("memory=", "cpu=", "ctx="))
    assert "[memory=" in next(iter(status_render.owners(snapshot))) and "ctx=210k]" in next(
        iter(status_render.owners(snapshot)))
    core.save(big / "state.json", {**json.loads((big / "state.json").read_text()), "contextTokens": 90_000})
    small = status.Collector().collect()
    assert "ctx=" not in status_render.job_status(small.jobs[0])
    assert "ctx=" not in next(iter(status_render.owners(small)))
    core.save(big / "state.json", {**json.loads((big / "state.json").read_text()), "contextTokens": "many"})
    assert status.Collector().collect().jobs[0].context_tokens is None


def test_status_distinguishes_runner_from_native_observation(world):
    job = job_at(world, runnerPid=12)
    event(job, "thread_started")  # previous turn must not be mistaken for the new request
    event(job, "turn_started")
    collector = status.Collector()
    pending = collector.collect().jobs[0]
    assert pending.native_observation is None
    assert "no native event observed" in status_render.job_status(pending)
    event(job, "thread_started")
    ready = collector.collect().jobs[0]
    assert ready.native_observation == {"kind": "thread_started", "at": NOW}
    assert "native session initialized" in status_render.job_status(ready)
    event(job, "prompt_accepted")
    accepted = collector.collect()
    assert accepted.jobs[0].native_observation == {"kind": "prompt_accepted", "at": NOW}
    VALIDATE.validate(json.loads(json.dumps(accepted.to_dict())))


@pytest.mark.parametrize("backend", ["codex", "claude", "agy", "opencode"])
def test_status_displays_pending_compaction_switch_for_jobs_and_owners(world, backend):
    job_at(world, runnerPid=12, backend=backend, model="old", effort="low",
           pendingSwitch={"model": "new", "effort": "high"})
    snapshot = status.Collector().collect()
    job = snapshot.jobs[0]
    assert (job.pending_switch.model, job.pending_switch.effort) == ("new", "high")
    assert "compacting before switch to model=new, effort=high" in status_render.job_status(job)
    assert "pending_switches=a[model=new, effort=high]" in next(status_render.owners(snapshot))
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_compaction_completion_is_informational_not_a_worker_completion(world):
    job = job_at(world, runnerPid=12)
    event(job, "compact_started")
    event(job, "compacted")
    event(job, "turn_completed", status="completed", purpose="compact")

    snapshot = status.Collector().collect()
    compact_event = next(e for e in snapshot.events if e.kind == "compaction_turn_completed")
    assert not compact_event.informational and not compact_event.wakes
    assert snapshot.wake_events == () and snapshot.unacknowledged_completions == 0
    assert status_render.event(snapshot.jobs[0], compact_event) == (
        "a (Check status): compaction turn completed"
    )
    assert any(e.kind == "compacted" and e.informational for e in snapshot.events)

    event(job, "turn_started")
    event(job, "turn_completed", status="completed")
    completed = status.Collector().collect()
    assert completed.unacknowledged_completions == 1
    assert completed.wake_events


def test_schema_validates_produced_cli_snapshots_and_additive_fields(world, monkeypatch, capsys):
    job = job_at(world)
    event(job, "turn_completed", status="completed")
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "status", "--json"])
    cli.main()
    value = json.loads(capsys.readouterr().out)
    VALIDATE.validate(value)
    assert value["schema_version"] == 1
    assert value["wake_events"][0]["kind"] == "completion_batch"
    legacy = dict(value)
    legacy.pop("direct_messages")
    legacy["schema_minor"] = 2
    VALIDATE.validate(legacy)
    value["future"] = {"unrecognized": True}
    value["jobs"][0]["future"] = 1
    VALIDATE.validate(value)
    assert not (job.parent / "ack.json").exists()  # status never displays or acknowledges


@pytest.mark.parametrize(
    "mode,quiet,busy,steps,expected",
    [
        ("waiting_for_heavy", 9000, False, (61, 0, 5), "known"),
        ("paused", 9000, False, (61, 0, 5), "known"),
        ("retrying", 9000, True, (61, 0, 5), "known"),
        ("waiting_for_root", 9000, False, (61, 0, 5), "known"),
        ("blocked_on_question", 9000, False, (61, 0, 5), "known"),
        ("idle", 9000, False, None, "inactive"),
        ("running", 899, False, None, "ok"),
        ("running", 900, False, None, "stalled"),
        ("running", 900, True, None, "ok"),
        ("running", 2700, True, None, "stalled"),
        ("running", 100, False, (61, 0, 5), "slow"),
    ],
)
def test_stall_classification_table(mode, quiet, busy, steps, expected):
    a = status.assess(mode, "known reason", quiet, 900, busy, steps)
    assert a.state == expected and a.reason


def queue(monkeypatch, paused=False):
    request = HeavyRequest("q", "owner/a", "pytest", 1024, False, "queued", 100, None, True)
    monkeypatch.setattr(
        status,
        "collect_host",
        lambda *_: (
            HostPressure(None, None, None, None, (), "", "test host"),
            HeavyQueue((request,), paused, "review" if paused else None, 0, None),
            None,
        ),
    )


@pytest.mark.parametrize("paused,expected", [(False, "waiting_for_heavy"), (True, "paused")])
def test_queued_job_suppresses_old_slow_notice_at_snapshot_boundary(world, monkeypatch, paused, expected):
    job = job_at(world, runnerPid=12)
    event(job, "slow", recentSeconds=61, usualSeconds=0, message="model steps take 61s, usually 0s")
    queue(monkeypatch, paused)
    snapshot = status.Collector().collect()
    assert snapshot.jobs[0].state == expected
    assert snapshot.jobs[0].stall.state == "known"
    assert snapshot.jobs[0].last_message is None
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_question_retry_and_root_wait_are_known_states(world):
    job = job_at(world, runnerPid=12)
    event(job, "question", question="Proceed?")
    collector = status.Collector()
    assert collector.collect().jobs[0].state == "blocked_on_question"
    event(job, "question_answered")
    event(job, "root_wait")
    assert collector.collect().jobs[0].state == "waiting_for_root"
    core.save(job / "state.json", {"runnerPid": 12, "retry": {"attempt": 1, "maximum": 4}})
    assert collector.collect().jobs[0].state == "retrying"


def test_peer_round_trip_graph_previews_counts_and_never_wakes(world, monkeypatch, capsys):
    a = job_at(world)
    b = job_at(world, "owner/b")
    collector = status.Collector()
    for text in ("TO b: check the decoder", "TO b: ready → review"):
        core.log(a, "message", text=text)
        core.route_to_peers(a, text)
    core.log(b, "message", text="TO a: reviewed")
    core.route_to_peers(b, "TO a: reviewed")
    snapshot = collector.collect()
    graph = snapshot.peers
    assert graph.nodes == ("owner/a", "owner/b")
    assert [(e.source, e.target, e.count) for e in graph.edges] == [
        ("owner/a", "owner/b", 2),
        ("owner/b", "owner/a", 1),
    ]
    assert graph.recent_messages[1].size == len("ready → review".encode())
    assert len(list((b / "steer").glob("*.md"))) == 2
    rows = list(status_render.peers(snapshot, "owner/a"))
    assert "a (you)" in rows[0] and "2 queued" in rows[1]
    assert "URGENT: Please resume owner/b" in rows[2]
    fd = core.lock_runner(b)
    try:
        live = list(status_render.peers(collector.collect(), "owner/a"))
        assert "● working" in live[1] and "Please resume" not in "".join(live)
    finally:
        os.close(fd)
    assert not snapshot.wake_events
    assert all(not urgent(raw, True) for _, raw in event_lines(a))
    sleeps = []
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    watch.watch(["owner"], until_event=True, include_info=True)
    text = capsys.readouterr().out
    assert "a → b: check the decoder" in text and "b → a: reviewed" in text
    assert len(sleeps) == 4
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_text_status_keeps_peer_previews_opt_in_and_json_complete(world, monkeypatch, capsys):
    a = job_at(world)
    job_at(world, "owner/b")
    text = "TO b: inspect the worker result"
    core.log(a, "message", text=text)
    core.route_to_peers(a, text)

    monkeypatch.setattr(sys, "argv", ["agent-bridge", "status", "--no-quotas"])
    cli.main()
    default = capsys.readouterr().out
    assert "status:" in default and "inspect the worker result" not in default

    monkeypatch.setattr(sys, "argv", ["agent-bridge", "status", "--messages", "--no-quotas"])
    cli.main()
    assert "a → b: inspect the worker result" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["agent-bridge", "status", "--json", "--no-quotas"])
    cli.main()
    value = json.loads(capsys.readouterr().out)
    assert value["peers"]["recent_messages"][0]["preview"] == "inspect the worker result"


def test_peer_preview_secret_policy(world, monkeypatch):
    a = job_at(world)
    job_at(world, "owner/b")
    monkeypatch.setenv("SERVICE_TOKEN", "example-sensitive-value")
    for text in (
        "TOKEN=hidden",
        "example-sensitive-value",
        "Bearer hidden",
        "sk-example",
        "AKIA" + "IOSFODNN7EXAMPLE",
    ):
        core.route_to_peers(a, f"TO b: {text}")
    assert all(m.preview is None for m in status.Collector().collect().peers.recent_messages)
    assert peers.preview("ordinary\nmessage") == "ordinary message"


def test_direct_messages_show_delivered_directions_with_scrubbed_previews(world, monkeypatch):
    job = job_at(world)
    job_at(world, "owner/b")
    monkeypatch.setenv("SERVICE_TOKEN", "hidden-value")
    steer = "Review the selected run"
    path = core.make_steer(job, steer)
    core.log(job, "root_steer", level="info", file=path.name)

    queued = status.Collector().collect()
    assert queued.direct_messages == ()

    delivered = []
    assert core.poll_steers(job, lambda text: delivered.append(text))
    assert delivered == [steer]
    core.log(job, "message", text="The focused checks passed")
    worker_secret = "SERVICE_TOKEN=hidden-value"
    core.log(job, "message", text=worker_secret)
    answer = "SERVICE_TOKEN=hidden-value"
    core.log(
        job,
        "question_answered",
        requestId="question-1",
        **peers.message_fields(answer),
    )
    peer_text = "TO b: peer-only note"
    core.log(job, "message", text=peer_text)
    core.route_to_peers(job, peer_text)

    snapshot = status.Collector().collect()
    messages = snapshot.direct_messages
    root_steer = next(item for item in messages if item.kind == "steer")
    workers = [item for item in messages if item.kind == "message"]
    assert root_steer.direction == "root_to_worker"
    assert root_steer.source == "root/owner" and root_steer.target == "owner/a"
    assert root_steer.preview == steer and root_steer.size == len(steer.encode())
    assert len(workers) == 2 and all(item.direction == "worker_to_root" for item in workers)
    assert workers[0].source == "owner/a" and workers[0].target == "root/owner"
    assert workers[0].preview == "The focused checks passed"
    assert workers[1].preview is None and workers[1].size == len(worker_secret.encode())
    assert not any(item.kind == "question_answer" for item in messages)
    assert answer not in json.dumps([item.__dict__ for item in messages])
    secret_event = next(
        json.loads(line)
        for line in (job / "live.jsonl").read_text().splitlines()
        if json.loads(line).get("text") == worker_secret
    )
    assert secret_event["preview"] is None and secret_event["size"] == len(worker_secret.encode())
    assert worker_secret not in json.dumps([m.__dict__ for m in messages])
    assert "hidden-value" not in json.dumps([m.__dict__ for m in messages])
    assert snapshot.peers.recent_messages[0].preview == "peer-only note"
    assert (job / "steer/sent" / path.name).read_text().strip() == steer
    assert not (job.parent / "ack.json").exists()
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_direct_messages_are_bounded_to_recent_delivered_events(world):
    job = job_at(world)
    event(job, "message", at="2020-01-01T00:00:00Z", text="old")
    for index in range(105):
        core.log(job, "message", text=f"message {index}")
    snapshot = status.Collector().collect()
    assert len(snapshot.direct_messages) == 100
    assert snapshot.direct_messages[0].preview == "message 5"
    assert snapshot.direct_messages[-1].preview == "message 104"


def test_direct_messages_wait_for_confirmed_steer_and_keep_one_identity(world):
    job = job_at(world)
    text = "Continue after restart"
    path = core.make_steer(job, text)
    core.log(job, "root_steer", file=path.name)
    state = {"inflight": None}
    sent = []

    assert core.poll_steers(job, lambda body: sent.append(body), state=state, defer=True)
    assert status.Collector().collect().direct_messages == ()
    state = core.load_state(job)
    assert core.poll_steers(job, lambda body: sent.append(body), state=state, defer=True, redeliver=True)
    assert status.Collector().collect().direct_messages == ()
    core.confirm_steer(job, state)

    first = status.Collector().collect().direct_messages
    second = status.Collector().collect().direct_messages
    assert len(first) == len(second) == 1
    assert first[0].id == second[0].id
    assert first[0].direction == "root_to_worker" and first[0].preview == text
    assert len(sent) == 2 and all(item.endswith(text) for item in sent)


def test_direct_prompt_confirmation_time_keeps_long_turns_visible_and_bounded(world):
    job = job_at(world)
    start = "2026-10-24T00:00:00Z"
    event(job, "root_prompt", at=start, recorded_at=NOW, size=4, preview="work")
    event(job, "root_prompt", at=start, size=6, preview="legacy")
    event(job, "root_prompt", at=start, recorded_at="2026-10-25T00:00:00Z", size=3, preview="old")
    event(job, "root_prompt", at=start, recorded_at="2026-10-28T00:00:00Z", size=6, preview="future")
    event(job, "root_prompt", at=start, recorded_at="invalid", size=3, preview="bad")

    snapshot = status.Collector().collect()
    assert [(message.preview, message.at, message.recorded_at) for message in snapshot.direct_messages] == [
        ("work", start, NOW)
    ]
    assert snapshot.errors == ("owner/a: invalid event",)
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_scoped_status_filters_before_direct_message_limit(world, monkeypatch, capsys):
    own = job_at(world)
    other = job_at(world, "other/a")
    core.log(own, "message", text="owner message")
    for index in range(105):
        core.log(other, "message", text=f"unrelated {index}")
    monkeypatch.setattr(sys, "argv", ["agent-bridge", "status", "--json", "owner"])
    cli.main()
    value = json.loads(capsys.readouterr().out)
    assert [row["owner"] for row in value["jobs"]] == ["owner"]
    assert [row["preview"] for row in value["direct_messages"]] == ["owner message"]


def test_direct_steer_matches_when_fast_runner_logs_delivery_first(world):
    job = job_at(world)
    text = "Fast delivery"
    path = core.make_steer(job, text)
    sent = []
    assert core.poll_steers(job, lambda body: sent.append(body))
    core.log(job, "root_steer", file=path.name, **peers.message_fields(text))

    messages = status.Collector().collect().direct_messages
    assert sent == [text]
    assert len(messages) == 1
    assert messages[0].kind == "steer" and messages[0].preview == text


def test_legacy_peer_heuristic_matches_router_for_mixed_and_spaced_addresses(world):
    job = job_at(world)
    job_at(world, "owner/b")
    mixed = "TO root, b: shared update"
    core.log(job, "message", text=mixed)
    core.route_to_peers(job, mixed)
    event(job, "message", text=" TO b: not routed by the bridge")
    event(job, "message", text="TO b: legacy peer message")

    snapshot = status.Collector().collect()

    direct = snapshot.direct_messages
    assert len(direct) == 2
    assert any(message.preview == mixed for message in direct)
    assert any(
        message.preview is None
        and message.size == len(" TO b: not routed by the bridge".encode())
        for message in direct
    )
    assert [(message.source, message.target) for message in snapshot.peers.recent_messages] == [
        ("owner/a", "owner/b")
    ]


def test_direct_message_metadata_is_bounded_and_omits_secret_previews(monkeypatch):
    monkeypatch.setenv("SERVICE_TOKEN", "hidden-value")
    secret = peers.message_fields("SERVICE_TOKEN=hidden-value")
    aws_example = "AKIA" + "IOSFODNN7EXAMPLE"
    aws = peers.message_fields(aws_example)
    long = peers.message_fields("x" * (peers.MAX_PREVIEW_SCAN_BYTES + 1))
    assert secret == {"size": len("SERVICE_TOKEN=hidden-value"), "preview": None}
    assert aws == {"size": len(aws_example), "preview": None}
    assert long["size"] == peers.MAX_PREVIEW_SCAN_BYTES + 1 and long["preview"] is None


def test_legacy_direct_messages_keep_size_but_omit_unverifiable_previews(world):
    job = job_at(world)
    body = "Legacy worker message"
    event(job, "message", text=body)
    message = status.Collector().collect().direct_messages[0]
    assert message.preview is None
    assert message.size == len(body.encode("utf-8"))


def test_peer_window_and_bounded_messages(world):
    a = job_at(world)
    job_at(world, "owner/b")
    for i in range(105):
        event(a, "peer_sent", **peers.fields(a, "b", f"message {i}"))
    event(a, "peer_sent", **peers.fields(a, "b", "old"))
    lines = (a / "live.jsonl").read_text().splitlines()
    old = json.loads(lines[-1])
    old["at"] = "2020-01-01T00:00:00Z"
    (a / "live.jsonl").write_text("\n".join(lines[:-1] + [json.dumps(old)]) + "\n")
    graph = status.Collector().collect().peers
    assert len(graph.recent_messages) == 100 and graph.edges[0].count == 105


@pytest.mark.parametrize(
    "raw",
    [
        "null",
        "[]",
        "{broken",
        '{"runnerPid":true}',
        '{"title":5}',
        '{"retry":{"attempt":0,"maximum":4}}',
        '{"memoryMax":"NaN"}',
        '{"cpuQuota":"inf%"}',
        '{"retiredAt":"2026-01-01T00:00:00"}',
    ],
)
def test_hostile_state_is_rejected_without_echo(world, raw):
    job = job_at(world)
    (job / "state.json").write_text(raw)
    snapshot = status.Collector().collect()
    assert not snapshot.jobs and snapshot.errors == ("owner/a: invalid or unreadable state",)
    assert snapshot.unavailable_jobs == ("owner/a",)


def test_symlinks_malformed_events_and_ack_are_not_guessed(world, tmp_path):
    job = job_at(world)
    event(job, "message", at="2026-01-01T00:00:00", text="invalid time")
    event(job, "message", text={"invalid": "type"})
    event(job, "message", text="valid")
    (job / "live.jsonl").open("a").write('null\n{broken\n{"kind":"message"')
    snapshot = status.Collector().collect()
    assert snapshot.jobs[0].last_message == "valid"
    assert len(snapshot.errors) == 2
    assert snapshot.unavailable_jobs == ()
    (job.parent / "ack.json").write_text('{"version":1,"jobs":{"a":null}}')
    assert not status.Collector().collect().jobs
    assert status.Collector().collect().unavailable_jobs == ("owner/a",)
    (job.parent / "ack.json").unlink()
    outside = tmp_path / "outside.json"
    outside.write_text('{"title":"outside"}')
    (job / "state.json").unlink()
    (job / "state.json").symlink_to(outside)
    assert not status.Collector().collect().jobs
    (job / "state.json").unlink()
    core.save(job / "state.json", {})
    (job / "live.jsonl").unlink()
    (job / "live.jsonl").symlink_to(outside)
    assert not status.Collector().collect().jobs


def test_concurrent_atomic_states_partial_utf8_events_and_snapshot(world):
    job = job_at(world)
    ready = threading.Event()
    go = threading.Event()

    def writer():
        core.save(job / "state.json", {"backend": "codex", "model": "m"})
        with (job / "live.jsonl").open("ab", buffering=0) as stream:
            raw = (
                json.dumps({"kind": "message", "at": NOW, "text": "ready → review"}, ensure_ascii=False)
                + "\n"
            ).encode()
            stream.write(raw[:-2])
            ready.set()
            go.wait(5)
            stream.write(raw[-2:])
        for i in range(25):
            core.save(job / "state.json", {"backend": "codex", "title": str(i)})
            event(job, "message", text=str(i))

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        assert ready.wait(5)
        collector = status.Collector()
        first = collector.collect()
        assert first.jobs[0].message_count == 0
        go.set()
        for _ in range(25):
            VALIDATE.validate(json.loads(json.dumps(collector.collect().to_dict())))
        thread.join(5)
        assert not thread.is_alive()
        final = collector.collect()
        assert final.jobs[0].message_count == 26
        assert final.jobs[0].last_message == "24"
    finally:
        go.set()
        thread.join(5)


def test_oom_deltas_are_on_the_job_only_with_unique_scope(world, monkeypatch, tmp_path):
    first_job = job_at(world, runnerPid=12)
    owner_binding.record(first_job.parent, {"backend": "codex", "session_id": "current"})
    scope = tmp_path / "codex.slice/job.scope"
    scope.mkdir(parents=True)
    (scope / "memory.current").write_text("100")
    (scope / "memory.events").write_text("oom_kill 2\n")
    monkeypatch.setattr(status, "tree_cpu", lambda _: (1.0, {12}))
    monkeypatch.setattr(status, "socket_bytes", lambda _: {})
    monkeypatch.setattr(status.status_resources, "scopes", lambda _: {scope})
    collector = status.Collector()
    first = collector.collect().jobs[0]
    assert first.oom_kill == 2 and first.oom_kill_delta is None
    (scope / "memory.events").write_text("oom_kill 3\n")
    snapshot = collector.collect()
    assert snapshot.jobs[0].oom_kill_delta == 1
    assert snapshot.pressure.groups[-1].attributed_job == "owner/a"
    job_at(world, "other/b", runnerPid=13)
    shared = collector.collect()
    assert all(j.oom_kill_delta is None for j in shared.jobs)
    assert {j.id: j.oom_kill for j in shared.jobs} == {"owner/a": 3, "other/b": None}
    assert not any(g.attributed_job for g in shared.pressure.groups)
    (scope / "memory.events").write_text("oom_kill 4\n")
    filtered = collector.collect(root_session=("codex", "current"))
    assert [j.id for j in filtered.jobs] == ["owner/a"]
    assert filtered.jobs[0].oom_kill == 3 and filtered.jobs[0].oom_kill_delta is None
    assert not any(g.attributed_job for g in filtered.pressure.groups)


def test_renderer_parity_and_ack_semantics(world):
    job = job_at(world, model="gpt-6-sol")
    event(job, "message", text="report")
    event(job, "turn_completed", status="completed")
    collector = status.Collector()
    snapshot = collector.collect(storage=True)
    j = snapshot.jobs[0]
    assert list(status_render.peers(snapshot)) == ["a  ✓ finished · 0s ago  codex  gpt-6-sol  Check status"]
    completion = next(e for e in snapshot.events if e.kind == "turn_completed")
    assert status_render.event(j, completion) == "a (Check status): turn_completed completed"
    assert "jobs=1 running=0 unanswered_urgent=0 size=" in next(status_render.owners(snapshot))
    displayed(job, completion.offset)
    assert collector.collect().wake_events
    acknowledge(job)
    assert not collector.collect().wake_events


def test_quota_decoder_parity_freshness_and_hostile_input():
    now = datetime.fromisoformat(NOW).timestamp()
    data = {"schema_version": 1, "command": "list", "active_account_key": "synthetic-key", "accounts": [
        {"number": 3, "account_key": "synthetic-key", "active": True, "plan": "New Plan", "usage": {
            "source": "cache", "updated_at": None,
            "primary": {"used_percent": 38, "window_minutes": 240, "resets_at": None},
            "refresh": {"requested": False, "status": "not_requested"}}}]}
    q = codex.decode(data, now)[0]
    assert [(w.label, w.remaining_percent) for w in q.windows] == [("4h", 62)]
    assert q.freshness == "unknown" and "@" not in str(q) and q.plan == "New Plan"
    data = {
        "account": "a1",
        "at": NOW,
        "rows": [
            {
                "group": "Gemini Models",
                "limit": "Five Hour Limit Remaining",
                "remaining": 42,
                "resets": "2099-01-01T00:00:00Z",
            }
        ],
    }
    assert agy_quota(data, now).freshness == "fresh"
    assert agy_quota(data, now + 600).freshness == "fresh"
    assert agy_quota(data, now + 601).freshness == "stale"
    with pytest.raises(ValueError):
        agy_quota({**data, "rows": [{**data["rows"][0], "remaining": True}]}, now)


def test_elapsed_quota_window_is_nullable_in_schema_and_unknown_in_text(world, monkeypatch):
    q = Quota("claude", "01", None, True,
              (QuotaWindow("h", None, "", "five hour", NOW), QuotaWindow("w", 0, "", "weekly", None)),
              None, NOW, 0, "stale")
    monkeypatch.setattr(status, "quotas", lambda *_: (q,))
    snapshot = status.Collector().collect()
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))
    lines = list(status_render.quota(snapshot))
    assert "\tunknown\t" in lines[0] and "\t0%\t" in lines[1]


def test_worker_snapshot_cannot_read_another_owner(world, monkeypatch):
    job_at(world)
    job_at(world, "other/hidden")
    monkeypatch.setenv(core.WORKER_FLAG, "1")
    monkeypatch.setenv("AGENT_BRIDGE_JOB", "owner/a")
    assert [j.id for j in status.Collector().collect().jobs] == ["owner/a"]


def test_oom_history_survives_new_readers_filters_and_runner_exit(world, monkeypatch, tmp_path):
    job = job_at(world, runnerPid=12)
    scope = tmp_path / "job.scope"
    scope.mkdir()
    (scope / "memory.current").write_text("100")
    (scope / "memory.events").write_text("oom_kill 0\n")
    monkeypatch.setattr(status, "tree_cpu", lambda _: (1.0, {12}))
    monkeypatch.setattr(status, "socket_bytes", lambda _: {})
    monkeypatch.setattr(status.status_resources, "scopes", lambda _: {scope})
    status.Collector().collect(["owner"])
    (scope / "memory.events").write_text("oom_kill 1\n")
    assert status.Collector().collect(["owner"]).jobs[0].oom_kill_delta == 1
    status.Collector().collect(["another-owner"])
    core.save(job / "state.json", {})
    after = status.Collector().collect().jobs[0]
    assert not after.running and after.oom_kill == 1 and after.oom_kill_delta is None


def test_malformed_observation_journal_is_rejected_without_overwrite(world):
    job_at(world)
    folder = world.parent / "status"
    folder.mkdir(mode=0o700)
    path = folder / "oom.json"
    value = '{"schema_version":1,"groups":{"bad":{"job":null,"total":true}}}'
    path.write_text(value)
    snapshot = status.Collector().collect()
    assert snapshot.errors == ("OOM observations unavailable",)
    assert snapshot.jobs[0].oom_kill is None and path.read_text() == value


def test_unreadable_heavy_state_cannot_be_misclassified_as_stalled(world):
    job = job_at(world, runnerPid=12)
    event(job, "turn_started", at="2020-01-01T00:00:00Z")
    folder = heavy.prepare()
    (folder / "pause.json").write_text("null")
    snapshot = status.Collector().collect()
    assert snapshot.heavy.error
    assert snapshot.jobs[0].stall.state == "unknown"


def test_retention_snapshot_only_claims_verified_expired_inactive_data(world):
    dates = {"retiredAt": "2020-01-01T00:00:00Z", "purgeAfter": "2020-01-15T00:00:00Z"}
    job_at(world, **dates)
    dirty = job_at(world, "owner/dirty", **dates)
    (dirty / "out/wt").mkdir(parents=True)
    (dirty / "out/wt/.git").write_text("gitdir: missing")
    job_at(world, "owner/live", runnerPid=12, **dates)
    job_at(world, "owner/future", retiredAt=NOW, purgeAfter="2030-01-01T00:00:00Z")
    collector = status.Collector()
    assert collector.collect().retention.eligible is None
    snapshot = collector.collect(storage=True)
    assert snapshot.retention.retired == 4 and snapshot.retention.expired == 3
    assert snapshot.retention.eligible == 1 and snapshot.retention.dirty == 1
    assert [i.name for i in snapshot.retention.items if i.kind == "job"] == ["a"]
    VALIDATE.validate(json.loads(json.dumps(snapshot.to_dict())))


def test_schema_and_model_fields_stay_in_step():
    from dataclasses import fields, is_dataclass

    for name, kind in vars(status_model).items():
        if isinstance(kind, type) and is_dataclass(kind):
            assert {f.name for f in fields(kind)} == set(SCHEMA["$defs"][name]["properties"])


def test_storage_scan_racing_file_deletion_is_unknown_not_a_failed_snapshot(world, monkeypatch):
    job_at(world)

    def vanished(_):
        raise FileNotFoundError("file removed during scan")

    monkeypatch.setattr(status, "tree_size", vanished)
    snapshot = status.Collector().collect(storage=True)
    assert snapshot.jobs and snapshot.owners[0].size_bytes is None
    assert "owner: storage size unavailable" in snapshot.errors
