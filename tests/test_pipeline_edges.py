from typing import Any
from unittest.mock import patch

import pytest

from parser_agent.contracts import Observation, ParserBaseline, PipelineStage, RecordField
from parser_agent.parsing.pipeline import (
    assign_field,
    decode_labeled_value,
    delimited_params,
    evaluate_candidate,
    evaluate_observations,
    execute_pipeline,
    labeled_value_start,
    parse_cef,
    parse_cef_extension,
    parse_cef_extension_details,
    parse_csv,
    parse_kv,
    positional_key,
    probe_format,
    read_delimited_cells,
    read_delimited_row,
    source_value,
    try_parse,
)
from parser_agent.provenance import relative_span


def error_text(value: str | None) -> str:
    assert value is not None
    return value


def test_cef_header_extension_errors_and_wrapper() -> None:
    assert parse_cef_extension("a=1") == {"a": "1"}
    assert parse_cef_extension_details("a=1")[0] == {"a": "1"}
    assert parse_cef_extension_details('a="quoted value"')[0] == {"a": "quoted value"}
    with pytest.raises(ValueError, match="invalid_extension_key_at"):
        parse_cef_extension_details("broken")
    with pytest.raises(ValueError, match="duplicate_extension_key"):
        parse_cef_extension_details("a=1 a=2")
    with pytest.raises(ValueError, match="unterminated_quoted_value"):
        parse_cef_extension_details('a="broken')
    with pytest.raises(ValueError, match="invalid_character_after_quoted_value"):
        parse_cef_extension_details('a="value"x')
    assert parse_cef("invalid")["error"].startswith("invalid_cef_prefix")
    assert "invalid_cef_header" in parse_cef("CEF:0|V")["error"]
    assert "invalid_cef_version" in parse_cef("CEF:|V|P|1|E|N|4|a=1")["error"]
    assert "invalid_cef_extension" in parse_cef("CEF:0|V|P|1|E|N|4|broken")["error"]
    assert "cef_field_collision" in parse_cef("CEF:0|V|P|1|E|N|4|cef_version=1")["error"]


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"unknown": 1}, "unsupported_params"),
        ({"delimiter": "::"}, "invalid_param:delimiter"),
        ({"quotechar": "::"}, "invalid_param:quotechar"),
        ({"label_separator": ""}, "invalid_param:label_separator"),
        ({"positional_prefix": 1}, "invalid_param:positional_prefix"),
        ({"doublequote": 1}, "invalid_param:doublequote"),
        ({"expected_columns": 0}, "invalid_param:expected_columns"),
        ({"duplicate_policy": "invalid"}, "invalid_param:duplicate_policy"),
        ({"positional_names": []}, "invalid_param:positional_names"),
        ({"positional_names": {"0": "field"}}, "invalid_param:positional_names"),
        ({"positional_names": {"1": ""}}, "invalid_param:positional_names"),
        ({"field_names": [""]}, "invalid_param:field_names"),
    ],
)
def test_delimited_params_rejects_invalid_values(params: dict[str, Any], expected: str) -> None:
    allowed = set(params) - {"unknown"}
    assert error_text(delimited_params(params, allowed)).startswith(expected)


def test_delimited_row_cells_and_labeled_value_guards() -> None:
    with (
        patch("parser_agent.parsing.pipeline.csv.reader", return_value=[[], []]),
        pytest.raises(ValueError, match="expected_one_record"),
    ):
        read_delimited_row("a", ",", {})
    with (
        patch("parser_agent.parsing.pipeline.read_delimited_row", return_value=["a", "b"]),
        pytest.raises(ValueError, match="span_cell_count_mismatch"),
    ):
        read_delimited_cells("a", ",", {})
    with pytest.raises(ValueError, match="span_label_not_found"):
        labeled_value_start("a=1", 0, 3, ":", "\\")
    with (
        patch("parser_agent.parsing.pipeline.read_delimited_row", return_value=["a", "b"]),
        pytest.raises(ValueError, match="quoted_labeled_value_must_contain_one_field"),
    ):
        decode_labeled_value('"a"', ",", {})
    assert decode_labeled_value("plain", ",", {}) == "plain"
    assert positional_key({"positional_names": {"1": "id"}}, 1) == "id"
    assert positional_key({"field_names": ["id"]}, 1) == "id"
    assert positional_key({}, 2) == "column_2"
    fields: dict[str, str] = {}
    assert assign_field(fields, "a", "1", "error") is None
    assert error_text(assign_field(fields, "a", "2", "error")).startswith("duplicate_field")
    assert assign_field(fields, "a", "2", "last") is None
    assert fields["a"] == "2"


