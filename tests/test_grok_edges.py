from typing import Literal

import pytest

from parser_agent.contracts import (
    FieldConstraint,
    GrokLayer,
    GrokPattern,
    Observation,
    ParserBaseline,
    ParserResult,
    RecordField,
)
from parser_agent.parsing.grok import (
    compile_grok,
    evaluate_candidate,
    evaluate_observations,
    execute_parser,
    execute_pattern,
    run_grok,
    validate_patterns,
    validate_result,
)


def pattern(name: str = "WORD", definition: str = "[A-Za-z]+") -> GrokPattern:
    return GrokPattern(
        name=name,
        definition=definition,
        description="Word",
        positive_examples=["event"],
        negative_examples=["123"],
    )


def schema(
    name: str = "msg_id",
    category: Literal["static", "dynamic"] = "dynamic",
    required: bool = True,
) -> list[RecordField]:
    return [RecordField(name=name, category=category, type="string", required=required, source=f"$.{name}")]


def test_grok_compile_expansion_unknown_invalid_and_cyclic() -> None:
    with pytest.raises(ValueError, match="grok_expanded_length_exceeded"):
        compile_grok("x" * 100_001, {})
    with pytest.raises(ValueError, match="unknown_grok_pattern"):
        compile_grok("%{MISSING}", {})
    with pytest.raises(ValueError, match="invalid_grok_regex"):
        compile_grok("[", {})
    with pytest.raises(ValueError, match="grok_reference_depth_exceeded"):
        compile_grok("%{A}", {"A": "%{A}"})
    assert "input_too_large" in run_grok("x", "A" * 1_000_001, {})["error"]
    assert run_grok("[", "value", {})["ok"] is False
    assert "no_match" in run_grok("expected", "other", {})["error"]
    assert execute_pattern("WORD", "event", {"WORD": "[A-Za-z]+"})["captures"] == {}


def test_grok_pattern_validation_all_issue_types() -> None:
    invalid = GrokPattern(name="BAD", definition="[", description="Bad")
    assert any(issue.startswith("invalid_pattern") for issue in validate_patterns([invalid]))
    missing = GrokPattern(name="EMPTY", definition="x", description="Empty")
    issues = validate_patterns([missing])
    assert "missing_positive_examples:EMPTY" in issues
    assert "missing_negative_examples:EMPTY" in issues
    positive = pattern()
    positive.positive_examples = ["123"]
    assert any(issue.startswith("positive_example_failed") for issue in validate_patterns([positive]))
    negative = pattern()
    negative.negative_examples = ["event"]
    assert "negative_example_matched:WORD:'event'" in validate_patterns([negative])


def test_grok_layer_source_and_residual_errors() -> None:
    assert (
        "too_many_stages"
        in execute_parser([GrokLayer(name="raw", source="raw", pattern="x") for _ in range(9)], {}, "x")["error"]
    )
    assert "invalid_arguments" in execute_parser([], {}, "x")["error"]
    assert "invalid_source" in execute_parser([GrokLayer(name="raw", source="other", pattern="x")], {}, "x")["error"]
    layers = [
        GrokLayer(name="first", source="raw", pattern="(?<payload>x)"),
        GrokLayer(name="second", source="payload", pattern="x"),
    ]
    assert execute_parser(layers, {}, "x")["ok"] is True
    missing = [GrokLayer(name="first", source="raw", pattern="x"), *layers[1:]]
    assert "missing_source_capture" in execute_parser(missing, {}, "x")["error"]
    failed = [GrokLayer(name="first", source="raw", pattern="y"), layers[1]]
    assert execute_parser(failed, {}, "x")["failed_layer"] == "first"
    next_missing = [GrokLayer(name="first", source="raw", pattern="(?<other>x)"), layers[1]]
    assert "missing_source_capture:payload" in execute_parser(next_missing, {}, "x")["error"]
    residual = [GrokLayer(name="first", source="raw", pattern="(?<payload>x)y")]
    assert execute_parser(residual, {}, "xy")["ok"] is True


