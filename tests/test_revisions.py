import json
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from parser_agent.contracts import (
    FamilyDescription,
    GrokLayer,
    GrokPattern,
    ParserDefinition,
    ParserDescription,
    RecordField,
    RevisionPlan,
    SemanticSpecification,
    StoredRevision,
    StructureLayer,
    VerificationReport,
)
from parser_agent.registry import Registry


def make_plan(
    evidence: list[str],
    revision: int = 1,
    family_id: str = "family",
    parser_body: str = "[A-Za-z]+",
    verification: VerificationReport | None = None,
    pattern_name: str = "WORD",
) -> RevisionPlan:
    parser = ParserDefinition(
        patterns=[
            GrokPattern(
                name=pattern_name,
                definition=parser_body,
                description="Word",
                positive_examples=["event"],
                negative_examples=["123"],
            )
        ],
        layers=[GrokLayer(name="event", source="raw", pattern=f"%{{{pattern_name}:msg_id}}")],
    )
    specification = SemanticSpecification(
        essence="Word event",
        structure=[StructureLayer(path="$.msg_id", format="word", role="value", confidence="observed")],
        record_schema=[
            RecordField(
                name="msg_id",
                category="dynamic",
                type="string",
                required=True,
                source="$.msg_id",
            )
        ],
    )
    return RevisionPlan(
        family_id=family_id,
        revision=revision,
        parser=parser,
        specification=specification,
        record_schema=specification.record_schema,
        evidence=evidence,
        family_description=FamilyDescription(
            summary="Word event",
            event_semantics="Word event",
            envelope_and_payload="Raw word",
            dispatch="Word",
            applicability="Word records",
            exclusions="Other formats",
        ),
        parser_description=ParserDescription(
            summary="Word parser",
            input_contract="Raw word",
            layering="One Grok layer",
            output_contract="msg_id",
            revision_reason="Test revision",
            regression_and_limitations="No baseline",
        ),
        verification=verification or VerificationReport(ok=True),
    )


def test_revision_id_is_canonical_and_independent_of_evidence_and_verification() -> None:
    first = make_plan(["raw-1"])
    second = make_plan(
        ["raw-2"],
        verification=VerificationReport(ok=False, issues=["different-run"]),
    )
    assert first.revision_id == second.revision_id
    assert first.revision_id is not None
    assert len(first.revision_id) == 64
    assert first.revision_id != make_plan(["raw-1"], parser_body="[A-Z]+").revision_id
    with pytest.raises(ValidationError, match="revision_id_content_mismatch"):
        RevisionPlan.model_validate(
            {
                **make_plan(["raw-1"]).model_dump(mode="json"),
                "revision_id": "0" * 64,
            }
        )


def test_same_content_is_deduplicated_and_evidence_is_merged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    first = registry.save_revision(make_plan(["raw-1"]))
    second = registry.save_revision(make_plan(["raw-2"], revision=2))
    assert first.status == "saved"
    assert second.status == "unchanged"
    assert second.revision == 1
    assert second.revision_id == first.revision_id
    assert second.content["evidence"] == ["raw-1", "raw-2"]
    stored = registry.get_by_revision_id(first.revision_id)
    assert stored is not None
    assert stored["revision"] == 1
    assert registry.connection.execute("SELECT COUNT(*) FROM parser_families").fetchone()[0] == 1
    with pytest.raises(ValueError, match="revision_id_family_mismatch"):
        registry.save_revision(make_plan(["other"], family_id="other-family"))
    with pytest.raises(ValueError, match="revision_exists_with_different_content"):
        registry.save_revision(make_plan(["other"], parser_body="[A-Z]+"))
    registry.close()


def test_concurrent_identical_plans_create_only_one_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "registry.db"
    first = Registry(path)
    second = Registry(path)
    barrier = threading.Barrier(2)

    def save(registry: Registry, raw: str) -> StoredRevision:
        barrier.wait()
        return registry.save_revision(make_plan([raw]))

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(save, first, "raw-1"),
            executor.submit(save, second, "raw-2"),
        ]
        results = [future.result() for future in futures]
    assert {result.status for result in results} == {"saved", "unchanged"}
    assert {result.revision_id for result in results} == {results[0].revision_id}
    unchanged = next(result for result in results if result.status == "unchanged")
    assert set(unchanged.content["evidence"]) == {"raw-1", "raw-2"}
    assert first.connection.execute("SELECT COUNT(*) FROM parser_families").fetchone()[0] == 1
    first.close()
    second.close()


