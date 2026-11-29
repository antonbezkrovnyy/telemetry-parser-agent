import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from langchain.messages import ToolMessage
from langchain.tools.tool_node import ToolCallRequest
from pydantic import ValidationError

from parser_agent import tools as agent_tools
from parser_agent.contracts import (
    FamilyDescription,
    GrokLayer,
    GrokPattern,
    ParserDefinition,
    ParserDescription,
    RecordField,
    RevisionPlan,
    SemanticSpecification,
    StructureLayer,
    VerificationReport,
)
from parser_agent.registry import Registry


def registry_with_family(path: Path) -> Registry:
    registry = Registry(path)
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
    registry.save_revision(
        RevisionPlan(
            family_id="family",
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
    )
    return registry


def named_tools(registry: Registry) -> dict[str, Any]:
    return {tool.name: tool for tool in agent_tools._registry_tools(registry)}


def test_tool_error_middleware_returns_success_validation_and_execution_results() -> None:
    request = cast(ToolCallRequest, SimpleNamespace(tool_call={"name": "test", "id": "call", "args": {}}))

    def success(request: ToolCallRequest) -> ToolMessage:
        return ToolMessage(content="ok", tool_call_id="call")

    result = agent_tools.handle_tool_errors.wrap_tool_call(request, success)
    assert getattr(result, "content", "") == "ok"

    def invalid(request: ToolCallRequest) -> ToolMessage:
        raise ValidationError.from_exception_data("Test", [{"type": "missing", "loc": ("field",), "input": None}])

    result = agent_tools.handle_tool_errors.wrap_tool_call(request, invalid)
    assert "invalid_arguments" in getattr(result, "content", "")

    def failed(request: ToolCallRequest) -> ToolMessage:
        raise RuntimeError("failure")

    result = agent_tools.handle_tool_errors.wrap_tool_call(request, failed)
    assert "tool_execution_failed" in getattr(result, "content", "")


def test_time_and_duckduckgo_provider_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    assert agent_tools.current_time.invoke({})
    monkeypatch.setenv("PARSER_AGENT_ENABLE_WEB_SEARCH", "true")

    class Search:
        def __enter__(self) -> "Search":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def text(self, query: str, max_results: int) -> list[dict[str, str]]:
            return [{"title": "Title", "href": "https://example", "body": "Snippet"}]

    with patch("parser_agent.tools.DDGS", Search):
        result = agent_tools.duckduckgo_search.invoke({"query": "generic"})
    assert result["ok"] is True
    assert result["results"][0]["url"] == "https://example"

    class FailedSearch(Search):
        def text(self, query: str, max_results: int) -> list[dict[str, str]]:
            raise RuntimeError("search failed")

    with patch("parser_agent.tools.DDGS", FailedSearch):
        result = agent_tools.duckduckgo_search.invoke({"query": "generic"})
    assert result["error"] == "search_failed"


def test_searxng_configuration_and_failure_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARSER_AGENT_ENABLE_WEB_SEARCH", "true")
    monkeypatch.delenv("SEARXNG_BASE_URL", raising=False)
    assert agent_tools.searxng_search.invoke({"query": "generic"})["error"] == "searxng_not_configured"
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://searxng")
    monkeypatch.setenv("SEARXNG_API_KEY", "secret")

    class Client:
        def __init__(self, timeout: float) -> None:
            self.timeout = timeout

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str, params: dict[str, str], headers: dict[str, str]) -> Any:
            assert headers["Authorization"] == "Bearer secret"
            raise RuntimeError("unavailable")

    with patch("parser_agent.tools.httpx2.Client", Client):
        result = agent_tools.searxng_search.invoke({"query": "generic"})
    assert result["error"] == "search_failed"


def test_execute_and_evaluation_tool_wrappers() -> None:
    parsed = agent_tools.try_parse.invoke({"codec": "kv", "raw": "a=1"})
    assert parsed["fields"] == {"a": "1"}
    executed = agent_tools.execute_grok.invoke({"pattern": "(?<a>[A-Za-z]+)", "input": "event"})
    assert executed["captures"] == {"a": "event"}
    layers = [GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Za-z]+)")]
    parser_result = agent_tools.execute_grok_parser.invoke({"layers": layers, "patterns": {}, "raw": "event"})
    assert parser_result["captures"] == {"msg_id": "event"}
    schema = [RecordField(name="msg_id", category="dynamic", type="string", required=True, source="$.msg_id")]
    validated = agent_tools.validate_grok_result.invoke({"parser_result": parser_result, "record_schema": schema})
    assert validated["ok"] is True
    evaluated = agent_tools.evaluate_candidate.invoke(
        {"layers": layers, "patterns": {}, "record_schema": schema, "observations": [{"raw": "event"}]}
    )
    assert evaluated["ok"] is True
    stages = [{"name": "kv", "codec": "kv", "source": "raw", "params": {}}]
    pipeline_result = agent_tools.execute_pipeline_parser.invoke({"stages": stages, "raw": "a=1"})
    assert pipeline_result["captures"] == {"a": "1"}
    pipeline_schema = [RecordField(name="a", category="dynamic", type="string", required=True, source="$.a")]
    assert (
        agent_tools.validate_pipeline_result.invoke(
            {"parser_result": pipeline_result, "record_schema": pipeline_schema}
        )["ok"]
        is True
    )
    assert (
        agent_tools.evaluate_pipeline_candidate.invoke(
            {"stages": stages, "record_schema": pipeline_schema, "observations": [{"raw": "a=1"}]}
        )["ok"]
        is True
    )


