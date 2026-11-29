from typing import Any

from parser_agent.contracts import CaptureSpan, ParserResult, PipelineStage
from parser_agent.parsing.pipeline import execute_pipeline
from parser_agent.parsing.syslog import parse_syslog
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


def test_rfc3164_envelope_pid_and_nested_json() -> None:
    raw = '<132>Feb 12 2023 13:00:30 host : {"a":1}'
    result = as_result(parse_syslog(raw))
    assert result.ok, result.error
    assert result.captures["syslog_priority"] == "132"
    assert result.captures["syslog_host"] == "host"
    assert result.captures["payload"] == '{"a":1}'
    nested = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="syslog", codec="syslog", source="raw", params={}),
                PipelineStage(name="json", codec="json", source="stages.syslog.fields.payload", params={}),
            ],
            raw,
        )
    )
    assert nested.ok, nested.error
    assert nested.captures["a"] == "1"
    span = field_span(nested, "a")
    assert raw[span.start : span.end] == "1"
    assert span_issues(nested, raw) == []
    pid = as_result(parse_syslog("<132>Oct 11 22:14:15 mymachine su[123]: hello"))
    assert pid.captures["syslog_app"] == "su"
    assert pid.captures["syslog_pid"] == "123"


def test_rfc5424_structured_data_nil_bom_and_nested_json() -> None:
    raw = '<134>1 2024-01-01T00:00:00Z host app 123 ID47 [exampleSDID@32473 eventSource="Application" eventID="1011"] {"a":1}'
    result = as_result(parse_syslog(raw))
    assert result.ok, result.error
    assert result.captures["sd_exampleSDID_32473_eventSource"] == "Application"
    assert result.captures["sd_exampleSDID_32473_eventID"] == "1011"
    assert result.captures["payload"] == '{"a":1}'
    assert span_issues(result, raw) == []
    nil = as_result(parse_syslog("<134>1 - host app 123 ID47 - -"))
    assert nil.ok
    assert nil.captures["event_timestamp"] == "-"
    assert nil.captures["payload"] == "-"
    bom = as_result(parse_syslog('<134>1 2024-01-01T00:00:00Z host app 123 ID47 - \ufeff{"a":1}'))
    assert bom.captures["payload"] == '{"a":1}'
    assert field_span(bom, "payload").start == len("<134>1 2024-01-01T00:00:00Z host app 123 ID47 - \ufeff")


def test_rfc5424_sd_escapes_and_nested_json() -> None:
    raw = '<134>1 2024-01-01T00:00:00Z host app 123 ID47 [x note="a\\]b\\"c\\\\d" data="{\\"a\\":1}"] -'
    result = as_result(parse_syslog(raw))
    assert result.ok, result.error
    assert result.captures["sd_x_note"] == 'a]b"c\\d'
    assert result.captures["sd_x_data"] == '{"a":1}'
    nested = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="syslog", codec="syslog", source="raw", params={}),
                PipelineStage(name="json", codec="json", source="stages.syslog.fields.sd_x_data", params={}),
            ],
            raw,
        )
    )
    assert nested.ok, nested.error
    assert nested.captures["a"] == "1"
    span = field_span(nested, "a")
    assert raw[span.start : span.end] == "1"
    assert span_issues(nested, raw) == []


def test_syslog_rejects_invalid_priority_version_and_unclosed_sd() -> None:
    assert "invalid_syslog_priority" in parse_syslog("<192>Oct 11 22:14:15 host app: x")["error"]
    assert "unsupported_rfc5424_version" in parse_syslog("<134>2 2024-01-01T00:00:00Z host app 123 ID47 - -")["error"]
    assert "unterminated_syslog_sd" in parse_syslog('<134>1 2024-01-01T00:00:00Z host app 123 ID47 [x a="b" -')["error"]
    assert "invalid_syslog_variant" in parse_syslog("<132>Oct 11 22:14:15 host app: x", {"variant": "other"})["error"]
