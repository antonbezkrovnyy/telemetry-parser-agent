from typing import Any

from parser_agent.contracts import (
    CaptureSpan,
    GrokLayer,
    GrokPattern,
    Observation,
    ParserDefinition,
    ParserResult,
    PipelineStage,
    RecordField,
)
from parser_agent.evaluation import evaluate_candidate
from parser_agent.parsing import grok
from parser_agent.parsing.pipeline import execute_pipeline, parse_cef, parse_csv, parse_kv
from parser_agent.provenance import span_issues


def pattern(name: str, definition: str, positive: str = "x", negative: str = "") -> GrokPattern:
    return GrokPattern(
        name=name,
        definition=definition,
        description=name,
        positive_examples=[positive],
        negative_examples=[negative],
    )


def by_field(result: ParserResult, name: str) -> CaptureSpan:
    return next(span for span in result.spans if span.field == name)


def as_parser_result(codec_result: dict[str, Any]) -> ParserResult:
    return ParserResult(
        ok=codec_result["ok"],
        captures=codec_result["fields"],
        spans=codec_result["spans"],
        residual=codec_result["residual"],
        error=codec_result["error"],
    )


def test_nested_grok_spans_are_absolute_and_utf8_aware() -> None:
    raw = "<132>Фев : %ASA-4-106100: denied"
    parser_result = ParserResult.model_validate(
        grok.execute_parser(
            [
                GrokLayer(
                    name="envelope",
                    source="raw",
                    pattern="(?<raw_message>%{PRI:syslog_priority}%{HOST:host} : %{BODY:payload})",
                ),
                GrokLayer(
                    name="payload",
                    source="payload",
                    pattern="%{HEADER:asa_message_header} %{ACTION:action}",
                ),
            ],
            {
                "PRI": "<[0-9]+>",
                "HOST": "Фев",
                "BODY": "[\\s\\S]+",
                "HEADER": "%ASA-4-106100:",
                "ACTION": "denied|permitted",
            },
            raw,
        )
    )
    assert parser_result.ok
    action = by_field(parser_result, "action")
    assert action.start == raw.index("denied")
    assert action.end == len(raw)
    assert action.byte_start == len(raw[: action.start].encode("utf-8"))
    assert action.byte_start > action.start
    assert raw[action.start : action.end] == "denied"
    assert by_field(parser_result, "raw_message").start == 0
    assert by_field(parser_result, "raw_message").end == len(raw)
    assert span_issues(parser_result, raw) == []


def test_overlap_missing_and_byte_mismatch_are_rejected() -> None:
    result = ParserResult(
        ok=True,
        captures={"first": "abcd", "second": "cdef"},
        spans=[
            CaptureSpan(field="first", layer="one", start=0, end=4, byte_start=0, byte_end=4),
            CaptureSpan(field="second", layer="one", start=2, end=6, byte_start=2, byte_end=6),
        ],
    )
    assert "capture_span_partial_overlap:one:first:second" in span_issues(result, "abcdef")
    result.spans[1].start = 0
    result.spans[1].end = 4
    result.spans[1].byte_start = 99
    issues = span_issues(result, "abcdef")
    assert "capture_span_duplicate:one:first:second" in issues
    assert "capture_span_byte_mismatch:second" in issues
    result.spans = []
    assert span_issues(result, "abcdef") == ["missing_capture_span:first", "missing_capture_span:second"]


def test_cef_spans_preserve_escaped_lexemes() -> None:
    raw = "CEF:0|Vendor|Product|1|sig|Name|4|src=10.0.0.1 msg=hello\\=world"
    result = as_parser_result(parse_cef(raw))
    assert result.captures["msg"] == "hello=world"
    message = by_field(result, "msg")
    assert raw[message.start : message.end] == "hello\\=world"
    assert message.verbatim is False
    assert span_issues(result, raw) == []


def test_csv_and_kv_spans_respect_quotes_and_escaping() -> None:
    csv_raw = 'name,"hello, world",city'
    csv_result = as_parser_result(
        parse_csv(
            csv_raw,
            {"field_names": ["name", "message", "city"]},
        )
    )
    message = by_field(csv_result, "message")
    assert csv_raw[message.start : message.end] == "hello, world"
    assert csv_result.captures["message"] == "hello, world"
    assert span_issues(csv_result, csv_raw) == []
    kv_raw = 'a=1,b="two\\=2"'
    kv_result = as_parser_result(parse_kv(kv_raw, {"escapechar": "\\"}))
    second = by_field(kv_result, "b")
    assert kv_raw[second.start : second.end] == "two\\=2"
    assert kv_result.captures["b"] == "two=2"
    assert span_issues(kv_result, kv_raw) == []


def test_pipeline_nested_source_spans_remain_absolute() -> None:
    raw = '"a=1,b=2"'
    result = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(
                    name="envelope",
                    codec="csv",
                    source="raw",
                    params={"field_names": ["payload"]},
                ),
                PipelineStage(
                    name="payload",
                    codec="kv",
                    source="stages.envelope.fields.payload",
                    params={},
                ),
            ],
            raw,
        )
    )
    assert result.ok
    assert raw[by_field(result, "a").start : by_field(result, "a").end] == "1"
    assert by_field(result, "a").start == 3
    assert by_field(result, "b").start == 7
    assert span_issues(result, raw) == []


def test_verification_evidence_contains_spans() -> None:
    parser = ParserDefinition(
        patterns=[pattern("WORD", "[A-Za-z]+", "hello", "123")],
        layers=[GrokLayer(name="word", source="raw", pattern="%{WORD:msg_id}")],
    )
    schema = [
        RecordField(
            name="msg_id",
            category="dynamic",
            type="string",
            required=True,
            source="$.msg_id",
        )
    ]
    report = evaluate_candidate(parser, schema, [Observation(raw="hello")])
    assert report.ok
    assert report.candidate[0]["spans"][0]["field"] == "msg_id"
    assert report.candidate[0]["spans"][0]["start"] == 0
    assert report.candidate[0]["spans"][0]["end"] == 5
