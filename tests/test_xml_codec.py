from typing import Any

from parser_agent.contracts import CaptureSpan, ParserResult, PipelineStage
from parser_agent.parsing.pipeline import execute_pipeline
from parser_agent.parsing.xml_codec import parse_xml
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


def test_xml_flatten_attributes_text_entities_and_empty_values() -> None:
    raw = '<event id="7"><action>denied</action><count>2</count><text>Фев &amp; &#x1F600;</text><empty/></event>'
    result = as_result(parse_xml(raw))
    assert result.ok, result.error
    assert result.captures["event__id"] == "7"
    assert result.captures["event_action_0"] == "denied"
    assert result.captures["event_count_0"] == "2"
    assert result.captures["event_text_0"] == "Фев & 😀"
    assert result.captures["event_empty_0"] == ""
    text = field_span(result, "event_text_0")
    assert raw[text.start : text.end] == "Фев &amp; &#x1F600;"
    assert span_issues(result, raw) == []
    selected = as_result(parse_xml(raw, {"fields": {"event.action[0]": "action"}}))
    assert selected.captures == {"action": "denied"}
    missing = parse_xml(raw, {"fields": {"event.missing": "value"}})
    assert "missing_xml_field" in missing["error"]


def test_xml_attribute_entity_mapping_and_doctype_malformed_depth() -> None:
    raw = '<x v="a&amp;b"/>'
    result = as_result(parse_xml(raw))
    assert result.captures["x__v"] == "a&b"
    span = field_span(result, "x__v")
    assert raw[span.start : span.end] == "a&amp;b"
    assert span_issues(result, raw) == []
    doctype = parse_xml("<!DOCTYPE x><x/>")
    assert "xml_doctype_forbidden" in doctype["error"]
    malformed = parse_xml("<x>")
    assert malformed["ok"] is False
    depth = parse_xml("<a>" * 17 + "</a>" * 17)
    assert "xml_depth_exceeded" in depth["error"]


def test_nested_xml_json_and_cdata_preserve_absolute_spans() -> None:
    raw = '<payload>{"a":1}</payload>'
    result = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="envelope", codec="xml", source="raw", params={}),
                PipelineStage(name="json", codec="json", source="stages.envelope.fields.payload", params={}),
            ],
            raw,
        )
    )
    assert result.ok, result.error
    assert result.captures["a"] == "1"
    span = field_span(result, "a")
    assert raw[span.start : span.end] == "1"
    assert span_issues(result, raw) == []
    cdata_raw = "<payload><![CDATA[<inner><a>1</a></inner>]]></payload>"
    nested = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="outer", codec="xml", source="raw", params={}),
                PipelineStage(name="inner", codec="xml", source="stages.outer.fields.payload", params={}),
            ],
            cdata_raw,
        )
    )
    assert nested.ok, nested.error
    assert nested.captures["inner_a_0"] == "1"
    span = field_span(nested, "inner_a_0")
    assert cdata_raw[span.start : span.end] == "1"
    assert span_issues(nested, cdata_raw) == []


def test_xml_comment_is_not_capture_content() -> None:
    raw = "<x><!-- secret --><![CDATA[value]]></x>"
    result = as_result(parse_xml(raw))
    assert result.ok, result.error
    assert result.captures["x"] == "value"
