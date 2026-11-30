import json
import sqlite3
from pathlib import Path
from typing import Any, NoReturn, cast
from unittest.mock import patch

import pytest
from langchain_core.language_models import BaseChatModel
from langgraph.errors import GraphRecursionError
from pydantic import ValidationError
from temporalio.exceptions import ApplicationError

from parser_agent import tools as agent_tools
from parser_agent.activities.decision import DecisionActivity
from parser_agent.activities.verification import VerificationActivity
from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    CoverageBinding,
    CoverageIssue,
    CoverageReport,
    FamilyDescription,
    FieldConstraint,
    GrokLayer,
    GrokPattern,
    InitialInterpretation,
    Observation,
    ObservedValue,
    ParserBaseline,
    ParserCandidate,
    ParserDefinition,
    ParserDescription,
    ParserResult,
    RawObservation,
    RecordField,
    SemanticSpecification,
    StructureLayer,
)
from parser_agent.evaluation import (
    assess_coverage,
    classify_change,
    evaluate_candidate,
    locate_value,
    structured_value_probe,
)
from parser_agent.indexing import SemanticIndex
from parser_agent.llm import invoke_json
from parser_agent.parsing.grok import compile_grok
from parser_agent.registry import Registry


def protocol_parser(definition: str) -> ParserDefinition:
    return ParserDefinition(
        patterns=[
            GrokPattern(
                name="PROTOCOL",
                definition=definition,
                description="Transport or network protocol",
                positive_examples=["tcp", "udp", "icmp"],
                negative_examples=["xyz"],
            )
        ],
        layers=[GrokLayer(name="protocol", source="raw", pattern="%{PROTOCOL:protocol}")],
    )


def test_protocol_extension_is_classified_by_diff_and_regression() -> None:
    previous = protocol_parser("tcp|udp")
    current = protocol_parser("tcp|udp|icmp")
    schema = [RecordField(name="protocol", category="dynamic", type="string", required=True, source="$.protocol")]
    baseline = ParserBaseline(
        layers=previous.layers,
        patterns={"PROTOCOL": "tcp|udp"},
        require_backward_compatibility=True,
        record_schema=schema,
        observations=[Observation(raw="tcp"), Observation(raw="udp"), Observation(raw="icmp")],
    )
    report = evaluate_candidate(
        current,
        schema,
        [Observation(raw="icmp", expected={"protocol": "icmp"})],
        baseline,
    )
    assert report.ok, report.model_dump_json()
    assert classify_change(current, schema, baseline) == "extend_layer"


def test_schema_change_is_new_variant_not_atom_extension() -> None:
    previous = protocol_parser("tcp|udp")
    current = protocol_parser("tcp|udp|icmp")
    baseline = ParserBaseline(
        layers=previous.layers,
        patterns={"PROTOCOL": "tcp|udp"},
        record_schema=[],
        observations=[Observation(raw="tcp")],
    )
    schema = [RecordField(name="protocol", category="dynamic", type="string", required=True, source="$.protocol")]
    assert classify_change(current, schema, baseline) == "new_variant"


def test_optional_field_must_be_proven_but_not_present_everywhere() -> None:
    parser = ParserDefinition(
        patterns=[
            GrokPattern(
                name="WORD",
                definition="[A-Za-z]+",
                description="Word",
                positive_examples=["hello"],
                negative_examples=["123"],
            )
        ],
        layers=[
            GrokLayer(
                name="text",
                source="raw",
                pattern="%{WORD:required_value}(?: %{WORD:optional_value})?",
            )
        ],
    )
    schema = [
        RecordField(name="required_value", category="dynamic", type="string", required=True, source="$.required_value"),
        RecordField(
            name="optional_value", category="dynamic", type="string", required=False, source="$.optional_value"
        ),
    ]
    report = evaluate_candidate(parser, schema, [Observation(raw="hello"), Observation(raw="hello world")])
    assert report.ok, report.model_dump_json()
    assert report.candidate[1]["record"]["optional_value"] == "world"