def test_csv_errors_duplicates_and_spans() -> None:
    assert parse_csv("", {})["error"] == "empty_csv_record"
    assert parse_csv("a,b", {"expected_columns": 1})["error"].startswith("unexpected_columns")
    assert parse_csv("a,b", {"field_names": ["a"]})["error"].startswith("field_names_mismatch")
    assert parse_csv("a,b", {"allow_positionals": False, "label_separator": ":"})["error"].startswith(
        "missing_csv_label"
    )
    assert parse_csv("=value", {"allow_empty_keys": False, "label_separator": "="})["error"].startswith("empty_csv_key")
    assert parse_csv("key=", {"allow_empty_fields": False, "label_separator": "="})["error"].startswith(
        "empty_csv_field"
    )
    assert parse_csv("a=1,a=2", {"label_separator": "="})["error"].startswith("duplicate_field")
    assert parse_csv("a=1,a=2", {"duplicate_policy": "last", "label_separator": "="})["fields"] == {"a": "2"}
    assert parse_csv('"broken', {})["error"].startswith("invalid_csv")
    assert parse_csv('a="broken"x', {"label_separator": "="})["error"].startswith("invalid_quoted_value")


def test_kv_errors_duplicates_and_spans() -> None:
    assert parse_kv("", {})["error"] == "empty_kv_record"
    assert parse_kv("a=1,b=2", {"expected_pairs": 1})["error"].startswith("unexpected_pairs")
    assert parse_kv("plain", {})["error"].startswith("missing_kv_separator")
    assert parse_kv("=1", {})["error"].startswith("empty_kv_key")
    assert parse_kv("a=", {"allow_empty_values": False})["error"].startswith("empty_kv_value")
    assert parse_kv("a=1,a=2", {})["error"].startswith("duplicate_field")
    assert parse_kv("a=1,a=2", {"duplicate_policy": "last"})["fields"] == {"a": "2"}
    assert parse_kv('a="broken', {})["error"].startswith("invalid_quoted_value")
    assert parse_kv('a="broken"x', {})["error"].startswith("invalid_quoted_value")


def test_try_parse_grok_params_and_unsupported_codec() -> None:
    assert "input_too_large" in try_parse("kv", "A" * 1_000_001)["error"]
    assert "invalid_grok_params" in try_parse("grok", "x", {})["error"]
    assert "invalid_grok_params" in try_parse("grok", "x", {"pattern": 1, "patterns": {}})["error"]
    assert "unsupported_params" in try_parse("cef", "CEF:0|V|P|1|E|N|4|a=1", {"x": 1})["error"]
    assert "unsupported_codec" in try_parse("unknown", "x")["error"]


def test_source_value_all_error_paths() -> None:
    stages = [
        PipelineStage(name="first", codec="kv", source="raw"),
        PipelineStage(name="second", codec="kv", source="stages.first.fields.a"),
    ]
    assert source_value(stages, 0, "a=1", {}) == ("a=1", None)
    assert source_value(stages, 1, "a=1", {"a": "1"}) == ("1", None)
    assert "invalid_source" in error_text(
        source_value([PipelineStage(name="x", codec="kv", source="other")], 0, "raw", {})[1]
    )
    wrong = [stages[0], PipelineStage(name="second", codec="kv", source="other")]
    assert "invalid_source:other" in error_text(source_value(wrong, 1, "a=1", {})[1])
    empty = [stages[0], PipelineStage(name="second", codec="kv", source="stages.first.fields.")]
    assert "invalid_source_field" in error_text(source_value(empty, 1, "a=1", {})[1])
    dotted = [stages[0], PipelineStage(name="second", codec="kv", source="stages.first.fields.a.b")]
    assert "invalid_source_field" in error_text(source_value(dotted, 1, "a=1", {})[1])
    assert "missing_source_field" in error_text(source_value(stages, 1, "a=1", {})[1])


