from typing import Any

from parser_agent.contracts import CaptureSpan, ParserResult, PipelineStage
from parser_agent.parsing.cee import parse_cee
from parser_agent.parsing.leef import parse_leef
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


def test_leef_v1_tab_and_v2_caret_and_hex_delimiters() -> None:
    raw = "LEEF:1.0|Microsoft|MSExchange|2013|7732|\tsrc=10.0.0.1\tmsg=hello\\=world"
    result = as_result(parse_leef(raw))
    assert result.ok, result.error
    assert result.captures["leef_version"] == "1.0"
    assert result.captures["src"] == "10.0.0.1"
    assert result.captures["msg"] == "hello=world"
    message = field_span(result, "msg")
    assert raw[message.start : message.end] == "hello\\=world"
    assert span_issues(result, raw) == []
    v2 = "LEEF:2.0|Vendor|Product|1.0|EventID|^|devTime=2024^src=10.0.0.1^msg=hello\\=world"
    parsed = as_result(parse_leef(v2))
    assert parsed.ok, parsed.error
    assert parsed.captures["devTime"] == "2024"
    assert parsed.captures["msg"] == "hello=world"
    hexadecimal = as_result(parse_leef(v2.replace("|^|", "|x5E|")))
    assert hexadecimal.captures["src"] == "10.0.0.1"
    duplicate = parse_leef("LEEF:2.0|V|P|1|E|^|src=1^src=2")
    assert "duplicate_leef_extension_key" in duplicate["error"]
    invalid = parse_leef("LEEF:2.0|V|P|1|E|delimiter|src=1")
    assert "invalid_leef_delimiter" in invalid["error"]


def test_cee_event_flat_prefix_and_identity_validation() -> None:
    raw = '{"Event":{"Time":"2024-01-01T00:00:00Z","Action":"login","Outcome":"success"}}'
    result = as_result(parse_cee(raw))
    assert result.ok, result.error
    assert result.captures["Event_Action"] == "login"
    assert result.captures["Event_Outcome"] == "success"
    selected = as_result(parse_cee(raw, {"fields": {"Event.Action": "action"}}))
    assert selected.captures == {"action": "login"}
    prefixed = '@cee: {"pri":10,"action":"login","status":"success"}'
    flat = as_result(parse_cee(prefixed))
    assert flat.ok, flat.error
    action = field_span(flat, "action")
    assert prefixed[action.start : action.end] == "login"
    assert span_issues(flat, prefixed) == []
    assert "missing_cee_event_identity" in parse_cee('{"foo":"bar"}')["error"]
    assert "invalid_cee_event_root" in parse_cee("[1]")["error"]
    assert "invalid_cee_event" in parse_cee('{"Event":"not-object"}')["error"]
    assert parse_cee("{")["ok"] is False


def test_cee_nested_json_pipeline_preserves_spans() -> None:
    raw = '{"Event":{"Payload":"{\\"a\\":1}"}}'
    result = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="cee", codec="cee", source="raw", params={}),
                PipelineStage(name="json", codec="json", source="stages.cee.fields.Event_Payload", params={}),
            ],
            raw,
        )
    )
    assert result.ok, result.error
    assert result.captures["a"] == "1"
    span = field_span(result, "a")
    assert raw[span.start : span.end] == "1"
    assert span_issues(result, raw) == []