def test_optional_field_without_any_evidence_is_rejected() -> None:
    parser = ParserDefinition(
        layers=[
            GrokLayer(
                name="literal",
                source="raw",
                pattern="hello",
            )
        ]
    )
    schema = [
        RecordField(name="optional_value", category="dynamic", type="string", required=False, source="$.optional_value")
    ]
    report = evaluate_candidate(parser, schema, [Observation(raw="hello")])
    assert not report.ok
    assert "unproven_optional_field:optional_value" in report.issues


def test_static_equals_is_materialized_without_capture() -> None:
    parser = ParserDefinition(
        layers=[
            GrokLayer(
                name="literal",
                source="raw",
                pattern="EVENT",
            )
        ]
    )
    schema = [RecordField(name="msg_id", category="static", type="string", required=True, source="$.msg_id")]
    parser.constraints = [
        FieldConstraint(
            field="msg_id",
            equals="EVENT",
            description="Static family key",
        )
    ]
    report = evaluate_candidate(parser, schema, [Observation(raw="EVENT")])
    assert report.ok, report.model_dump_json()
    assert report.candidate[0]["record"]["msg_id"] == "EVENT"


def test_locate_value_tool_executes_without_name_collision() -> None:
    result = agent_tools.locate_value.invoke({"raw": "a=1", "value": "1"})
    assert result == {
        "ok": True,
        "value": "1",
        "occurrences": [{"start": 2, "end": 3}],
        "ambiguous": False,
    }


def test_offsets_are_computed_deterministically() -> None:
    assert [item.model_dump() for item in locate_value("a=1 b=1", "1")] == [
        {"start": 2, "end": 3},
        {"start": 6, "end": 7},
    ]
    assert locate_value("raw", "missing") == []


def test_taxonomy_names_are_not_valid_parser_fields() -> None:
    with pytest.raises(ValidationError):
        RecordField(name="source.ip", category="dynamic", type="string", required=True, source="$.source_ip")
    with pytest.raises(ValidationError):
        RecordField(name="@timestamp", category="dynamic", type="string", required=True, source="$.timestamp")


def test_agent_recursion_limit_is_non_retryable() -> None:
    class ExhaustedAgent:
        def invoke(self, input: Any, config: Any = None) -> NoReturn:
            raise GraphRecursionError("limit")

    with (
        patch("parser_agent.llm.create_agent", return_value=ExhaustedAgent()),
        pytest.raises(ApplicationError) as error,
    ):
        invoke_json(cast(BaseChatModel, object()), "system", "human", InitialInterpretation, "review")
    assert error.value.non_retryable


def test_embedding_search_filters_model_and_rejects_dimension_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE parser_families (family_id TEXT, revision INTEGER, "
        "family_description_json TEXT, parser_description_json TEXT)"
    )
    connection.execute("INSERT INTO parser_families VALUES ('family', 1, '{}', '{}')")
    index = SemanticIndex(connection)
    monkeypatch.setenv("EMBED_API_MODEL", "new-model")
    monkeypatch.setenv("EMBED_API_BASE_URL", "http://unused")
    monkeypatch.setenv("EMBED_API_KEY", "unused")
    monkeypatch.setattr(index, "_encode", lambda text: [1.0, 0.0])
    connection.execute(
        "INSERT INTO semantic_embeddings VALUES ('family:family@1', 'old-model', '', '', ?)",
        (json.dumps([1.0, 0.0]),),
    )
    assert index.search("query").candidates == []
    connection.execute(
        "INSERT INTO semantic_embeddings VALUES ('family:family@1', 'new-model', '', '', ?) "
        "ON CONFLICT(entity_id) DO UPDATE SET model_name=excluded.model_name, vector_json=excluded.vector_json",
        (json.dumps([1.0, 0.0]),),
    )
    assert len(index.search("query").candidates) == 1
    connection.execute(
        "UPDATE semantic_embeddings SET vector_json=? WHERE entity_id='family:family@1'",
        (json.dumps([1.0, 0.0, 0.0]),),
    )
    with pytest.raises(ValueError, match="embedding_dimension_mismatch"):
        index.search("query")
    connection.close()


def test_grok_expansion_size_is_capped_before_regex_compilation() -> None:
    patterns = {"P0": "x"}
    for index in range(1, 20):
        patterns[f"P{index}"] = f"%{{P{index - 1}}}%{{P{index - 1}}}"
    with pytest.raises(ValueError, match="grok_expanded_length_exceeded"):
        compile_grok("%{P19}", patterns)


