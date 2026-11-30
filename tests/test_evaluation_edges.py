from typing import Literal

from parser_agent.contracts import (
    CoverageBinding,
    FieldConstraint,
    GrokLayer,
    GrokPattern,
    InitialInterpretation,
    Observation,
    ObservedValue,
    ParserBaseline,
    ParserDefinition,
    ParserResult,
    PipelineStage,
    RecordField,
)
from parser_agent.evaluation import (
    _broad_capture_names,
    _contract_issues,
    _internal_captures,
    analysis_contract_issues,
    assess_coverage,
    classify_change,
    evaluate_candidate,
    execute_parser,
    extraction_quality_issues,
    materialize_record,
    structured_value_probe,
)


def observed(
    name: str,
    value: str,
    confidence: Literal["observed", "inferred", "hypothesis"] = "observed",
) -> ObservedValue:
    return ObservedValue(
        value=value,
        proposed_name=name,
        meaning=name,
        confidence=confidence,
    )


def analysis(values: list[ObservedValue]) -> InitialInterpretation:
    return InitialInterpretation(summary="Event", observed_values=values, search_query="event")


def schema(names: list[str], required: bool = True) -> list[RecordField]:
    return [
        RecordField(name=name, category="dynamic", type="string", required=required, source=f"$.{name}")
        for name in names
    ]


def parser() -> ParserDefinition:
    return ParserDefinition(
        patterns=[
            GrokPattern(
                name="WORD",
                definition="[A-Za-z]+",
                description="Word",
                positive_examples=["event"],
                negative_examples=["123"],
            )
        ],
        layers=[GrokLayer(name="event", source="raw", pattern="%{WORD:msg_id}")],
    )


def binding(
    name: str,
    fields: list[str],
    relation: Literal["exact", "contains", "decomposes"] = "exact",
) -> CoverageBinding:
    return CoverageBinding(observed_name=name, record_fields=fields, relation=relation, reason="Test")


def test_analysis_and_materialize_record_cover_special_fields() -> None:
    values = [observed("msg_id", "event"), observed("msg_id", "missing")]
    assert analysis_contract_issues(analysis(values), "event") == [
        "duplicate_observed_field:msg_id",
        "observed_value_not_in_raw:msg_id",
    ]
    result = ParserResult(ok=True, captures={"msg_id": "event"})
    record_schema = [
        RecordField(name="residual", category="dynamic", type="string", required=False, source="$.residual"),
        RecordField(name="raw", category="dynamic", type="string", required=True, source="$"),
        *schema(["msg_id"]),
        RecordField(name="static", category="static", type="string", required=True, source="$.static"),
    ]
    record = materialize_record(
        result,
        record_schema,
        [FieldConstraint(field="static", equals="fixed", description="Static")],
        "raw-record",
    )
    assert record == {"raw": "raw-record", "msg_id": "event", "static": "fixed"}


def test_execute_pipeline_and_broad_capture_inspection_cover_all_modes() -> None:
    pipeline = ParserDefinition(
        kind="pipeline",
        stages=[PipelineStage(name="kv", codec="kv", source="raw")],
    )
    assert execute_parser(pipeline, "a=1").captures == {"a": "1"}
    inline = ParserDefinition(layers=[GrokLayer(name="raw", source="raw", pattern="(?<body>.*)")])
    assert _broad_capture_names(inline) == {"body"}
    grok_stage = ParserDefinition(
        kind="pipeline",
        stages=[
            PipelineStage(
                name="grok",
                codec="grok",
                source="raw",
                params={"pattern": "%{BODY:body}", "patterns": {"BODY": "[\\s\\S]+"}},
            ),
            PipelineStage(name="kv", codec="kv", source="stages.grok.fields.body"),
        ],
    )
    assert _broad_capture_names(grok_stage) == {"body"}
    assert _internal_captures(grok_stage) == {"body"}


