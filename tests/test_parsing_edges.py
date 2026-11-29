import base64

import pytest

from parser_agent.contracts import CaptureSpan, ParserResult
from parser_agent.parsing.leef import delimiter_value, leef_unescape, parse_leef, parse_leef_extension
from parser_agent.parsing.syslog import (
    decode_sd_value,
    parse_rfc3164,
    parse_rfc5424,
    parse_structured_data,
    parse_syslog,
    priority,
    token,
)
from parser_agent.parsing.transforms import decode_base64, decode_percent
from parser_agent.provenance import (
    _mapped_end,
    _mapped_position,
    _unmapped_position,
    absolute_spans,
    compose_input_map,
    relative_span,
    span_issues,
)


def test_transform_invalid_variants_sizes_and_utf8() -> None:
    assert decode_base64("AAAA", {"variant": "invalid"})["error"] == "invalid_base64_variant"
    assert "input_too_large" in decode_base64("A" * 1_000_001)["error"]
    assert "invalid_base64:UnicodeDecodeError" in decode_base64("/w==")["error"]
    assert decode_base64(base64.urlsafe_b64encode(b"a=1").decode(), {"variant": "urlsafe"})["ok"] is True
    assert decode_percent("%", {"unknown": True})["error"] == "invalid_percent_params"
    assert decode_percent("%", {"plus_as_space": "yes"})["error"] == "invalid_percent_params"
    assert "input_too_large" in decode_percent("A" * 1_000_001)["error"]


def test_leef_unescape_extension_delimiter_and_header_errors() -> None:
    assert leef_unescape("a\\qb\\", "^") == "a\\qb\\"
    assert leef_unescape("a\\^b", "^") == "a^b"
    assert parse_leef_extension("   ", "\t") == ({}, [])
    with pytest.raises(ValueError, match="invalid_leef_extension_key"):
        parse_leef_extension("broken", "\t")
    assert delimiter_value("") == "\t"
    with pytest.raises(ValueError, match="invalid_leef_delimiter_hex"):
        delimiter_value("xZZ")
    assert parse_leef("LEEF:1.0|V|P|1|E|", {"unexpected": True})["error"].startswith("unsupported_params")
    assert "input_too_large" in parse_leef("A" * 1_000_001)["error"]
    assert parse_leef("not-leef")["error"] == "invalid_leef_header"
    assert "unsupported_leef_version" in parse_leef("LEEF:3.0|V|P|1|E|^|a=1")["error"]
    assert "invalid_leef_extension_key" in parse_leef("LEEF:2.0|V|P|1|E|^|broken")["error"]
    assert parse_leef("LEEF:2.0|V|P|1|event_id|^|event_id=duplicate")["error"] == "leef_field_collision"


def test_leef_field_limit() -> None:
    extension = "^".join(f"k{index}=v" for index in range(1020))
    result = parse_leef(f"LEEF:2.0|V|P|1|E|^|{extension}")
    assert result["error"] == "too_many_leef_fields"


def test_syslog_sd_decode_token_and_priority_edges() -> None:
    value, segments = decode_sd_value("a\\qb\\", 0, 5)
    assert value == "a\\qb\\"
    assert segments
    with pytest.raises(ValueError, match="missing_rfc5424_name"):
        token("abc", 0, "name")
    with pytest.raises(ValueError, match="empty_rfc5424_name"):
        token(" abc", 0, "name")
    with pytest.raises(ValueError, match="invalid_syslog_priority"):
        priority("192")
    assert parse_rfc3164("invalid")["error"] == "invalid_rfc3164"
    assert parse_rfc3164("<192>Oct 11 22:14:15 host app: x")["error"] == "invalid_syslog_priority"


def test_syslog_structured_data_error_variants() -> None:
    assert parse_structured_data("-", 0) == ({}, [], 1)
    assert parse_structured_data("- payload", 0)[2] == 2
    with pytest.raises(ValueError, match="invalid_syslog_sd_id"):
        parse_structured_data("[]", 0)
    with pytest.raises(ValueError, match="invalid_syslog_sd_param"):
        parse_structured_data("[x 1=2]", 0)
    with pytest.raises(ValueError, match="invalid_syslog_sd_param_equals"):
        parse_structured_data("[x a]", 0)
    with pytest.raises(ValueError, match="invalid_syslog_sd_param_quote"):
        parse_structured_data("[x a=b]", 0)
    with pytest.raises(ValueError, match="unterminated_syslog_sd_value"):
        parse_structured_data('[x a="b', 0)
    with pytest.raises(ValueError, match="unterminated_syslog_sd"):
        parse_structured_data('[x a="b"', 0)
    with pytest.raises(ValueError, match="unterminated_syslog_sd"):
        parse_structured_data("[x -]", 0)


def test_syslog_rfc5424_errors_empty_payload_and_variants() -> None:
    assert parse_rfc5424("invalid")["error"] == "invalid_rfc5424"
    assert parse_rfc5424("<134")["error"] == "invalid_rfc5424"
    assert parse_rfc5424("<192>1 - host app 123 ID - -")["error"] == "invalid_syslog_priority"
    assert "missing_rfc5424" in parse_rfc5424("<134>1 ")["error"]
    assert "empty_rfc5424" in parse_rfc5424("<134>1  host app 123 ID - -")["error"]
    result = parse_rfc5424("<134>1 - host app 123 ID -")
    assert result["ok"] is True
    assert "payload" not in result["fields"]
    assert "input_too_large" in parse_syslog("A" * 1_000_001)["error"]
    assert parse_syslog("<132>Oct 11 22:14:15 host app: x", {"variant": "rfc3164"})["ok"] is True
    assert parse_syslog("<134>1 - host app 123 ID -", {"variant": "rfc5424"})["ok"] is True


def test_provenance_map_boundaries_and_missing_source_map() -> None:
    segments = [{"input_start": 0, "input_end": 2, "output_start": 5, "output_end": 9}]
    assert _mapped_position(1, segments) == 6
    assert _mapped_position(2, segments) == 9
    assert _mapped_end(1, segments) == 6
    assert _mapped_end(2, segments) == 9
    assert _unmapped_position(6, segments) == 1
    assert _unmapped_position(9, segments) == 2
    for function in (_mapped_position, _mapped_end, _unmapped_position):
        with pytest.raises(ValueError, match="source_map_out_of_bounds"):
            function(99, segments)
    assert compose_input_map(None, [], 0, "value") == []
    source = relative_span("payload", "abcd", 1, 3, "grok", False)
    composed = compose_input_map(source, segments, 5, "bc")
    assert composed[0]["output_start"] == 5


def test_absolute_span_and_issue_negative_paths() -> None:
    source = {"field": "payload", "verbatim": False, "segments": []}
    with pytest.raises(ValueError, match="missing_source_map:payload"):
        absolute_spans([], "stage", 0, 0, source, "decoded", "encoded")
    result = ParserResult(
        ok=True,
        captures={"field": "actual"},
        spans=[CaptureSpan(field="field", layer="one", start=5, end=9, byte_start=0, byte_end=2)],
    )
    assert "capture_span_out_of_bounds:field" in span_issues(result, "actual", require_complete=False)
    result.spans = [CaptureSpan(field="field", layer="one", start=0, end=2, byte_start=0, byte_end=2)]
    assert "capture_span_value_mismatch:field" in span_issues(result, "actual", require_complete=False)