def test_legacy_revision_gets_computed_id_without_backfill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE parser_families ("
        "family_id TEXT NOT NULL, revision INTEGER NOT NULL, parser_json TEXT NOT NULL, "
        "specification_json TEXT NOT NULL, record_schema_json TEXT NOT NULL, "
        "evidence_json TEXT NOT NULL, family_description_json TEXT NOT NULL, "
        "parser_description_json TEXT NOT NULL, verification_json TEXT NOT NULL, "
        "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (family_id, revision))"
    )
    plan = make_plan(["legacy"])
    content = {
        "parser": plan.parser.model_dump(mode="json"),
        "specification": plan.specification.model_dump(mode="json"),
        "record_schema": [field.model_dump(mode="json") for field in plan.record_schema],
        "evidence": plan.evidence,
        "family_description": plan.family_description.model_dump(mode="json"),
        "parser_description": plan.parser_description.model_dump(mode="json"),
        "verification": plan.verification.model_dump(mode="json"),
    }
    connection.execute(
        "INSERT INTO parser_families(family_id, revision, parser_json, specification_json, "
        "record_schema_json, evidence_json, family_description_json, parser_description_json, "
        "verification_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "family",
            1,
            *(
                json.dumps(content[key])
                for key in (
                    "parser",
                    "specification",
                    "record_schema",
                    "evidence",
                    "family_description",
                    "parser_description",
                    "verification",
                )
            ),
        ),
    )
    connection.commit()
    connection.close()
    registry = Registry(path)
    record = registry.get("family", 1)
    assert record is not None
    assert record["revision_id"] == plan.revision_id
    assert (
        registry.connection.execute(
            "SELECT revision_id FROM parser_families WHERE family_id='family' AND revision=1"
        ).fetchone()[0]
        is None
    )
    registry.close()


def test_cross_family_match_is_rejected_but_variant_and_disjoint_family_are_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    registry.save_revision(make_plan(["EVENT"], family_id="letters", parser_body="[A-Z]+"))
    with pytest.raises(ValueError, match="cross_family_match:letters@1:"):
        registry.save_revision(make_plan(["event"], family_id="words", parser_body="[A-Za-z]+"))
    assert registry.connection.execute("SELECT COUNT(*) FROM parser_families").fetchone()[0] == 1
    variant = registry.save_revision(
        make_plan(["event"], revision=2, family_id="letters", parser_body="[A-Za-z]+", pattern_name="WORD_MIXED")
    )
    assert variant.status == "saved"
    disjoint = registry.save_revision(
        make_plan(["123"], family_id="digits", parser_body="[0-9]+", pattern_name="DIGITS")
    )
    assert disjoint.status == "saved"
    registry.close()


def test_representative_cross_family_check_includes_late_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    registry.save_revision(make_plan(["e0"], family_id="source"))
    for index in range(1, 5):
        registry.record_evidence("source", 1, f"e{index}", 1, {})
    ordered = registry.evidence_for("source", 1)
    assert len(registry.representative_evidence("source", 1)) == 3
    assert registry.representative_evidence("source", 1)[-1] == ordered[-1]
    with pytest.raises(ValueError, match="cross_family_match:source@1:"):
        registry.save_revision(
            make_plan(
                [ordered[-1]],
                family_id="candidate",
                parser_body=re.escape(ordered[-1]),
            )
        )
    registry.close()


def test_concurrent_different_families_cannot_both_cross_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "registry.db"
    first = Registry(path)
    second = Registry(path)
    barrier = threading.Barrier(2)

    def save(registry: Registry, family_id: str, parser_body: str) -> str:
        barrier.wait()
        try:
            return registry.save_revision(make_plan(["EVENT"], family_id=family_id, parser_body=parser_body)).status
        except ValueError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [
            executor.submit(save, first, "letters", "[A-Za-z]+"),
            executor.submit(save, second, "upper", "[A-Z]+"),
        ]
        outcomes = [future.result() for future in results]
    assert "saved" in outcomes
    assert any("cross_family_match:" in outcome for outcome in outcomes)
    assert first.connection.execute("SELECT COUNT(*) FROM parser_families").fetchone()[0] == 1
    first.close()
    second.close()
