import pytest
from langgraph.errors import GraphRecursionError
from temporalio.exceptions import ApplicationError
from pydantic import ValidationError
from unittest.mock import patch

from parser_agent.contracts import (
    FieldConstraint,
    GrokLayer,
    GrokPattern,
    Observation,
    ParserBaseline,
    ParserDefinition,
    RecordField,
)
from parser_agent.evaluation import classify_change, evaluate_candidate, locate_value
from parser_agent import tools as agent_tools
from parser_agent.llm import invoke_json
from parser_agent.contracts import InitialInterpretation


def protocol_parser(definition):
    return ParserDefinition(
        patterns=[GrokPattern(
            name="PROTOCOL",
            definition=definition,
            description="Transport or network protocol",
            positive_examples=["tcp", "udp", "icmp"],
            negative_examples=["xyz"],
        )],
        layers=[GrokLayer(name="protocol", source="raw", pattern="%{PROTOCOL:protocol}")],
    )


def test_protocol_extension_is_classified_by_diff_and_regression():
    previous = protocol_parser("tcp|udp")
    current = protocol_parser("tcp|udp|icmp")
    schema = [RecordField(
        name="protocol", category="dynamic", type="string", required=True, source="$.protocol"
    )]
    baseline = ParserBaseline(
        layers=previous.layers,
        patterns={"PROTOCOL": "tcp|udp"},
        record_schema=schema,
        observations=[Observation(raw="tcp"), Observation(raw="udp")],
    )
    report = evaluate_candidate(
        current,
        schema,
        [Observation(raw="icmp", expected={"protocol": "icmp"})],
        baseline,
    )
    assert report.ok, report.model_dump_json()
    assert classify_change(current, schema, baseline) == "extend_layer"


def test_schema_change_is_new_variant_not_atom_extension():
    previous = protocol_parser("tcp|udp")
    current = protocol_parser("tcp|udp|icmp")
    baseline = ParserBaseline(
        layers=previous.layers,
        patterns={"PROTOCOL": "tcp|udp"},
        record_schema=[],
        observations=[Observation(raw="tcp")],
    )
    schema = [RecordField(
        name="protocol", category="dynamic", type="string", required=True, source="$.protocol"
    )]
    assert classify_change(current, schema, baseline) == "new_variant"


def test_optional_field_must_be_proven_but_not_present_everywhere():
    parser = ParserDefinition(
        patterns=[GrokPattern(
            name="WORD", definition="[A-Za-z]+", description="Word",
            positive_examples=["hello"], negative_examples=["123"],
        )],
        layers=[GrokLayer(
            name="text", source="raw",
            pattern="%{WORD:required_value}(?: %{WORD:optional_value})?",
        )],
    )
    schema = [
        RecordField(name="required_value", category="dynamic", type="string", required=True, source="$.required_value"),
        RecordField(name="optional_value", category="dynamic", type="string", required=False, source="$.optional_value"),
    ]
    report = evaluate_candidate(parser, schema, [Observation(raw="hello"), Observation(raw="hello world")])
    assert report.ok, report.model_dump_json()
    assert report.candidate[1]["record"]["optional_value"] == "world"


def test_optional_field_without_any_evidence_is_rejected():
    parser = ParserDefinition(layers=[GrokLayer(
        name="literal", source="raw", pattern="hello",
    )])
    schema = [RecordField(
        name="optional_value", category="dynamic", type="string", required=False, source="$.optional_value"
    )]
    report = evaluate_candidate(parser, schema, [Observation(raw="hello")])
    assert not report.ok
    assert "unproven_optional_field:optional_value" in report.issues


def test_static_equals_is_materialized_without_capture():
    parser = ParserDefinition(layers=[GrokLayer(
        name="literal", source="raw", pattern="EVENT",
    )])
    schema = [RecordField(
        name="msg_id", category="static", type="string", required=True, source="$.msg_id"
    )]
    parser.constraints = [FieldConstraint(
        field="msg_id", equals="EVENT", description="Static family key",
    )]
    report = evaluate_candidate(parser, schema, [Observation(raw="EVENT")])
    assert report.ok, report.model_dump_json()
    assert report.candidate[0]["record"]["msg_id"] == "EVENT"


def test_locate_value_tool_executes_without_name_collision():
    result = agent_tools.locate_value.invoke({"raw": "a=1", "value": "1"})
    assert result == {
        "ok": True,
        "value": "1",
        "occurrences": [{"start": 2, "end": 3}],
        "ambiguous": False,
    }


def test_offsets_are_computed_deterministically():
    assert [item.model_dump() for item in locate_value("a=1 b=1", "1")] == [
        {"start": 2, "end": 3},
        {"start": 6, "end": 7},
    ]
    assert locate_value("raw", "missing") == []


def test_taxonomy_names_are_not_valid_parser_fields():
    with pytest.raises(ValidationError):
        RecordField(
            name="source.ip", category="dynamic", type="string", required=True, source="$.source_ip"
        )
    with pytest.raises(ValidationError):
        RecordField(
            name="@timestamp", category="dynamic", type="string", required=True, source="$.timestamp"
        )


def test_agent_recursion_limit_is_non_retryable():
    class ExhaustedAgent:
        def invoke(self, input, config=None):
            raise GraphRecursionError("limit")

    with patch("parser_agent.llm.create_agent", return_value=ExhaustedAgent()):
        with pytest.raises(ApplicationError) as error:
            invoke_json(object(), "system", "human", InitialInterpretation, "review")
    assert error.value.non_retryable
