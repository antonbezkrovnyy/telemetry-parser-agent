import base64
import urllib.parse
from typing import Any, Literal, TypeAlias

import pytest

from parser_agent.contracts import ParserResult, PipelineStage
from parser_agent.parsing.pipeline import execute_pipeline
from parser_agent.parsing.transforms import decode_base64, decode_percent
from parser_agent.provenance import span_issues

Codec: TypeAlias = Literal["grok", "json", "xml", "csv", "kv", "cef", "leef", "cee", "syslog", "base64", "percent"]


def as_result(codec_result: dict[str, Any]) -> ParserResult:
    return ParserResult(
        ok=codec_result["ok"],
        captures=codec_result["fields"],
        spans=codec_result["spans"],
        residual=codec_result["residual"],
        error=codec_result["error"],
    )


def test_base64_standard_urlsafe_unicode_and_invalid_inputs() -> None:
    raw = base64.b64encode(b"a=1").decode()
    result = as_result(decode_base64(raw))
    assert result.ok
    assert result.captures["payload"] == "a=1"
    assert span_issues(result, raw) == []
    unicode_raw = base64.urlsafe_b64encode("Фев".encode()).decode()
    unicode_result = as_result(decode_base64(unicode_raw, {"variant": "urlsafe"}))
    assert unicode_result.captures["payload"] == "Фев"
    assert span_issues(unicode_result, unicode_raw) == []
    assert "invalid_base64" in decode_base64("not!base64")["error"]
    assert "invalid_base64" in decode_base64("abc")["error"]
    assert as_result(decode_base64("")).captures["payload"] == ""


def test_percent_decoding_plus_double_encoding_and_invalid_inputs() -> None:
    raw = "a%3D1"
    result = as_result(decode_percent(raw))
    assert result.ok
    assert result.captures["payload"] == "a=1"
    assert span_issues(result, raw) == []
    plus = as_result(decode_percent("a+b", {"plus_as_space": True}))
    assert plus.captures["payload"] == "a b"
    assert "invalid_percent_encoding" in decode_percent("%ZZ")["error"]
    assert "invalid_utf8" in decode_percent("%FF")["error"]
    assert as_result(decode_percent("")).captures["payload"] == ""
    first = urllib.parse.quote("a=1", safe="")
    second = urllib.parse.quote(first, safe="")
    nested = ParserResult.model_validate(
        execute_pipeline(
            [
                PipelineStage(name="first", codec="percent", source="raw", params={}),
                PipelineStage(name="second", codec="percent", source="stages.first.fields.payload", params={}),
                PipelineStage(name="kv", codec="kv", source="stages.second.fields.payload", params={}),
            ],
            second,
        )
    )
    assert nested.ok, nested.error
    assert nested.captures["a"] == "1"
    assert span_issues(nested, second) == []


@pytest.mark.parametrize(
    "outer",
    [
        "grok",
        "json",
        "xml",
        "csv",
        "kv",
        "cef",
        "leef",
        "cee",
        "syslog",
        "base64",
        "percent",
    ],
)
@pytest.mark.parametrize(
    "inner",
    [
        "grok",
        "json",
        "xml",
        "csv",
        "kv",
        "cef",
        "leef",
        "cee",
        "syslog",
        "base64",
        "percent",
    ],
)
def test_all_compatible_format_pairs(outer: Codec, inner: Codec) -> None:
    raw = outer_record(outer, inner_record(inner))
    stages = [
        PipelineStage(name="outer", codec=outer, source="raw", params=outer_params(outer)),
        PipelineStage(
            name="inner",
            codec=inner,
            source=f"stages.outer.fields.{source_for_outer(outer)}",
            params=inner_params(inner),
        ),
    ]
    if inner in {"syslog", "base64", "percent"}:
        stages.append(
            PipelineStage(
                name="kv",
                codec="kv",
                source="stages.inner.fields.payload",
                params={},
            )
        )
    result = ParserResult.model_validate(execute_pipeline(stages, raw))
    assert result.ok, f"{outer}->{inner}: {result.error}"
    expected_field = "Event_a" if inner == "cee" else "a"
    assert result.captures[expected_field] == "1", f"{outer}->{inner}: {result.captures}"
    assert span_issues(result, raw) == [], f"{outer}->{inner}: {span_issues(result, raw)}"


def source_for_outer(codec: Codec) -> str:
    return "Event_Payload" if codec == "cee" else "payload"


def inner_record(codec: Codec) -> str:
    return {
        "grok": "1",
        "json": '{"a":1}',
        "xml": "<a>1</a>",
        "csv": "1",
        "kv": "a=1",
        "cef": "CEF:0|V|P|1|E|N|4|a=1",
        "leef": "LEEF:2.0|V|P|1|E|^|a=1",
        "cee": '{"Event":{"a":1}}',
        "syslog": "<132>Oct 11 22:14:15 host app: a=1",
        "base64": base64.b64encode(b"a=1").decode(),
        "percent": "a%3D1",
    }[codec]


def outer_record(codec: Codec, value: str) -> str:
    if codec == "grok":
        return value
    if codec == "json":
        import json

        return json.dumps({"payload": value}, ensure_ascii=False)
    if codec == "xml":
        return f"<payload><![CDATA[{value}]]></payload>"
    if codec == "csv":
        return f'"{value.replace(chr(34), chr(34) * 2)}"'
    if codec == "kv":
        return f'payload="{value.replace(chr(34), chr(34) * 2)}"'
    if codec == "cef":
        escaped = value.replace("\\", "\\\\").replace("|", "\\|").replace("=", "\\=")
        return f"CEF:0|V|P|1|E|N|4|payload={escaped}"
    if codec == "leef":
        escaped = value.replace("\\", "\\\\").replace("|", "\\|").replace("^", "\\^")
        return f"LEEF:2.0|V|P|1|E|^|payload={escaped}"
    if codec == "cee":
        import json

        return json.dumps({"Event": {"Payload": value}}, ensure_ascii=False)
    if codec == "syslog":
        return f"<132>Oct 11 22:14:15 host app: {value}"
    if codec == "base64":
        return base64.b64encode(value.encode()).decode()
    if codec == "percent":
        return urllib.parse.quote(value, safe="")


def outer_params(codec: Codec) -> dict[str, Any]:
    if codec == "grok":
        return {"pattern": "%{BODY:payload}", "patterns": {"BODY": "[\\s\\S]+"}}
    if codec == "csv":
        return {"field_names": ["payload"]}
    return {}


def inner_params(codec: Codec) -> dict[str, Any]:
    if codec == "grok":
        return {"pattern": "%{WORD:a}", "patterns": {"WORD": "[0-9]+"}}
    if codec == "csv":
        return {"field_names": ["a"]}
    return {}