def test_ambiguous_family_is_unknown_not_poison_record() -> None:
    references = [CandidateReference(family_id=name, revision=1) for name in ("a", "b")]
    evidence = [
        CandidateEvidence(
            candidate=reference,
            matched=True,
            parser_result=ParserResult(ok=True),
            coverage=CoverageReport(ok=True),
        )
        for reference in references
    ]
    decision = DecisionActivity().run(
        RawObservation(raw="record"),
        InitialInterpretation(summary="event", search_query="event"),
        evidence,
    )
    assert decision.kind == "unknown"
    assert "Multiple families" in decision.reason


def test_unmatched_candidates_route_to_react_research_without_score_heuristics() -> None:
    evidence = CandidateEvidence(
        candidate=CandidateReference(family_id="existing", revision=1, score=0.9),
        matched=False,
        parser_result=ParserResult(ok=False, error="no_match", failed_layer="envelope"),
        coverage=CoverageReport(ok=False),
        record={"raw": "record", "msg_id": "106100"},
        validation_issues=["parser:no_match"],
    )
    interpretation = InitialInterpretation(
        summary="Existing event with unresolved grammar",
        stable_identifiers=["ASA-5-106100"],
        identifiers=["%ASA-5-106100"],
        uncertainties=["Timestamp has no explicit timezone"],
        search_query="ASA 106100",
    )
    decision = DecisionActivity().run(RawObservation(raw="record"), interpretation, [evidence])
    assert decision.kind == "research"
    assert decision.baseline is None
    evidence.parser_result.captures["partial"] = "value"
    decision = DecisionActivity().run(RawObservation(raw="record"), interpretation, [evidence])
    assert decision.kind == "research"


def test_required_contract_change_routes_to_variant_despite_unrelated_uncertainties() -> None:
    reference = CandidateReference(family_id="family", revision=1)
    evidence = CandidateEvidence(
        candidate=reference,
        matched=False,
        parser_result=ParserResult(ok=True, captures={"severity": "4"}),
        coverage=CoverageReport(
            ok=False,
            covered_fields=["action"],
            issues=[
                CoverageIssue(
                    code="required_output_contract_mismatch",
                    field="severity",
                    message="Required observed value is optional in the stored schema",
                )
            ],
        ),
    )
    interpretation = InitialInterpretation(
        summary="Known event with an unrelated uncertainty",
        uncertainties=["Opaque trailing token has no established meaning"],
        search_query="known event",
    )
    decision = DecisionActivity().run(RawObservation(raw="record"), interpretation, [evidence])
    assert decision.kind == "new_variant"
    assert decision.baseline == reference
    evidence.coverage.issues.append(
        CoverageIssue(
            code="uncovered_observed_field",
            field="opaque_token",
            message="An observed value is not materialized",
        )
    )
    decision = DecisionActivity().run(RawObservation(raw="record"), interpretation, [evidence])
    assert decision.kind == "research"


def anchor_candidate(anchor: str, dispatch: str, prefix: str = "") -> ParserCandidate:
    parser = ParserDefinition(
        patterns=[
            GrokPattern(
                name="ANCHOR",
                definition=anchor,
                description="Stable event key",
                positive_examples=[anchor],
                negative_examples=["DIFFERENT"],
            )
        ],
        layers=[GrokLayer(name="event", source="raw", pattern=f"{prefix}%{{ANCHOR:msg_id}}")],
    )
    return ParserCandidate(
        parser=parser,
        observations=[Observation(raw=f"{prefix}{anchor}", expected={"msg_id": anchor})],
        family_description=FamilyDescription(
            summary="Anchor event",
            event_semantics="Anchor event",
            envelope_and_payload="Raw anchor",
            dispatch=dispatch,
            applicability="Anchor records",
            exclusions="Other anchors",
        ),
        parser_description=ParserDescription(
            summary="Anchor parser",
            input_contract="Raw anchor",
            layering="One layer",
            output_contract="msg_id",
            revision_reason="Anchor validation",
            regression_and_limitations="No baseline",
        ),
    )