def test_grok_validate_result_types_ranges_constraints_and_residual() -> None:
    schema_values = [
        RecordField(name="static", category="static", type="string", required=True, source="$.static"),
        RecordField(name="required", category="dynamic", type="string", required=True, source="$.required"),
        RecordField(name="number", category="dynamic", type="integer", required=True, source="$.number"),
        RecordField(name="ip", category="dynamic", type="ipv4", required=True, source="$.ip"),
        RecordField(name="pri", category="dynamic", type="integer", required=True, source="$.pri"),
        RecordField(name="src_port", category="dynamic", type="integer", required=True, source="$.src_port"),
    ]
    result = ParserResult(
        ok=False,
        error="failed",
        captures={"number": "not-int", "ip": "not-ip", "pri": "192", "src_port": "65536"},
        residual="rest",
    )
    constraints = [FieldConstraint(field="static", equals="fixed", description="Static")]
    validation = validate_result(result, schema_values, constraints)
    assert "parser:failed" in validation["issues"]
    assert "missing_required_field:required" in validation["issues"]
    assert "invalid_integer:number:actual=not-int" in validation["issues"]
    assert "invalid_ip:ip:actual=not-ip" in validation["issues"]
    assert "invalid_pri_range:pri:actual=192:expected=0..191" in validation["issues"]
    assert "invalid_port_range:src_port:actual=65536:expected=0..65535" in validation["issues"]
    assert "nonempty_residual" in validation["issues"]
    assert validation["captures"]["static"] == "fixed"
    constrained = ParserResult(ok=True, captures={"static": "other", "mode": "bad"})
    rules = [
        FieldConstraint(field="static", equals="fixed", description="Stable"),
        FieldConstraint(
            field="mode",
            equals="bad",
            allowed_when={"static": ["fixed"]},
            required_when={"static": ["fixed"]},
            description="Mode",
        ),
    ]
    issues = validate_result(constrained, [], rules)["issues"]
    assert "value_mismatch:static" in issues[0]
    assert "forbidden_field:mode" in issues[1]
    assert (
        "missing_conditional_field:mode"
        in validate_result(
            ParserResult(ok=True, captures={"static": "fixed"}),
            [],
            rules,
        )["issues"]
    )


def test_grok_evaluate_empty_observation_and_baseline_regression() -> None:
    empty = Observation.model_construct(raw="")
    result = evaluate_observations([], {}, [], [empty])
    assert result["results"][0]["ok"] is False
    layers = [GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Za-z]+)")]
    record_schema = schema()
    baseline = ParserBaseline(
        layers=layers,
        record_schema=record_schema,
        observations=[Observation(raw="event")],
    )
    assert evaluate_candidate(layers, {}, record_schema, [Observation(raw="event")], baseline)["ok"] is True
    baseline.observations = [Observation(raw="123")]
    assert evaluate_candidate(layers, {}, record_schema, [Observation(raw="event")], baseline)["ok"] is False


def test_candidate_is_executed_on_all_baseline_history() -> None:
    record_schema = schema()
    baseline = ParserBaseline(
        layers=[GrokLayer(name="event", source="raw", pattern="event")],
        require_backward_compatibility=True,
        record_schema=record_schema,
        observations=[Observation(raw="event"), Observation(raw="another")],
    )
    candidate_layers = [GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Za-z]+)")]
    result = evaluate_candidate(
        candidate_layers,
        {},
        record_schema,
        [Observation(raw="current")],
        baseline,
    )
    assert result["ok"] is True
    assert len(result["baseline"]["results"]) == 2


def test_new_variant_may_specialize_while_previous_parser_keeps_its_evidence() -> None:
    record_schema = schema()
    baseline = ParserBaseline(
        layers=[GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Za-z]+)")],
        record_schema=record_schema,
        observations=[Observation(raw="event")],
    )
    result = evaluate_candidate(
        [GrokLayer(name="event", source="raw", pattern="(?<msg_id>47)")],
        {},
        record_schema,
        [Observation(raw="47")],
        baseline,
    )
    assert result["ok"] is True
    assert result["baseline"]["ok"] is True