def test_execute_pipeline_limits_names_and_failures() -> None:
    assert (
        "too_many_stages"
        in execute_pipeline([PipelineStage(name=f"s{index}", codec="kv", source="raw") for index in range(9)], "a=1")[
            "error"
        ]
    )
    assert "input_too_large" in execute_pipeline([], "A" * 1_000_001)["error"]
    assert "invalid_arguments" in execute_pipeline([], "a=1")["error"]
    stages = [
        PipelineStage(name="same", codec="kv", source="raw"),
        PipelineStage(name="same", codec="kv", source="stages.same.fields.a"),
    ]
    assert "duplicate_stage_name" in execute_pipeline(stages, "a=1")["error"]
    invalid = [PipelineStage(name="first", codec="kv", source="other")]
    assert "invalid_source" in execute_pipeline(invalid, "a=1")["error"]
    failed = [PipelineStage(name="first", codec="kv", source="raw")]
    assert execute_pipeline(failed, "missing")["ok"] is False


def test_execute_pipeline_collision_missing_span_and_residual_guards() -> None:
    stages = [
        PipelineStage(name="first", codec="kv", source="raw"),
        PipelineStage(name="second", codec="kv", source="stages.first.fields.a"),
    ]
    with patch("parser_agent.parsing.pipeline.absolute_spans", return_value=[]):
        result = execute_pipeline(stages, "a=1")
        assert "missing_source_span" in result["error"]
    with patch(
        "parser_agent.parsing.pipeline.try_parse",
        side_effect=[
            {
                "ok": True,
                "fields": {"a": "1", "other": "x"},
                "spans": [relative_span("a", "a=1", 2, 3, "first")],
                "residual": "",
                "error": None,
            },
            {"ok": True, "fields": {"a": "2", "other": "y"}, "spans": [], "residual": "", "error": None},
        ],
    ):
        result = execute_pipeline(stages, "a=1")
        assert "stage_field_collision" in result["error"]
    with patch(
        "parser_agent.parsing.pipeline.try_parse",
        return_value={"ok": True, "fields": {"a": "1"}, "spans": [], "residual": "rest", "error": None},
    ):
        result = execute_pipeline([stages[0]], "a=1")
        assert result["error"] == "nonempty_stage_residual"


def test_pipeline_evaluate_baseline_and_probe_paths() -> None:
    stage = PipelineStage(name="kv", codec="kv", source="raw")
    schema = [RecordField(name="a", category="dynamic", type="string", required=True, source="$.a")]
    evaluated = evaluate_observations([stage], schema, [Observation(raw="a=1", expected={"a": "2"})])
    assert "capture_mismatch:a" in evaluated["results"][0]["issues"][0]
    baseline = ParserBaseline(kind="grok")
    result = evaluate_candidate([stage], schema, [Observation(raw="a=1")], baseline)
    assert result["ok"] is False
    baseline = ParserBaseline(
        kind="pipeline", stages=[stage], record_schema=schema, observations=[Observation(raw="bad")]
    )
    result = evaluate_candidate([stage], schema, [Observation(raw="a=1")], baseline)
    assert result["ok"] is False
    compatible = baseline.model_copy(
        update={
            "require_backward_compatibility": True,
            "observations": [Observation(raw="a=1")],
        }
    )
    assert evaluate_candidate([stage], schema, [Observation(raw="a=1")], compatible)["ok"] is True
    assert "input_too_large" in probe_format("A" * 1_000_001)["evidence"]["error"]
    probed = probe_format("CEF:0|V|P|1|E|N|4|a=1,b=2")
    assert probed["candidates"]
    assert probe_format("plain")["evidence"]
