from itertools import combinations
from typing import Any

from parser_agent.contracts import ParserResult


def relative_span(
    field: str,
    value: str,
    start: int,
    end: int,
    layer: str,
    verbatim: bool = True,
    segments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "field": field,
        "layer": layer,
        "start": start,
        "end": end,
        "byte_start": len(value[:start].encode("utf-8")),
        "byte_end": len(value[:end].encode("utf-8")),
        "verbatim": verbatim,
        "segments": segments or [],
    }


def _mapped_position(position: int, segments: list[dict[str, Any]]) -> int:
    for segment in segments:
        if segment["input_start"] <= position < segment["input_end"]:
            return int(segment["output_start"]) + position - int(segment["input_start"])
    if segments and position == segments[-1]["input_end"]:
        return int(segments[-1]["output_end"])
    raise ValueError("source_map_out_of_bounds")


def _mapped_end(position: int, segments: list[dict[str, Any]]) -> int:
    for segment in segments:
        if segment["input_start"] < position <= segment["input_end"]:
            if position == segment["input_end"]:
                return int(segment["output_end"])
            return int(segment["output_start"]) + position - int(segment["input_start"])
    raise ValueError("source_map_out_of_bounds")


def _unmapped_position(position: int, segments: list[dict[str, Any]]) -> int:
    for segment in segments:
        if segment["output_start"] <= position < segment["output_end"]:
            return int(segment["input_start"]) + position - int(segment["output_start"])
    if segments and position == segments[-1]["output_end"]:
        return int(segments[-1]["input_end"])
    raise ValueError("source_map_out_of_bounds")


def compose_input_map(
    source_span: dict[str, Any] | None,
    parent_map: list[dict[str, Any]],
    char_offset: int,
    source_value: str,
) -> list[dict[str, Any]]:
    if source_span is None:
        return []
    local = source_span.get("segments") or [
        {
            "input_start": 0,
            "input_end": len(source_value),
            "output_start": 0,
            "output_end": len(source_value),
        }
    ]
    composed: list[dict[str, Any]] = []
    base_input = _unmapped_position(char_offset, parent_map) if parent_map else 0
    for segment in local:
        if parent_map:
            output_start = _mapped_position(base_input + segment["output_start"], parent_map)
            output_end = _mapped_end(base_input + segment["output_end"], parent_map)
        else:
            output_start = char_offset + segment["output_start"]
            output_end = char_offset + segment["output_end"]
        composed.append(
            {
                "input_start": segment["input_start"],
                "input_end": segment["input_end"],
                "output_start": output_start,
                "output_end": output_end,
            }
        )
    return composed


def absolute_spans(
    spans: list[dict[str, Any]],
    layer: str,
    char_offset: int = 0,
    byte_offset: int = 0,
    source_span: dict[str, Any] | None = None,
    source_value: str | None = None,
    raw: str | None = None,
    input_map: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    absolute: list[dict[str, Any]] = []
    segments = input_map if input_map is not None else (source_span.get("segments", []) if source_span else [])
    if (
        raw is not None
        and source_span is not None
        and source_value is not None
        and not source_span.get("verbatim", True)
        and not segments
        and raw[char_offset : char_offset + len(source_value)] != source_value
    ):
        raise ValueError(f"missing_source_map:{source_span['field']}")
    raw_value = raw if raw is not None else ""
    for span in spans:
        if segments:
            start = _mapped_position(span["start"], segments)
            end = _mapped_end(span["end"], segments)
            byte_start = len(raw_value[:start].encode("utf-8"))
            byte_end = len(raw_value[:end].encode("utf-8"))
        else:
            start = char_offset + span["start"]
            end = char_offset + span["end"]
            byte_start = byte_offset + span["byte_start"]
            byte_end = byte_offset + span["byte_end"]
        absolute.append(
            {
                "field": span["field"],
                "layer": layer,
                "start": start,
                "end": end,
                "byte_start": byte_start,
                "byte_end": byte_end,
                "verbatim": span["verbatim"] and (source_span.get("verbatim", True) if source_span else True),
                "segments": span.get("segments", []),
            }
        )
    return absolute


def span_issues(result: ParserResult, raw: str, require_complete: bool = True) -> list[str]:
    issues: list[str] = []
    if require_complete:
        covered = {span.field for span in result.spans}
        issues.extend(f"missing_capture_span:{name}" for name in sorted(set(result.captures) - covered))
    final_layers: dict[str, str] = {}
    for span in result.spans:
        if span.field in result.captures:
            final_layers[span.field] = span.layer
    for span in result.spans:
        if not 0 <= span.start <= span.end <= len(raw):
            issues.append(f"capture_span_out_of_bounds:{span.field}")
            continue
        expected_byte_start = len(raw[: span.start].encode("utf-8"))
        expected_byte_end = len(raw[: span.end].encode("utf-8"))
        if (span.byte_start, span.byte_end) != (expected_byte_start, expected_byte_end):
            issues.append(f"capture_span_byte_mismatch:{span.field}")
        if (
            span.verbatim
            and span.field in result.captures
            and final_layers.get(span.field) == span.layer
            and raw[span.start : span.end] != result.captures.get(span.field)
        ):
            issues.append(f"capture_span_value_mismatch:{span.field}")
    for first, second in combinations(result.spans, 2):
        if first.layer != second.layer:
            continue
        overlaps = first.start < second.end and second.start < first.end
        if not overlaps:
            continue
        first_contains = first.start <= second.start and first.end >= second.end
        second_contains = second.start <= first.start and second.end >= first.end
        if first.start == second.start and first.end == second.end:
            if first.verbatim and second.verbatim:
                issues.append(f"capture_span_duplicate:{first.layer}:{first.field}:{second.field}")
        elif not first_contains and not second_contains and first.verbatim and second.verbatim:
            issues.append(f"capture_span_partial_overlap:{first.layer}:{first.field}:{second.field}")
    return list(dict.fromkeys(issues))
