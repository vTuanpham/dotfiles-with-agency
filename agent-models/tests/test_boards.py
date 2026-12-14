import copy
import json
from pathlib import Path

import pytest

from agent_models import artificial, boards, coverage

DATA = json.loads((Path(__file__).with_name("fixtures") / "boards.json").read_text())


def test_vals_full_export_preserves_component_harness_controls_and_nulls():
    rows, published, version = boards.vals_decode(DATA["vals"])
    assert published == "2026-10-29" and version == "2.2"
    assert len(rows) == 18 and any(r.harness == "OpenHands" for r in rows)
    assert any(r.effort == "max" for r in rows)
    assert all(r.cost_basis == "USD/test" for r in rows)
    assert len({r.configuration for r in rows}) > 1


def test_swe_export_preserves_scaffold_version_and_subset():
    rows = boards.swe_decode(DATA["swe"])
    assert len(rows) == 2 and rows[0].harness == "mini-SWE-agent"
    assert rows[0].harness_version == "2.0.0a0" and rows[0].configuration == "Multilingual"
    assert rows[0].score == 72.7 and rows[0].cost == pytest.approx(0.3518355868)


def test_osworld_full_export_keeps_steps_subset_tool_mode_and_agent():
    data = copy.deepcopy(DATA["osworld"])
    data["results"][0]["reasoning"] = "future-mode"
    assert boards.osworld_decode(data)[0].effort == "future-mode"
    rows = boards.osworld_decode(DATA["osworld"])
    assert len(rows) == 10 and {r.effort for r in rows} >= {"low", "medium", "max"}
    agent = next(r for r in rows if r.label.startswith("Darwinx"))
    assert agent.model == "anthropic/claude-opus-4-8" and agent.harness.startswith("Darwinx")
    assert agent.effort is None  # "max (thinking disabled)" is not native max evidence.
    assert '"stepBudget": 450' in agent.configuration
    assert {r.metric for r in rows} == {"binaryAccuracy", "partialScore"}


def test_bfcl_preserves_fc_scaffold_and_benchmark_cost_response_time_units():
    rows = boards.bfcl_decode(DATA["bfcl"])
    assert len(rows) == 2 and rows[0].harness == "BFCL native function calling"
    assert rows[0].score == 77.47 and rows[0].effort is None
    assert rows[0].cost_basis == "USD/benchmark" and rows[0].time_basis == "response"


def test_livecodebench_keeps_question_dates_without_guessing_run_dates():
    rows = boards.lcb_decode(DATA["lcb"])
    assert sum(r.tasks for r in rows) == 4
    assert all(r.date is None and r.configuration.startswith("question date ") for r in rows)
    assert all(r.score is None and "contamination risk" in r.caveat for r in rows)
    data = copy.deepcopy(DATA["lcb"])
    for model in data["models"]:
        model["release_date"] = 0  # An explicitly earlier cutoff permits these test cohorts.
    assert all(r.score is not None for r in boards.lcb_decode(data))


@pytest.mark.parametrize("name,decoder,mutate", [
    ("vals", boards.vals_decode, lambda d: d["tasks"]["overall"][next(iter(d["tasks"]["overall"]))]
     .update(accuracy="90")),
    ("swe", boards.swe_decode, lambda d: d["leaderboards"][0]["results"][0].update(resolved=float("nan"))),
    ("osworld", boards.osworld_decode, lambda d: d["results"][0].update(binaryAccuracy=True)),
    ("lcb", boards.lcb_decode, lambda d: d["performances"][0].update({"pass@1": -1})),
])
def test_structured_boards_reject_coercion_nonfinite_and_invalid_scores(name, decoder, mutate):
    data = copy.deepcopy(DATA[name])
    mutate(data)
    with pytest.raises(ValueError):
        decoder(data)


def aa_record(name, slug):
    return {"id": slug, "slug": slug, "name": name, "release_date": "2026-09-23",
            "model_creator": {"id": "anthropic", "name": "Anthropic", "slug": "anthropic"},
            "evaluations": {"artificial_analysis_intelligence_index": 58.4},
            "pricing": {"price_1m_input_tokens": 5, "price_1m_output_tokens": 25},
            "median_output_tokens_per_second": 100, "median_time_to_first_token_seconds": 1}