def test_registry_read_tools_and_feedback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = registry_with_family(tmp_path / "registry.db")
    tools = named_tools(registry)
    assert tools["semantic_search_parser_families"].invoke({"query": "event"})["candidates"]
    assert tools["semantic_search_parsers"].invoke({"query": "event"})["candidates"]
    assert tools["list_parser_families"].invoke({})["families"]
    assert tools["get_parser_family"].invoke({"family_id": "family", "revision": 1})["ok"] is True
    assert tools["get_parser_research"].invoke({"family_id": "family", "revision": 1})["research"]["parser"]
    assert tools["get_parser_research"].invoke({"family_id": "missing", "revision": 1})["error"] == "not_found"
    assert tools["get_grok_pattern"].invoke({"name": "WORD"})["pattern"]["dependencies"] == []
    assert tools["search_grok_patterns"].invoke({"query": "WORD"})["patterns"]
    assert tools["semantic_search_grok_patterns"].invoke({"query": "word"})["patterns"]
    feedback_id = registry.report_feedback("test", "category", "summary", ["evidence"])
    assert tools["list_open_feedback"].invoke({"limit": 1})["feedback"]
    assert tools["get_feedback"].invoke({"feedback_id": feedback_id})["feedback"]["id"] == feedback_id
    info = SimpleNamespace(workflow_run_id="run", activity_type="test.activity")
    with patch("parser_agent.tools.activity.info", return_value=info):
        first = tools["report_feedback"].invoke({"category": "category", "summary": "summary", "evidence": []})
        second = tools["report_feedback"].invoke({"category": "category", "summary": "summary", "evidence": []})
    assert first["id"] == second["id"]
    assert first["blocking"] is False
    registry.close()


