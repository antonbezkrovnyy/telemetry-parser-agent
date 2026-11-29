import asyncio
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from langchain_core.outputs import LLMResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput

from parser_agent import tools as agent_tools
from parser_agent.cli import wait_with_progress
from parser_agent.config import Settings
from parser_agent.contracts import (
    CaptureSpan,
    FamilyDescription,
    FieldConstraint,
    GrokLayer,
    GrokPattern,
    Observation,
    ParserBaseline,
    ParserDefinition,
    ParserDescription,
    ParserResult,
    PipelineStage,
    RecordField,
    RevisionPlan,
    SemanticSpecification,
    StructureLayer,
    VerificationReport,
    WorkflowProgress,
)
from parser_agent.evaluation import _internal_captures, classify_change, materialize_record
from parser_agent.llm import _strip_code_fence
from parser_agent.parsing.grok import validate_result
from parser_agent.parsing.json_codec import parse_json
from parser_agent.parsing.pipeline import (
    assign_field,
    cef_unescape,
    delimited_params,
    evaluate_observations,
    labeled_value_start,
    parse_cef_extension_details,
    parse_csv,
    parse_kv,
    read_delimited_cells,
    split_cef_header,
    value_span,
)
from parser_agent.parsing.syslog import decode_sd_value, parse_structured_data
from parser_agent.parsing.xml_codec import XmlSpanParser, parse_xml
from parser_agent.phoenix import PhoenixUsageCallbackHandler, activity_trace
from parser_agent.provenance import span_issues
from parser_agent.registry import Registry


def traced_callback() -> PhoenixUsageCallbackHandler:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return PhoenixUsageCallbackHandler("stage", "model", provider=provider)


class Handle:
    def __init__(self, result: str, query_error: bool = False) -> None:
        self.id = "workflow"
        self.result_value = result
        self.query_error = query_error

    async def result(self) -> str:
        return self.result_value

    async def query(self, query: Any) -> WorkflowProgress:
        if self.query_error:
            raise RuntimeError("query unavailable")
        return WorkflowProgress(current_stage="stage", completed_stages=[], decision=None, repair_iteration=0)


class Next(ActivityInboundInterceptor):
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        if self.error is not None:
            raise self.error
        return self.result


def execute(next_activity: Next) -> Any:
    from parser_agent.observability import LoggingActivityInboundInterceptor

    interceptor = LoggingActivityInboundInterceptor(next_activity)
    info = SimpleNamespace(activity_type="test", workflow_id="workflow", workflow_run_id="run", attempt=1)
    input_value = cast(ExecuteActivityInput, SimpleNamespace(args=[]))
    with patch("parser_agent.observability.activity.info", return_value=info):
        return asyncio.run(interceptor.execute_activity(input_value))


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


def test_pipeline_header_escape_whitespace_and_cell_spans() -> None:
    assert split_cef_header("CEF:0|V|P") == ["CEF:0", "V", "P"]
    assert cef_unescape("a\\qb") == "a\\qb"
    assert parse_cef_extension_details("  a=1  ")[0] == {"a": "1  "}
    row, spans = read_delimited_cells(' a,"b"', ",", {"skipinitialspace": True, "doublequote": True})
    assert row == ["a", "b"]
    assert spans


