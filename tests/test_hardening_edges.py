import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.language_models import BaseChatModel

from parser_agent.activities.interpretation import InterpretationActivity
from parser_agent.activities.registry import RegistryActivity
from parser_agent.contracts import (
    CandidateReference,
    FamilyDescription,
    GrokLayer,
    GrokPattern,
    ParserDefinition,
    ParserDescription,
    ParserResult,
    RawObservation,
    RecordField,
    RevisionPlan,
    SemanticSpecification,
    StructureLayer,
    VerificationReport,
)
from parser_agent.errors import StageFailure
from parser_agent.parsing.transforms import decode_percent
from parser_agent.provenance import span_issues
from parser_agent.registry import Registry
from parser_agent.workflow import ParserAgentWorkflow


def make_plan(family_id: str = "family") -> RevisionPlan:
    parser = ParserDefinition(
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
    specification = SemanticSpecification(
        essence="Event",
        structure=[StructureLayer(path="$.msg_id", format="word", role="value", confidence="observed")],
        record_schema=[RecordField(name="msg_id", category="dynamic", type="string", required=True, source="$.msg_id")],
    )
    return RevisionPlan(
        family_id=family_id,
        revision=1,
        parser=parser,
        specification=specification,
        record_schema=specification.record_schema,
        evidence=["event"],
        family_description=FamilyDescription(
            summary="Event",
            event_semantics="Event",
            envelope_and_payload="Raw",
            dispatch="event",
            applicability="Events",
            exclusions="Other",
        ),
        parser_description=ParserDescription(
            summary="Parser",
            input_contract="Raw",
            layering="One layer",
            output_contract="msg_id",
            revision_reason="Test",
            regression_and_limitations="None",
        ),
        verification=VerificationReport(ok=True),
    )


def test_oversized_input_is_rejected_before_any_model_call(tmp_path: Path) -> None:
    activity = InterpretationActivity(cast(BaseChatModel, object()), Registry(tmp_path / "registry.db"))
    with (
        patch("parser_agent.activities.interpretation.invoke_json") as invoke,
        pytest.raises(StageFailure) as failure,
    ):
        activity.run(RawObservation(raw="A" * 1_000_001))
    assert failure.value.error.code == "input_too_large"
    invoke.assert_not_called()
    activity.registry.close()
    workflow = ParserAgentWorkflow()
    with (
        patch.object(workflow, "_model_execute", AsyncMock()) as model_execute,
        pytest.raises(StageFailure),
    ):
        asyncio.run(workflow.run(RawObservation(raw="A" * 1_000_001)))
    model_execute.assert_not_called()


def test_percent_provenance_handles_multibyte_literals_and_encoded_bytes() -> None:
    for raw in ("Фa", "%D0%A4a"):
        result = decode_percent(raw)
        assert result["ok"] is True
        assert result["fields"]["payload"] == "Фa"
        parser_result = ParserResult(
            ok=result["ok"],
            captures=result["fields"],
            spans=result["spans"],
            residual=result["residual"],
            error=result["error"],
        )
        assert span_issues(parser_result, raw) == []


def test_cross_family_snapshot_change_rechecks_only_on_change(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    with (
        patch.object(registry, "_cross_family_snapshot", side_effect=[("before",), ("after",)]),
        patch.object(registry, "cross_family_conflicts", return_value=[]) as conflicts,
    ):
        stored = registry.save_revision(make_plan())
    assert stored.status == "saved"
    assert conflicts.call_count == 2
    registry.close()


def test_baseline_evidence_is_bounded_but_full_ledger_is_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    registry.save_revision(make_plan())
    for index in range(1, 105):
        registry.record_evidence("family", 1, f"raw-{index}", 1, {})
    baseline = RegistryActivity(registry).baseline(CandidateReference(family_id="family", revision=1))
    assert len(baseline.observations) == 100
    assert baseline.observations[0].raw == "event"
    assert baseline.observations[-1].raw == "raw-104"
    assert len(registry.evidence_for("family", 1)) == 105
    registry.close()


def test_baseline_evidence_accumulates_family_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    registry.save_revision(make_plan())
    second = make_plan().model_copy(update={"revision": 2, "evidence": ["another"], "revision_id": None})
    second.parser_description.summary = "Parser 2"
    second = RevisionPlan.model_validate(second.model_dump())
    registry.save_revision(second)
    variant = RegistryActivity(registry).baseline(CandidateReference(family_id="family", revision=2))
    assert [observation.raw for observation in variant.observations] == ["another"]
    assert variant.require_backward_compatibility is False
    baseline = RegistryActivity(registry).baseline(
        CandidateReference(family_id="family", revision=2),
        require_backward_compatibility=True,
    )
    assert [observation.raw for observation in baseline.observations] == ["event", "another"]
    assert registry.evidence_for("family", 1) == ["event"]
    assert registry.evidence_for("family", 2) == ["another"]
    registry.close()