def test_save_grok_tool_valid_invalid_and_stage_return(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    save = agent_tools._save_grok_tool(registry)
    valid = save.invoke(
        {
            "name": "ATOM",
            "definition": "[A-Za-z]+",
            "description": "Atom",
            "positive_examples": ["event"],
            "negative_examples": ["123"],
        }
    )
    assert valid["ok"] is True
    invalid = save.invoke(
        {
            "name": "BROKEN",
            "definition": "[",
            "description": "Broken",
            "positive_examples": ["event"],
            "negative_examples": ["123"],
        }
    )
    assert invalid["ok"] is False
    assert invalid["issues"]
    registry.close()


def test_registry_search_conflicts_and_feedback_edges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = registry_with_family(tmp_path / "registry.db")
    assert registry.search_parsers("event").candidates
    assert registry.search_grok("WORD")["patterns"]
    assert registry.get_grok("MISSING")["error"] == "not_found"
    assert registry.evidence_for("missing", 1) == []
    conflict = registry.save_grok(
        GrokPattern(
            name="WORD",
            definition="DIFFERENT",
            description="Different",
            positive_examples=["DIFFERENT"],
            negative_examples=["event"],
        )
    )
    assert conflict["error"] == "pattern_exists_with_different_definition"
    research_id = registry.save_research({"value": 1}, "research-operation")
    assert registry.save_research({"value": 1}, "research-operation") == research_id
    with pytest.raises(ValueError, match="research_operation_exists_with_different_content"):
        registry.save_research({"value": 2}, "research-operation")
    feedback_id = registry.report_feedback("test", "category", "summary", [], "feedback-operation")
    assert registry.report_feedback("test", "category", "summary", [], "feedback-operation") == feedback_id
    assert registry.list_feedback(status=None)["feedback"]
    assert registry.list_feedback(status="open")["feedback"]
    with pytest.raises(ValueError, match="limit"):
        registry.list_feedback(limit=0)
    assert registry.get_feedback(999999)["error"] == "not_found"
    registry.close()


def test_grok_concurrent_conflict_and_revision_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    connection = registry.connection
    original_execute = connection.execute

    class Proxy:
        def __init__(self) -> None:
            self.inserted = False

        def execute(self, sql: str, parameters: Any = ()) -> Any:
            if sql.startswith("INSERT INTO grok_patterns") and not self.inserted:
                self.inserted = True
                original_execute(
                    "INSERT INTO grok_patterns(name, definition, description, "
                    "positive_examples_json, negative_examples_json) VALUES (?, ?, ?, ?, ?)",
                    ("RACE", "other", "other", "[]", "[]"),
                )
                raise sqlite3.IntegrityError
            return original_execute(sql, parameters)

        def commit(self) -> None:
            connection.commit()

        def rollback(self) -> None:
            connection.rollback()

        def close(self) -> None:
            connection.close()

    registry.connection = cast(sqlite3.Connection, Proxy())
    result = registry.save_grok(
        GrokPattern(
            name="RACE",
            definition="[A-Za-z]+",
            description="Word",
            positive_examples=["event"],
            negative_examples=["123"],
        )
    )
    assert result["error"] == "pattern_exists_with_different_definition"
    registry.close()
    registry = registry_with_family(tmp_path / "family.db")
    record = registry.get("family", 1)
    assert record is not None
    plan = RevisionPlan(
        family_id="family",
        revision=1,
        parser=record["parser"],
        specification=record["specification"],
        record_schema=record["record_schema"],
        evidence=record["evidence"],
        family_description=record["family_description"],
        parser_description=record["parser_description"],
        verification=record["verification"],
    )
    with patch.object(registry, "get_by_revision_id", return_value=None):
        assert registry.save_revision(plan).status == "unchanged"
    registry.save_grok(
        GrokPattern(
            name="WORD",
            definition="DIFFERENT",
            description="Different",
            positive_examples=["DIFFERENT"],
            negative_examples=["event"],
        )
    )
    plan.revision = 2
    plan.parser.patterns[0].definition = "THIRD"
    plan.revision_id = None
    plan = RevisionPlan.model_validate(plan.model_dump())
    with pytest.raises(ValueError, match="grok_registry_conflict:WORD"):
        registry.save_revision(plan)
    registry.close()


def test_sqlite_missing_rowid_is_an_explicit_failure(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    connection = registry.connection

    class Proxy:
        def execute(self, sql: str, parameters: Any = ()) -> Any:
            if sql.startswith("INSERT INTO research_results") or sql.startswith("INSERT INTO feedback"):
                return SimpleNamespace(lastrowid=None)
            return connection.execute(sql, parameters)

        def commit(self) -> None:
            connection.commit()

        def close(self) -> None:
            connection.close()

    registry.connection = cast(sqlite3.Connection, Proxy())
    with pytest.raises(RuntimeError, match="sqlite_rowid_missing"):
        registry.save_research({})
    with pytest.raises(RuntimeError, match="sqlite_rowid_missing"):
        registry.report_feedback("test", "category", "summary", [])
    registry.close()


def test_grok_same_content_is_unchanged_and_same_content_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = registry_with_family(tmp_path / "registry.db")
    existing = registry.save_grok(
        GrokPattern(
            name="WORD",
            definition="[A-Za-z]+",
            description="Word",
            positive_examples=["event"],
            negative_examples=["123"],
        )
    )
    assert existing["status"] == "unchanged"
    registry.close()
    registry = Registry(tmp_path / "race.db")
    connection = registry.connection
    original_execute = connection.execute

    class Proxy:
        def __init__(self) -> None:
            self.inserted = False

        def execute(self, sql: str, parameters: Any = ()) -> Any:
            if sql.startswith("INSERT INTO grok_patterns") and not self.inserted:
                self.inserted = True
                original_execute(
                    "INSERT INTO grok_patterns(name, definition, description, "
                    "positive_examples_json, negative_examples_json) VALUES (?, ?, ?, ?, ?)",
                    ("RACE", "[A-Za-z]+", "Word", '["event"]', '["123"]'),
                )
                raise sqlite3.IntegrityError
            return original_execute(sql, parameters)

        def commit(self) -> None:
            connection.commit()

        def rollback(self) -> None:
            return None

        def close(self) -> None:
            connection.close()

    registry.connection = cast(sqlite3.Connection, Proxy())
    result = registry.save_grok(
        GrokPattern(
            name="RACE",
            definition="[A-Za-z]+",
            description="Word",
            positive_examples=["event"],
            negative_examples=["123"],
        )
    )
    assert result["ok"] is True, result
    assert result["status"] == "unchanged"
    registry.close()


def test_save_revision_rejects_grok_save_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = registry_with_family(tmp_path / "registry.db")
    record = registry.get("family", 1)
    assert record is not None
    plan = RevisionPlan(
        family_id="family",
        revision=2,
        parser=record["parser"],
        specification=record["specification"],
        record_schema=record["record_schema"],
        evidence=record["evidence"],
        family_description=record["family_description"],
        parser_description=record["parser_description"],
        verification=record["verification"],
    )
    with (
        patch.object(registry, "get_grok", return_value={"ok": False}),
        patch.object(registry, "save_grok", return_value={"ok": False}),
        pytest.raises(ValueError, match="grok_registry_conflict:WORD"),
    ):
        registry.save_revision(plan)
    registry.close()