def anchor_specification() -> SemanticSpecification:
    return SemanticSpecification(
        essence="Anchor event",
        structure=[StructureLayer(path="$.msg_id", format="string", role="value", confidence="observed")],
        record_schema=[RecordField(name="msg_id", category="dynamic", type="string", required=True, source="$.msg_id")],
    )


def test_payload_anchor_coherence_accepts_matching_anchor_and_rejects_mismatch(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = VerificationActivity(registry)
    observation = RawObservation(raw="EXPECTED")
    analysis = InitialInterpretation(
        summary="Expected event",
        stable_identifiers=["EXPECTED"],
        observed_values=[
            ObservedValue(
                value="EXPECTED",
                proposed_name="msg_id",
                meaning="Stable event key",
                confidence="observed",
            )
        ],
        search_query="expected",
    )
    valid = activity.run(observation, analysis, anchor_candidate("EXPECTED", "EXPECTED"), anchor_specification())
    assert valid.ok, valid.model_dump_json()
    missing = activity.run(observation, analysis, anchor_candidate("OTHER", "OTHER"), anchor_specification())
    assert not missing.ok
    assert "payload_anchor_missing:EXPECTED" in missing.issues
    unpinned = anchor_candidate("EXPECTED", "EXPECTED")
    unpinned.parser.patterns[0].definition = "[\\s\\S]+"
    unpinned.parser.patterns[0].negative_examples = [""]
    unpinned_report = activity.run(observation, analysis, unpinned, anchor_specification())
    assert not unpinned_report.ok
    assert "payload_anchor_missing:EXPECTED" in unpinned_report.issues
    incoherent = activity.run(observation, analysis, anchor_candidate("EXPECTED", "OTHER"), anchor_specification())
    assert not incoherent.ok
    assert "payload_anchor_incoherent:EXPECTED" in incoherent.issues
    registry.close()


def test_payload_anchor_accepts_constrained_identifier_alias(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = VerificationActivity(registry)
    analysis = InitialInterpretation(
        summary="ASA event",
        stable_identifiers=["%ASA-4-106100"],
        observed_values=[
            ObservedValue(
                value="106100",
                proposed_name="msg_id",
                meaning="Stable event key",
                confidence="observed",
            )
        ],
        search_query="ASA 106100",
    )
    valid = anchor_candidate("106100", "msg_id 106100", prefix="%ASA-4-")
    valid.parser.constraints = [
        FieldConstraint(
            field="msg_id",
            equals="106100",
            description="Stable event key",
        )
    ]
    report = activity.run(
        RawObservation(raw="%ASA-4-106100"),
        analysis,
        valid,
        anchor_specification(),
    )
    assert report.ok, report.model_dump_json()
    invalid = valid.model_copy(deep=True)
    invalid.family_description.dispatch = "msg_id 106023"
    report = activity.run(
        RawObservation(raw="%ASA-4-106100"),
        analysis,
        invalid,
        anchor_specification(),
    )
    assert not report.ok
    assert "payload_anchor_incoherent:%ASA-4-106100" in report.issues
    registry.close()


def coverage_analysis(name: str, value: str) -> InitialInterpretation:
    return InitialInterpretation(
        summary="Observed event",
        observed_values=[
            ObservedValue(
                value=value,
                proposed_name=name,
                meaning=f"Meaning of {name}",
                confidence="observed",
            )
        ],
        search_query="observed event",
    )


def coverage_schema(names: list[str], required: bool = True) -> list[RecordField]:
    return [
        RecordField(
            name=name,
            category="dynamic",
            type="string",
            required=required,
            source=f"$.{name}",
        )
        for name in names
    ]


def quality_parser() -> ParserDefinition:
    return ParserDefinition(
        patterns=[
            GrokPattern(
                name="EVENT_ID",
                definition="EVENT",
                description="Stable event identifier",
                positive_examples=["EVENT"],
                negative_examples=["OTHER"],
            ),
            GrokPattern(
                name="BODY",
                definition="[\\s\\S]+",
                description="Unbounded body",
                positive_examples=["anything"],
                negative_examples=[""],
            ),
        ],
        layers=[
            GrokLayer(
                name="event",
                source="raw",
                pattern="%{EVENT_ID:msg_id}:%{BODY:body}",
            )
        ],
    )


def test_opaque_analysis_cannot_complete_a_catchall_parser() -> None:
    analysis = coverage_analysis("body", "anything")
    analysis.observed_values[0].parser_requirement = "free_text"
    report = evaluate_candidate(
        quality_parser(),
        coverage_schema(["msg_id", "body"]),
        [Observation(raw="EVENT:anything")],
        analysis=analysis,
        analysis_raw="EVENT:anything",
    )
    assert not report.ok
    assert "extraction_quality:opaque_analysis:" in report.issues
    coverage = report.candidate[0]["coverage"]
    assert "opaque_analysis" in {issue["code"] for issue in coverage["issues"]}


def test_broad_capture_requires_an_observed_role() -> None:
    report = evaluate_candidate(
        quality_parser(),
        coverage_schema(["msg_id", "body"]),
        [Observation(raw="EVENT:free")],
        analysis=coverage_analysis("msg_id", "EVENT"),
        analysis_raw="EVENT:free",
    )
    assert not report.ok
    assert "extraction_quality:broad_capture_without_role:body" in report.issues


def test_structured_terminal_value_is_rejected_but_small_opaque_text_is_allowed() -> None:
    nested = '{"source":"10.0.0.1","port":443}'
    analysis = coverage_analysis("msg_id", "EVENT")
    analysis.observed_values.append(
        ObservedValue(
            value=nested,
            proposed_name="body",
            meaning="Nested JSON payload",
            confidence="observed",
            parser_requirement="free_text",
        )
    )
    report = evaluate_candidate(
        quality_parser(),
        coverage_schema(["msg_id", "body"]),
        [Observation(raw=f"EVENT:{nested}")],
        analysis=analysis,
        analysis_raw=f"EVENT:{nested}",
    )
    assert not report.ok
    assert "extraction_quality:structured_terminal_value:body" in report.issues
    assert "ip:port" in structured_value_probe("10.0.0.1:443")
    analysis.observed_values[1].value = "free"
    valid = evaluate_candidate(
        quality_parser(),
        coverage_schema(["msg_id", "body"]),
        [Observation(raw="EVENT:free")],
        analysis=analysis,
        analysis_raw="EVENT:free",
    )
    assert valid.ok, valid.model_dump_json()


def test_verbatim_full_raw_capture_is_not_a_terminal_broad_capture() -> None:
    parser = ParserDefinition(
        layers=[
            GrokLayer(
                name="raw",
                source="raw",
                pattern="(?<raw_message>[\\s\\S]+)",
            )
        ],
        constraints=[
            FieldConstraint(
                field="msg_id",
                equals="EVENT",
                description="Stable event id",
            )
        ],
    )
    schema = [
        RecordField(
            name="raw_message",
            category="dynamic",
            type="string",
            required=True,
            source="$",
        ),
        RecordField(
            name="msg_id",
            category="static",
            type="string",
            required=True,
            source="$.msg_id",
        ),
    ]
    report = evaluate_candidate(
        parser,
        schema,
        [Observation(raw="EVENT:free")],
        analysis=coverage_analysis("msg_id", "EVENT"),
        analysis_raw="EVENT:free",
    )
    assert report.ok, report.model_dump_json()


def test_new_candidate_reuses_applicable_bindings_and_drops_stale_targets() -> None:
    parser = ParserDefinition(
        patterns=[
            GrokPattern(
                name="DECIMAL",
                definition="[0-9]+",
                description="Unsigned decimal",
                positive_examples=["132"],
                negative_examples=["abc"],
            )
        ],
        layers=[
            GrokLayer(
                name="priority",
                source="raw",
                pattern="<%{DECIMAL:syslog_priority}>",
            )
        ],
    )
    bindings = [
        CoverageBinding(
            observed_name="syslog_priority",
            record_fields=["syslog_priority"],
            relation="contains",
            reason="The normalized priority is the numeric component inside angle brackets",
        ),
        CoverageBinding(
            observed_name="device_ip",
            record_fields=["retired_host_name"],
            relation="exact",
            reason="Stale binding from the previous schema",
        ),
    ]
    report = evaluate_candidate(
        parser,
        coverage_schema(["syslog_priority"]),
        [Observation(raw="<132>")],
        analysis=coverage_analysis("syslog_priority", "<132>"),
        analysis_raw="<132>",
        coverage_bindings=bindings,
    )
    assert report.ok, report.model_dump_json()
    coverage = report.candidate[0]["coverage"]
    assert coverage["covered_fields"] == ["syslog_priority"]
    assert [binding["observed_name"] for binding in coverage["bindings"]] == ["syslog_priority"]
    assert report.candidate[0]["record"]["syslog_priority"] == "132"


def test_exact_binding_accepts_semantic_alias_with_equal_value() -> None:
    report = assess_coverage(
        coverage_analysis("access_decision", "denied"),
        ParserResult(ok=True, captures={"action": "denied"}),
        coverage_schema(["action"]),
        [],
        "denied",
        [
            CoverageBinding(
                observed_name="access_decision",
                record_fields=["action"],
                relation="exact",
                reason="Both names denote the access-control verdict",
            )
        ],
    )
    assert report.ok, report.model_dump_json()
    assert report.covered_fields == ["action"]


def test_binding_value_mismatch_and_required_mismatch_are_rejected() -> None:
    binding = CoverageBinding(
        observed_name="access_decision",
        record_fields=["action"],
        relation="exact",
        reason="Both names denote the access-control verdict",
    )
    mismatch = assess_coverage(
        coverage_analysis("access_decision", "denied"),
        ParserResult(ok=True, captures={"action": "permitted"}),
        coverage_schema(["action"]),
        [],
        "denied",
        [binding],
    )
    assert not mismatch.ok
    assert "binding_value_mismatch" in {issue.code for issue in mismatch.issues}
    optional = assess_coverage(
        coverage_analysis("access_decision", "denied"),
        ParserResult(ok=True, captures={"action": "denied"}),
        coverage_schema(["action"], required=False),
        [],
        "denied",
        [binding],
    )
    assert not optional.ok
    assert "required_output_contract_mismatch" in {issue.code for issue in optional.issues}


def test_contains_and_decomposition_require_all_actual_components() -> None:
    contains = assess_coverage(
        coverage_analysis("asa_event_token", "%ASA-4-106100"),
        ParserResult(ok=True, captures={"asa_message_id": "106100"}),
        coverage_schema(["asa_message_id"]),
        [],
        "%ASA-4-106100",
        [
            CoverageBinding(
                observed_name="asa_event_token",
                record_fields=["asa_message_id"],
                relation="contains",
                reason="The message identifier is an explicit component of the event token",
            )
        ],
    )
    assert contains.ok, contains.model_dump_json()
    analysis = coverage_analysis("hash_pair", "[0x6921d058, 0x00000000]")
    schema = coverage_schema(["first_hash", "second_hash"])
    binding = CoverageBinding(
        observed_name="hash_pair",
        record_fields=["first_hash", "second_hash"],
        relation="decomposes",
        reason="The parser materializes both hash components separately",
    )
    decomposed = assess_coverage(
        analysis,
        ParserResult(
            ok=True,
            captures={
                "first_hash": "0x6921d058",
                "second_hash": "0x00000000",
            },
        ),
        schema,
        [],
        "[0x6921d058, 0x00000000]",
        [binding],
    )
    assert decomposed.ok, decomposed.model_dump_json()
    missing_component = assess_coverage(
        analysis,
        ParserResult(
            ok=True,
            captures={
                "first_hash": "0x6921d058",
                "second_hash": "0xffffffff",
            },
        ),
        schema,
        [],
        "[0x6921d058, 0x00000000]",
        [binding],
    )
    assert not missing_component.ok
    assert "binding_value_mismatch" in {issue.code for issue in missing_component.issues}


def test_decomposition_rejects_identical_repeated_actual_values() -> None:
    report = assess_coverage(
        coverage_analysis("port_pair", "80,80"),
        ParserResult(ok=True, captures={"source_port": "80", "destination_port": "80"}),
        coverage_schema(["source_port", "destination_port"]),
        [],
        "80,80",
        [
            CoverageBinding(
                observed_name="port_pair",
                record_fields=["source_port", "destination_port"],
                relation="decomposes",
                reason="Two equal values have no independent positional evidence",
            )
        ],
    )
    assert not report.ok
    assert "binding_ambiguous_values" in {issue.code for issue in report.issues}