def test_pipeline_optional_param_paths_and_probe_wrapper() -> None:
    assert agent_tools.probe_format.invoke({"raw": "a=1,b=2"})["candidates"]
    assert agent_tools.try_parse.invoke({"codec": "kv", "raw": "a=1", "params": {}})["fields"] == {"a": "1"}
    assert agent_tools.execute_grok.invoke({"pattern": "x", "input": "x", "patterns": {}})["ok"] is True
    result = agent_tools.execute_grok_parser.invoke(
        {"layers": [{"name": "x", "source": "raw", "pattern": "(?<msg_id>x)"}], "patterns": {}, "raw": "x"}
    )
    schema = [{"name": "msg_id", "category": "dynamic", "type": "string", "required": True, "source": "$.msg_id"}]
    assert (
        agent_tools.validate_grok_result.invoke({"parser_result": result, "record_schema": schema, "constraints": []})[
            "ok"
        ]
        is True
    )
    layers = [{"name": "x", "source": "raw", "pattern": "(?<msg_id>x)"}]
    assert (
        agent_tools.evaluate_candidate.invoke(
            {
                "layers": layers,
                "patterns": {},
                "record_schema": schema,
                "observations": [{"raw": "x"}],
                "constraints": [],
            }
        )["ok"]
        is True
    )
    stages = [{"name": "kv", "codec": "kv", "source": "raw", "params": {}}]
    pipeline_result = agent_tools.execute_pipeline_parser.invoke({"stages": stages, "raw": "a=1"})
    pipeline_schema = [{"name": "a", "category": "dynamic", "type": "string", "required": True, "source": "$.a"}]
    assert (
        agent_tools.validate_pipeline_result.invoke(
            {"parser_result": pipeline_result, "record_schema": pipeline_schema, "constraints": []}
        )["ok"]
        is True
    )
    assert (
        agent_tools.evaluate_pipeline_candidate.invoke(
            {"stages": stages, "record_schema": pipeline_schema, "observations": [{"raw": "a=1"}], "constraints": []}
        )["ok"]
        is True
    )


def test_tool_success_span_and_searxng_invalid_results(monkeypatch: pytest.MonkeyPatch) -> None:
    request = cast(Any, SimpleNamespace(tool_call={"name": "test", "id": "call", "args": {}}))
    span = cast(Span, SimpleNamespace(set_attribute=lambda name, value: None))

    def success(request: Any) -> Any:
        from langchain.messages import ToolMessage

        return ToolMessage(content="ok", tool_call_id="call")

    with patch("parser_agent.tools.tool_trace", return_value=nullcontext(span)):
        result = agent_tools.handle_tool_errors.wrap_tool_call(request, success)
    assert getattr(result, "content", "") == "ok"
    monkeypatch.setenv("PARSER_AGENT_ENABLE_WEB_SEARCH", "true")
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://searxng")

    class Client:
        def __init__(self, timeout: float) -> None:
            pass

        def __enter__(self) -> "Client":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, *args: Any, **kwargs: Any) -> Any:
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"results": {}},
            )

    with patch("parser_agent.tools.httpx2.Client", Client):
        assert agent_tools.searxng_search.invoke({"query": "generic"})["error"] == "search_failed"


def test_report_feedback_defaults_to_empty_evidence(tmp_path: Path) -> None:
    from parser_agent.registry import Registry

    registry = Registry(tmp_path / "registry.db")
    tools = {tool.name: tool for tool in agent_tools._registry_tools(registry)}
    info = SimpleNamespace(workflow_run_id="run", activity_type="test")
    with patch("parser_agent.tools.activity.info", return_value=info):
        result = tools["report_feedback"].invoke({"category": "category", "summary": "summary"})
    assert result["ok"] is True
    registry.close()


def test_json_unpaired_surrogate_and_syslog_multiple_sd() -> None:
    assert parse_json('"\\ud800\\u0041"')["ok"] is True
    assert decode_sd_value("\\]", 0, 2)[0] == "]"
    fields, _, position = parse_structured_data('[x a="b"][y c="d"]', 0)
    assert fields["sd_x_a"] == "b"
    assert fields["sd_y_c"] == "d"
    assert position == 18


def test_xml_empty_attributes_space_after_equals_and_invalid_tag() -> None:
    parser = XmlSpanParser("<x/>")
    parser._attributes(0, 0, 0, "x")
    assert parse_xml('<x a= "1"/>')["fields"]["x__a"] == "1"
    parser = XmlSpanParser("< >")
    parser.parser = cast(Any, SimpleNamespace(CurrentByteIndex=0))
    with pytest.raises(ValueError, match="invalid_xml_tag"):
        parser._start_element("x", {})


def test_evaluation_empty_diff_and_nullable_paths() -> None:
    definition = ParserDefinition(layers=[GrokLayer(name="event", source="raw", pattern="x")])
    baseline = ParserBaseline(layers=definition.layers, patterns={}, record_schema=[])
    assert classify_change(definition, [], baseline) == "new_variant"
    pipeline = ParserDefinition(
        kind="pipeline",
        stages=[PipelineStage(name="first", codec="kv", source="raw")],
    )
    assert _internal_captures(pipeline) == set()
    schema = [
        RecordField(name="dynamic", category="dynamic", type="string", required=False, source="$.dynamic"),
        RecordField(name="static", category="static", type="string", required=False, source="$.static"),
    ]
    assert materialize_record(ParserResult(ok=True), schema, [], "raw") == {}
    result = ParserResult(ok=True, captures={})
    assert validate_result(result, [], [FieldConstraint(field="value", description="Optional")])["ok"] is True


