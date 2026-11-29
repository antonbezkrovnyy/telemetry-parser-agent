import json
from typing import Any

from parser_agent.contracts import CaptureSpan, ParserResult, PipelineStage
from parser_agent.parsing.json_codec import parse_json
from parser_agent.parsing.pipeline import execute_pipeline
from parser_agent.provenance import span_issues


def as_result(codec_result: dict[str, Any]) -> ParserResult:
    return ParserResult(
        ok=codec_result["ok"],
        captures=codec_result["fields"],
        spans=codec_result["spans"],
        residual=codec_result["residual"],
        error=codec_result["error"],
    )


def field_span(result: ParserResult, name: str) -> CaptureSpan:
    return next(span for span in result.spans if span.field == name)


def test_json_flatten_mapping_unicode_and_malformed_inputs() -> None:
    raw = '{"event":{"action":"denied","count":2},"ok":true,"empty":null,"text":"Фев"}'
    result = as_result(parse_json(raw))
    assert result.ok
    assert result.captures == {
        "event_action": "denied",
        "event_count": "2",
        "ok": "true",
        "empty": "null",
        "text": "Фев",
    }
    action = field_span(result, "event_action")
    assert raw[action.start : action.end] == "denied"
    assert span_issues(result, raw) == []
    selected = as_result(parse_json(raw, {"fields": {"event.action": "action"}}))
    assert selected.captures == {"action": "denied"}
    missing = parse_json(raw, {"fields": {"event.missing": "value"}})
    assert "missing_json_field" in missing["error"]
    non_scalar = parse_json(raw, {"fields": {"event": "value"}})
    assert "non_scalar_json_field" in non_scalar["error"]
    duplicate = parse_json('{"a":1,"a":2}')
    assert "duplicate_json_key" in duplicate["error"]
    malformed = parse_json('{"a":')
    assert malformed["ok"] is False
    assert "invalid_json" in malformed["error"]
    empty = parse_json("{}")
    assert "json_contains_no_scalar_fields" in empty["error"]


def test_json_depth_size_and_stage_limits() -> None:
    deep = json.loads("0")
    for _ in range(17):
        deep = [deep]
    result = parse_json(json.dumps(deep))
    assert "json_depth_exceeded" in result["error"]
    too_large = parse_json(" " * 1_000_001)
    assert "input_too_large" in too_large["error"]
    stages = [PipelineStage(name=f"s{index}", codec="json", source="raw", params={}) for index in range(9)]
    limited = execute_pipeline(stages, "{}")
    assert "too_many_stages" in limited["error"]


def test_nested_json_preserves_spans_through_escape_mapping() -> None:
    inner = '{"a":1}'
    raw = json.dumps({"payload": inner}, ensure_ascii=False)
    result = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="outer", codec="json", source="raw", params={}),
                PipelineStage(name="inner", codec="json", source="stages.outer.fields.payload", params={}),
            ],
            raw,
        )
    )
    assert result.ok, result.error
    assert result.captures["a"] == "1"
    span = field_span(result, "a")
    assert raw[span.start : span.end] == "1"
    assert span_issues(result, raw) == []


def test_double_escaped_three_level_json_pipeline() -> None:
    third = '{"a":1}'
    second = json.dumps({"payload": third}, ensure_ascii=False)
    first = json.dumps({"payload": second}, ensure_ascii=False)
    result = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="first", codec="json", source="raw", params={}),
                PipelineStage(name="second", codec="json", source="stages.first.fields.payload", params={}),
                PipelineStage(name="third", codec="json", source="stages.second.fields.payload", params={}),
            ],
            first,
        )
    )
    assert result.ok, result.error
    assert result.captures["a"] == "1"
    span = field_span(result, "a")
    assert first[span.start : span.end] == "1"
    assert span_issues(result, first) == []


def test_json_unicode_escape_mapping() -> None:
    raw = '{"text":"\\u0424\\u0435\\u0432"}'
    result = as_result(parse_json(raw))
    assert result.captures["text"] == "Фев"
    span = field_span(result, "text")
    assert raw[span.start : span.end] == "\\u0424\\u0435\\u0432"
    assert span_issues(result, raw) == []
