from typing import Any

import pytest

from parser_agent.parsing.json_codec import JsonSpanParser, _capture_name, parse_json
from parser_agent.parsing.xml_codec import XmlSpanParser, decode_xml_text, parse_xml


def test_json_trailing_containers_and_token_errors() -> None:
    assert "unexpected_trailing_content" in parse_json("true false")["error"]
    assert "json_contains_no_scalar_fields" in parse_json("{}")["error"]
    assert parse_json("[]")["error"] == "invalid_json:json_contains_no_scalar_fields"
    assert parse_json("[1,2]")["fields"]["_0"] == "1"
    assert "expected_json_object_key" in parse_json('{"a":1,}')["error"]
    assert "expected_json_colon" in parse_json('{"a" 1}')["error"]
    assert "expected_json_object_end" in parse_json('{"a":1')["error"]
    assert "expected_json_array_end" in parse_json("[1")["error"]
    assert "unexpected_json_token" in parse_json("@")["error"]
    assert "unexpected_end_of_json" in parse_json(" ")["error"]


def test_json_string_escape_boundaries_and_surrogate_pair() -> None:
    assert "unterminated_json_string" in parse_json('"abc')["error"]
    assert "unterminated_json_escape" in parse_json('"\\')["error"]
    assert "unterminated_json_unicode_escape" in parse_json('"\\u12"')["error"]
    assert "invalid_json_escape" in parse_json('"\\q"')["error"]
    result = parse_json('"\\ud83d\\ude00"')
    assert result["fields"]["value"] == "😀"


def test_json_mapping_mismatch_guard() -> None:
    from unittest.mock import patch

    def loads(document: str, *args: Any, **kwargs: Any) -> Any:
        if document == '"a"':
            return "xx"
        import json

        return json.loads(document)

    with (
        patch("parser_agent.parsing.json_codec.json.loads", loads),
        pytest.raises(ValueError, match="json_string_mapping_mismatch"),
    ):
        JsonSpanParser('"a"').parse()


def test_json_params_mapping_limits_and_capture_names() -> None:
    assert parse_json("{}", {"unknown": True})["error"].startswith("unsupported_params")
    assert "input_too_large" in parse_json("A" * 1_000_001)["error"]
    assert "invalid_json_fields_mapping" in parse_json('{"a":1}', {"fields": []})["error"]
    fields = dict((f"p{index}", f"n{index}") for index in range(1025))
    assert "too_many_json_fields" in parse_json('{"a":1}', {"fields": fields})["error"]
    assert (
        "json_field_collision"
        in parse_json(
            '{"a":1,"b":2}',
            {"fields": {"a": "value", "b": "value"}},
        )["error"]
    )
    assert _capture_name([]) == "value"
    assert _capture_name(["1"]) == "_1"
    assert _capture_name(["-"]) == "_"


def test_xml_decode_entities_comments_and_cdata_errors() -> None:
    with pytest.raises(ValueError, match="unterminated_xml_cdata"):
        decode_xml_text("<![CDATA[x", 0, 10)
    with pytest.raises(ValueError, match="unterminated_xml_comment"):
        decode_xml_text("<!--x", 0, 5)
    with pytest.raises(ValueError, match="unterminated_xml_processing_instruction"):
        decode_xml_text("<?x", 0, 3)
    with pytest.raises(ValueError, match="unterminated_xml_entity"):
        decode_xml_text("&amp", 0, 4)
    with pytest.raises(ValueError, match="unknown_xml_entity"):
        decode_xml_text("&unknown;", 0, 9)
    raw = "<?ok?><!--x-->&#65;&amp;"
    assert decode_xml_text(raw, 0, len(raw))[0] == "A&"


def test_xml_attributes_and_tag_error_guards() -> None:
    parser = XmlSpanParser("<x a='1' a='2'/>")
    with pytest.raises(ValueError, match="duplicate_xml_attribute"):
        parser._attributes(0, 3, len(parser.raw), "x")
    parser = XmlSpanParser("<x a '1'/>")
    with pytest.raises(ValueError, match="expected_xml_attribute_equals"):
        parser._attributes(0, 3, len(parser.raw), "x")
    parser = XmlSpanParser("<x a=1/>")
    with pytest.raises(ValueError, match="expected_xml_attribute_quote"):
        parser._attributes(0, 3, len(parser.raw), "x")
    parser = XmlSpanParser("<x a='1/>")
    with pytest.raises(ValueError, match="unterminated_xml_attribute"):
        parser._attributes(0, 3, len(parser.raw), "x")
    parser = XmlSpanParser("<x ?/>")
    with pytest.raises(ValueError, match="invalid_xml_attribute"):
        parser._attributes(0, 3, len(parser.raw), "x")
    parser = XmlSpanParser("<x")
    with pytest.raises(ValueError, match="unterminated_xml_start_tag"):
        parser._tag_end(0)


def test_xml_params_mapping_and_collision_errors() -> None:
    assert parse_xml("<x/>", {"unknown": True})["error"].startswith("unsupported_params")
    assert "input_too_large" in parse_xml("A" * 1_000_001)["error"]
    assert "invalid_xml_fields_mapping" in parse_xml("<x/>", {"fields": []})["error"]
    fields = dict((f"p{index}", f"n{index}") for index in range(1025))
    assert "too_many_xml_fields" in parse_xml("<x/>", {"fields": fields})["error"]
    assert "missing_xml_field" in parse_xml("<x/>", {"fields": {"missing": "value"}})["error"]
    assert (
        "xml_field_collision"
        in parse_xml(
            '<x a="1" b="2"/>',
            {"fields": {"x.@a": "value", "x.@b": "value"}},
        )["error"]
    )