def test_provenance_internal_span_and_phoenix_no_provider_and_empty_generation() -> None:
    result = ParserResult(
        ok=True,
        captures={},
        spans=[CaptureSpan(field="internal", layer="one", start=0, end=1, byte_start=0, byte_end=1)],
    )
    assert span_issues(result, "x", require_complete=False) == []
    with activity_trace({}, SimpleNamespace(activity_type="test")) as span:
        assert span is None
    callback = traced_callback()
    callback.on_llm_start({}, [], run_id="run")
    callback.on_llm_end(LLMResult(generations=[]), run_id="run")
    callback.on_llm_error(RuntimeError("missing"), run_id="missing")


def test_observability_none_span_paths() -> None:
    with patch("parser_agent.observability.activity_trace", return_value=nullcontext()):
        assert execute(Next(result="ok")) == "ok"
        with pytest.raises(RuntimeError):
            execute(Next(error=RuntimeError("failure")))


def test_cli_repeated_progress_queries() -> None:
    handle = Handle("result", query_error=True)
    real_wait = asyncio.wait
    calls = 0

    async def staged(tasks: set[Any], timeout: float) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return set(), set()
        return await real_wait(tasks, timeout=timeout)

    with patch("parser_agent.cli.asyncio.wait", staged):
        assert asyncio.run(wait_with_progress(cast(Any, handle))) == "result"
    successful = Handle("result")
    calls = 0
    with patch("parser_agent.cli.asyncio.wait", staged):
        assert asyncio.run(wait_with_progress(cast(Any, successful))) == "result"


def test_registry_latest_get_same_content_and_revision_id_required(tmp_path: Path) -> None:
    registry = registry_with_family(tmp_path / "registry.db")
    latest = registry.get("family")
    assert latest is not None
    assert latest["revision"] == 1
    assert registry.get("missing") is None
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
    plan.revision_id = None
    with pytest.raises(ValueError, match="revision_id_required"):
        registry.save_revision(plan)
    registry.close()


def test_pipeline_whitespace_escape_and_duplicate_first_branches() -> None:
    assert parse_cef_extension_details("   ") == ({}, [])
    assert parse_cef_extension_details('a="x\\"y"')[0] == {"a": 'x"y'}
    allowed = {"positional_names", "field_names"}
    assert (
        delimited_params(
            {"positional_names": {"1": "field"}, "field_names": ["field"]},
            allowed,
        )
        is None
    )
    assert read_delimited_cells('""', ",", {})[0] == [""]
    assert value_span('"a', 0, 2, False, '"') == (1, 2)
    assert value_span(" a", 0, 2, True) == (1, 2)
    assert value_span("a", 0, 1, False) == (0, 1)
    assert labeled_value_start("a\\:x:b", 0, 7, ":", "\\") == 5
    fields = {"a": "first"}
    assert assign_field(fields, "a", "second", "first") is None
    assert fields["a"] == "first"
    assert parse_csv("a", {"unknown": True})["error"].startswith("unsupported_params")
    assert parse_csv("a=1,a=2", {"label_separator": "=", "duplicate_policy": "first"})["fields"] == {"a": "1"}
    assert parse_kv("a=1", {"unknown": True})["error"].startswith("unsupported_params")
    assert parse_kv("a=1,a=2", {"duplicate_policy": "first"})["fields"] == {"a": "1"}
    stage = PipelineStage(name="kv", codec="kv", source="raw")
    schema = [RecordField(name="a", category="dynamic", type="string", required=True, source="$.a")]
    assert evaluate_observations([stage], schema, [Observation(raw="a=1", expected={"a": "1"})])["ok"] is True