def test_structured_probe_and_extraction_quality_edges() -> None:
    assert "json" not in structured_value_probe("{not-json")
    assert "ip:port" in structured_value_probe("10.0.0.1:443")
    assert (
        extraction_quality_issues(parser(), analysis([]), ParserResult(ok=False), schema(["msg_id"]), [], "event") == []
    )
    bindings = [binding("unknown", ["body"])]
    broad_parser = ParserDefinition(
        layers=[GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Za-z]+):(?<body>.*)")]
    )
    issues = extraction_quality_issues(
        broad_parser,
        analysis([observed("msg_id", "event")]),
        ParserResult(ok=True, captures={"msg_id": "event", "body": "payload"}),
        [*schema(["msg_id"]), *schema(["body"])],
        [],
        "eventpayload",
        bindings,
    )
    assert any(issue.code == "broad_capture_without_role" for issue in issues)


def test_coverage_binding_validation_codes() -> None:
    value_analysis = analysis([observed("msg_id", "event")])
    result = ParserResult(ok=True, captures={"msg_id": "event", "other": "other"})
    record_schema = schema(["msg_id", "other"])
    exact = binding("msg_id", ["msg_id"])
    report = assess_coverage(value_analysis, result, record_schema, [], "event", [exact, exact])
    codes = {issue.code for issue in report.issues}
    assert "duplicate_coverage_binding" in codes
    assert "binding_redundant_exact_match" in codes
    unknown = assess_coverage(value_analysis, result, record_schema, [], "event", [binding("unknown", ["msg_id"])])
    assert "binding_unknown_observed_value" in {issue.code for issue in unknown.issues}
    inferred_analysis = analysis([observed("msg_id", "event", confidence="inferred")])
    not_applicable = assess_coverage(inferred_analysis, result, record_schema, [], "event", [exact])
    assert "binding_not_applicable" in {issue.code for issue in not_applicable.issues}
    arity = assess_coverage(
        value_analysis, result, record_schema, [], "event", [binding("msg_id", ["msg_id", "other"])]
    )
    assert "binding_arity_mismatch" in {issue.code for issue in arity.issues}


def test_coverage_reused_fields_are_rejected_at_each_stage() -> None:
    values = [observed("first", "event"), observed("second", "event")]
    record_schema = schema(["first", "second", "shared"])
    result = ParserResult(ok=True, captures={"first": "event", "second": "event", "shared": "event"})
    bindings = [binding("first", ["shared"]), binding("second", ["shared"])]
    report = assess_coverage(analysis(values), result, record_schema, [], "event", bindings)
    assert "binding_field_reused" in {issue.code for issue in report.issues}
    direct_duplicate = analysis([observed("msg_id", "event"), observed("msg_id", "event")])
    direct_report = assess_coverage(
        direct_duplicate,
        ParserResult(ok=True, captures={"msg_id": "event"}),
        schema(["msg_id"]),
        [],
        "event",
    )
    assert "binding_field_reused" in {issue.code for issue in direct_report.issues}
    aliased = analysis([observed("msg_id", "event"), observed("alias", "event")])
    result = ParserResult(ok=True, captures={"msg_id": "event"})
    alias_report = assess_coverage(
        aliased,
        result,
        schema(["msg_id"]),
        [],
        "event",
        [binding("alias", ["msg_id"])],
    )
    assert "binding_field_reused" in {issue.code for issue in alias_report.issues}


def test_contract_issues_static_optional_and_dynamic_failures() -> None:
    definition = parser()
    record_schema = [
        RecordField(name="dynamic", category="dynamic", type="string", required=True, source="$.dynamic"),
        RecordField(name="static", category="static", type="string", required=True, source="$.static"),
        RecordField(name="optional", category="dynamic", type="string", required=False, source="$.optional"),
        RecordField(name="unstable", category="static", type="string", required=True, source="$.unstable"),
    ]
    results = [
        {"captures": {"extra": "x"}, "record": {"unstable": "one"}},
        {"captures": {}, "record": {"unstable": "two"}},
    ]
    issues = _contract_issues(definition, record_schema, results)
    assert "undeclared_output_capture:extra" in issues
    assert "unmaterialized_dynamic_field:dynamic" in issues
    assert "unmaterialized_static_field:static" in issues
    assert "unstable_static_field:unstable" in issues
    assert "unproven_optional_field:optional" in issues