def test_aa_native_effort_comes_from_name_not_unsuffixed_slug():
    data = {"status": 200, "data": [
        aa_record("Claude Opus 5.5 (Max)", "claude-opus-5-5"),
        aa_record("Claude Opus 5.5 (Xhigh, Default Fallback)", "claude-opus-5-5-xhigh"),
        aa_record("Claude Opus 5.5", "claude-opus-5-5-unknown")]}
    rows = artificial.decode(data)
    assert [r["effort"] for r in rows] == ["max", "xhigh", None]
    assert rows[1]["configuration"] == "Default Fallback"
    assert coverage.matches({"model": "claude-opus-5-5"}, rows[1]["model"])
    assert rows[0]["score"] == 58.4 and all(r["cost"] is None for r in rows)
    future = aa_record("Example (Future-2)", "example")
    cached = {"raw": {"status": 200, "data": [future]}, "measurements": [
        {**artificial.decode({"status": 200, "data": [future]})[0], "effort": None}]}
    recovered = artificial.with_observations(cached)["measurements"][0]
    assert recovered["effort"] == "future-2"
    assert coverage.supported({"efforts": ["future-2"]}, recovered["model"]) is True
    assert coverage.supported({"efforts": ["other"]}, recovered["model"]) is False
    assert coverage.supported({"model": "example", "efforts": None}, recovered["model"]) is False
    data["data"].append(copy.deepcopy(data["data"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        artificial.decode(data)


def test_legacy_aa_speed_keeps_metric_workload_and_unknown_provider_without_inventing_task_time():
    raw = {"status": 200, "prompt_options": {"prompt_length": 1000, "parallel_queries": 1},
           "data": [aa_record("Claude Opus 5.5 (Max)", "claude-opus-5-5")]}
    rows = artificial.decode(raw)
    speed = rows[0]["speed"]
    assert speed["output_tokens_per_second"] == 100
    assert speed["time_to_first_token_seconds"] == 1
    assert speed["provider"] is None and "legacy" in speed["methodology_version"]
    assert speed["workload"] == {"prompt_length": 1000, "parallel_queries": 1}
    assert rows[0]["seconds"] is None and rows[0]["effort"] == "max"
    cached = {"raw": raw, "measurements": [{k: v for k, v in r.items() if k != "speed"} for r in rows]}
    before = copy.deepcopy(cached)
    assert artificial.with_observations(cached)["measurements"][0]["speed"] == speed
    recovered = artificial.with_observations(cached)["measurements"][0]
    assert recovered["model_metadata"]["release_date"] == "2026-09-23"
    assert rows[0]["date"] is None  # Model release is not the benchmark run date.
    assert cached == before
    raw["data"][0].update(median_output_tokens_per_second=None, median_time_to_first_token_seconds=None)
    unknown = artificial.decode(raw)[0]
    assert unknown["speed"]["output_tokens_per_second"] is None and unknown["seconds"] is None


@pytest.mark.parametrize("value", [True, -1, "100", float("nan")])
def test_legacy_speed_rejects_non_numeric_or_invalid_values(value):
    row = aa_record("Example (High)", "example")
    row["median_output_tokens_per_second"] = value
    with pytest.raises(ValueError):
        artificial.decode({"status": 200, "data": [row]})


@pytest.mark.parametrize("corrupt", ["duplicate", "status"])
def test_cached_legacy_speed_uses_the_same_identity_and_status_validation(corrupt):
    raw = {"status": 200, "data": [aa_record("Example (High)", "example")]}
    source = {"raw": raw, "measurements": artificial.decode(raw)}
    if corrupt == "duplicate":
        raw["data"].append(copy.deepcopy(raw["data"][0]))
    else:
        raw["status"] = 200.0
    with pytest.raises(ValueError):
        artificial.with_observations(source)


def free_record(name, slug, index=58.4):
    return {"id": slug, "slug": slug, "name": name, "release_date": "2026-09-23",
            "model_creator": {"id": "anthropic", "name": "Anthropic"},
            "evaluations": {"artificial_analysis_intelligence_index": index,
                            "artificial_analysis_coding_index": None},
            "pricing": {"price_1m_input_tokens": 5, "price_1m_output_tokens": 25},
            "performance": {"median_output_tokens_per_second": 100, "median_time_to_first_token_seconds": 1}}


def test_free_endpoint_shape_nests_speed_skips_unmeasured_indexes_and_names_the_prompt_default():
    raw = {"tier": "free", "intelligence_index_version": 5,
           "data": [free_record("Claude Opus 5.5 (Max)", "claude-opus-5-5"),
                    free_record("Unmeasured (High)", "unmeasured", index=None)]}
    rows = artificial.decode(raw)
    assert len(rows) == 1 and rows[0]["effort"] == "max"  # null is no result; the creator needs no slug
    speed = rows[0]["speed"]
    assert speed["output_tokens_per_second"] == 100
    assert speed["time_to_first_token_seconds"] == 1
    assert "long" in speed["workload"]["prompt_length"]
    assert rows[0]["model_metadata"]["release_date"] == "2026-09-23"
    with pytest.raises(ValueError):
        artificial.decode({"data": raw["data"]})  # neither a tier nor a legacy status


def test_current_aa_cost_and_speed_follow_the_free_schema_without_inventing_task_duration():
    row = free_record("Example (High)", "example")
    row.update(model_creator=None, performance_v3={
        "mean_output_tokens_per_second": 50.81, "mean_time_to_first_token_seconds": 26.29,
        "mean_time_to_first_answer_token_seconds": 40},
        artificial_analysis_intelligence_index_cost={
            "total_cost": 1500, "cost_per_task": {"total_cost": 0.591}})
    raw = {"tier": "free", "data": [row]}
    fact, = artificial.decode(raw)
    assert fact["cost"] == 0.591 and fact["cost_basis"] == "USD/index task"
    assert fact["cost_kind"] == "published" and fact["seconds"] is None
    assert fact["speed"]["output_tokens_per_second"] == 50.81
    assert fact["speed"]["time_to_first_token_seconds"] == 26.29
    assert fact["speed"]["time_to_first_answer_token_seconds"] == 40
    assert fact["speed"]["methodology_version"] == "v3"
    cached = {"raw": raw, "measurements": [{**fact, "cost": None, "speed": None}]}
    before = copy.deepcopy(cached)
    assert artificial.with_observations(cached)["measurements"] == [fact]
    assert cached == before


def test_current_nulls_do_not_fall_back_to_legacy_speed_or_token_prices():
    row = free_record("Example (High)", "example")
    row.update(performance_v3=None, artificial_analysis_intelligence_index_cost={
        "total_cost": 1500, "cost_per_task": None})
    fact, = artificial.decode({"tier": "free", "data": [row]})
    assert fact["cost"] is None and fact["cost_basis"] is None
    assert fact["speed"]["output_tokens_per_second"] is None and fact["seconds"] is None
    row["artificial_analysis_intelligence_index_cost"] = None
    assert artificial.decode({"tier": "free", "data": [row]})[0]["cost"] is None


@pytest.mark.parametrize("value", [True, -1, "100", float("nan")])
@pytest.mark.parametrize("field", ["cost", "speed"])
def test_current_aa_observations_reject_invalid_numbers(value, field):
    row = free_record("Example (High)", "example")
    if field == "cost":
        row["artificial_analysis_intelligence_index_cost"] = {
            "total_cost": 1, "cost_per_task": {"total_cost": value}}
    else:
        row["performance_v3"] = {"mean_output_tokens_per_second": value,
                                 "mean_time_to_first_token_seconds": None,
                                 "mean_time_to_first_answer_token_seconds": None}
    with pytest.raises(ValueError):
        artificial.decode({"tier": "free", "data": [row]})


def test_current_aa_rejects_truncated_v3_and_null_nonnullable_costs():
    row = free_record("Example (High)", "example")
    row["performance_v3"] = {"mean_output_tokens_per_second": 100}
    with pytest.raises(KeyError):
        artificial.decode({"tier": "free", "data": [row]})
    row["performance_v3"] = None
    row["artificial_analysis_intelligence_index_cost"] = {"total_cost": None, "cost_per_task": None}
    with pytest.raises(ValueError, match="total cost"):
        artificial.decode({"tier": "free", "data": [row]})
    row["artificial_analysis_intelligence_index_cost"] = {
        "total_cost": 1, "cost_per_task": {"total_cost": None}}
    with pytest.raises(ValueError, match="per-task cost"):
        artificial.decode({"tier": "free", "data": [row]})


@pytest.mark.parametrize("change", [{"page": True}, {"page": 2}, {"page_size": 0},
                                   {"total_pages": -1}, {"has_more": "false"}, {"has_more": True}])
def test_aa_load_rejects_invalid_or_incomplete_pagination(monkeypatch, change):
    page = {"tier": "free", "pagination": {
        "page": 1, "page_size": 200, "total_pages": 1, "has_more": False} | change,
        "data": [free_record("Example (High)", "example")]}
    monkeypatch.setenv(artificial.KEY, "fake-sensitive-value")
    monkeypatch.setattr(artificial.benchmarks, "fetch_bytes", lambda *a: json.dumps(page).encode())
    with pytest.raises(ValueError, match="request or schema failed"):
        artificial.load()


def test_aa_load_reads_every_page_of_the_free_endpoint_without_leaking_the_key(monkeypatch):
    pages = {artificial.API: {"tier": "free", "intelligence_index_version": 5,
                              "pagination": {"page": 1, "page_size": 200, "total_pages": 2, "has_more": True},
                              "data": [free_record("Alpha (High)", "alpha")]},
             artificial.API + "?page=2": {"tier": "free", "intelligence_index_version": 5,
                                          "pagination": {"page": 2, "page_size": 200,
                                                         "total_pages": 2, "has_more": False},
                                          "data": [free_record("Beta (High)", "beta", index=40)]}}
    seen = []

    def fetch(url, headers=None):
        seen.append((url, headers))
        return json.dumps(pages[url]).encode()

    monkeypatch.setenv(artificial.KEY, "fake-sensitive-value")
    monkeypatch.setattr(artificial.benchmarks, "fetch_bytes", fetch)
    source = artificial.load()
    assert [url for url, _ in seen] == [artificial.API, artificial.API + "?page=2"]
    assert all(headers == {"x-api-key": "fake-sensitive-value"} for _, headers in seen)
    assert [row["score"] for row in source["measurements"]] == [58.4, 40]
    assert source["coverage"]["captured_rows"] == 2 and "version 5" in source["metadata"][0]
    assert "fake-sensitive-value" not in json.dumps(source)