def test_evaluation_pattern_and_stage_empty_diff_branches() -> None:
    definition = ParserDefinition(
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
    baseline = ParserBaseline(layers=definition.layers, patterns={}, record_schema=[])
    assert classify_change(definition, [], baseline) == "new_variant"
    pipeline = ParserDefinition(
        kind="pipeline",
        stages=[
            PipelineStage(name="first", codec="kv", source="raw"),
            PipelineStage(name="second", codec="kv", source="other"),
        ],
    )
    assert _internal_captures(pipeline) == set()
    pipeline_baseline = ParserBaseline(kind="pipeline", stages=pipeline.stages, record_schema=[])
    assert classify_change(pipeline, [], pipeline_baseline) == "new_variant"


def test_grok_static_and_absent_constraint_paths() -> None:
    schema = [RecordField(name="static", category="static", type="string", required=False, source="$.static")]
    assert validate_result(ParserResult(ok=True), schema, [])["ok"] is True
    constraint = FieldConstraint(
        field="missing",
        allowed_when={"other": ["value"]},
        description="Missing value",
    )
    assert validate_result(ParserResult(ok=True), [], [constraint])["ok"] is True


def test_code_fence_marker_and_full_phoenix_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _strip_code_fence("```") == ""
    monkeypatch.setattr("parser_agent.phoenix._provider", None)
    value = Settings(
        temporal_address="unused",
        temporal_namespace="default",
        task_queue="test",
        database=Path("unused.db"),
        model_name="model",
        model_base_url="http://unused",
        model_api_key=None,
        model_timeout_seconds=1,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
        phoenix_enabled=True,
        phoenix_collector_endpoint="http://127.0.0.1:6006/v1/traces",
    )
    provider = TracerProvider()
    with patch("phoenix.otel.register", return_value=provider) as register:
        from parser_agent.phoenix import configure_phoenix

        assert configure_phoenix(value) is provider
    assert register.call_args.kwargs["endpoint"] == "http://127.0.0.1:6006/v1/traces"


def test_registry_disjoint_parser_and_normal_unchanged_save(tmp_path: Path) -> None:
    registry = registry_with_family(tmp_path / "registry.db")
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
    assert registry.cross_family_conflicts(plan) == []
    assert registry.save_revision(plan).status == "unchanged"
    registry.close()


def test_pipeline_unclosed_quote_and_trailing_space_spans() -> None:
    assert read_delimited_cells('"a', ",", {"strict": False})[0] == ["a"]
    assert value_span("a ", 0, 2, True) == (0, 1)


def test_grok_allowed_condition_does_not_add_issue() -> None:
    rules = [
        FieldConstraint(
            field="mode",
            allowed_when={"static": ["fixed"]},
            description="Allowed",
        )
    ]
    result = ParserResult(ok=True, captures={"static": "fixed", "mode": "bad"})
    assert validate_result(result, [], rules)["ok"] is True


def test_registry_cross_family_parser_failure_and_exception_same_slot(tmp_path: Path) -> None:
    registry = registry_with_family(tmp_path / "registry.db")
    record = registry.get("family", 1)
    assert record is not None
    other = RevisionPlan(
        family_id="digits",
        revision=1,
        parser=ParserDefinition(
            patterns=[
                GrokPattern(
                    name="DIGITS",
                    definition="[0-9]+",
                    description="Digits",
                    positive_examples=["123"],
                    negative_examples=["event"],
                )
            ],
            layers=[GrokLayer(name="event", source="raw", pattern="%{DIGITS:msg_id}")],
        ),
        specification=record["specification"],
        record_schema=[RecordField(name="other", category="dynamic", type="string", required=True, source="$.other")],
        evidence=["123"],
        family_description=record["family_description"],
        parser_description=record["parser_description"],
        verification=record["verification"],
    )
    registry.save_revision(other)
    numeric = other.model_copy(deep=True)
    numeric.family_id = "numeric"
    numeric.parser = ParserDefinition(layers=[GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Z]+)")])
    numeric.record_schema = other.record_schema
    numeric.family_description.summary = "Numeric event"
    numeric.revision_id = None
    numeric = RevisionPlan.model_validate(numeric.model_dump())
    registry.save_revision(numeric)
    assert registry.cross_family_conflicts(other) == []
    registry.close()
    registry = registry_with_family(tmp_path / "same-slot.db")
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
    with (
        patch.object(registry, "get_by_revision_id", return_value=None),
        patch.object(registry, "get", side_effect=[None, None, record, record]),
    ):
        assert registry.save_revision(plan).status == "unchanged"
    registry.close()