def test_evaluate_candidate_empty_baseline_mismatch_and_pipeline_regression() -> None:
    empty = evaluate_candidate(parser(), [], [])
    assert not empty.ok
    assert "candidate_validation_failed" in empty.issues
    mismatched = evaluate_candidate(
        parser(),
        schema(["msg_id"]),
        [Observation(raw="event")],
        ParserBaseline(kind="pipeline"),
    )
    assert mismatched.issues == ["baseline_kind_mismatch"]
    stage = PipelineStage(name="kv", codec="kv", source="raw")
    pipeline = ParserDefinition(kind="pipeline", stages=[stage])
    pipeline_schema = [RecordField(name="a", category="dynamic", type="string", required=True, source="$.a")]
    baseline = ParserBaseline(
        kind="pipeline",
        stages=[stage],
        record_schema=pipeline_schema,
        observations=[Observation(raw="missing")],
    )
    regression = evaluate_candidate(pipeline, pipeline_schema, [Observation(raw="a=1")], baseline)
    assert not regression.ok
    assert "baseline_regression_failed" in regression.issues
    compatible = baseline.model_copy(
        update={
            "require_backward_compatibility": True,
            "observations": [Observation(raw="a=1")],
        }
    )
    assert evaluate_candidate(pipeline, pipeline_schema, [Observation(raw="a=1")], compatible).ok


def test_classify_change_covers_all_diff_outcomes() -> None:
    definition = parser()
    record_schema = schema(["msg_id"])
    assert classify_change(definition, record_schema, None) == "new_family"
    baseline = ParserBaseline(
        layers=definition.layers,
        patterns={"WORD": "[A-Za-z]+"},
        record_schema=record_schema,
    )
    assert classify_change(definition, [], baseline) == "new_variant"
    constrained = definition.model_copy(deep=True)
    constrained.constraints = [FieldConstraint(field="msg_id", equals="event", description="Stable")]
    assert classify_change(constrained, record_schema, baseline) == "new_variant"
    changed_pattern = definition.model_copy(deep=True)
    changed_pattern.patterns[0].definition = "[A-Z]+"
    assert classify_change(changed_pattern, record_schema, baseline) == "extend_layer"
    changed_layer = definition.model_copy(deep=True)
    changed_layer.layers[0].pattern = "%{WORD:other}"
    assert classify_change(changed_layer, record_schema, baseline) == "extend_layer"
    renamed_layer = definition.model_copy(deep=True)
    renamed_layer.layers[0].name = "renamed"
    assert classify_change(renamed_layer, record_schema, baseline) == "new_variant"
    stage = PipelineStage(name="kv", codec="kv", source="raw")
    pipeline_baseline = ParserBaseline(kind="pipeline", stages=[stage], record_schema=record_schema)
    changed_stage = ParserDefinition(
        kind="pipeline",
        stages=[PipelineStage(name="kv", codec="kv", source="raw", params={"pair_separator": ";"})],
    )
    assert classify_change(changed_stage, record_schema, pipeline_baseline) == "extend_layer"
    renamed_stage = ParserDefinition(
        kind="pipeline",
        stages=[PipelineStage(name="renamed", codec="kv", source="raw")],
    )
    assert classify_change(renamed_stage, record_schema, pipeline_baseline) == "new_variant"
    two_stages = ParserDefinition(
        kind="pipeline",
        stages=[
            PipelineStage(name="kv", codec="kv", source="raw", params={"pair_separator": ";"}),
            PipelineStage(name="json", codec="json", source="stages.kv.fields.a"),
        ],
    )
    assert classify_change(two_stages, record_schema, pipeline_baseline) == "new_variant"
