import ipaddress
from typing import Any

import regex

from parser_agent.contracts import (
    FieldConstraint,
    GrokLayer,
    GrokPattern,
    Observation,
    ParserBaseline,
    ParserResult,
    RecordField,
)
from parser_agent.limits import input_size_error, stage_count_error
from parser_agent.provenance import absolute_spans, relative_span

GROK_PATTERNS: dict[str, str] = {}
MAX_EXPANDED_GROK_LENGTH = 100_000
GROK_REFERENCE = regex.compile(r"%\{([A-Za-z0-9_]+)(?::([A-Za-z_][A-Za-z0-9_]*))?\}")


def compile_grok(pattern: str, patterns: dict[str, str]) -> regex.Pattern[str]:
    definitions = {**GROK_PATTERNS, **patterns}
    expanded = pattern
    if len(expanded) > MAX_EXPANDED_GROK_LENGTH:
        raise ValueError("grok_expanded_length_exceeded")
    for _ in range(20):
        changed = False

        def replace(match: regex.Match[str]) -> str:
            nonlocal changed
            name, capture = match.groups()
            if name not in definitions:
                raise ValueError(f"unknown_grok_pattern:{name}; добавьте его в patterns; встроенных имён нет")
            changed = True
            body = definitions[name]
            return f"(?<{capture}>{body})" if capture else f"(?:{body})"

        expanded = GROK_REFERENCE.sub(replace, expanded)
        if len(expanded) > MAX_EXPANDED_GROK_LENGTH:
            raise ValueError("grok_expanded_length_exceeded")
        if not changed:
            try:
                return regex.compile(expanded)
            except regex.error as error:
                raise ValueError(f"invalid_grok_regex:{error}") from error
    raise ValueError("grok_reference_depth_exceeded; проверьте циклические ссылки в patterns")


def run_grok(pattern: str, value: str, patterns: dict[str, str]) -> dict[str, Any]:
    size_error = input_size_error(value)
    if size_error:
        return {"ok": False, "captures": {}, "spans": [], "matched": "", "residual": value, "error": size_error}
    try:
        compiled = compile_grok(pattern, patterns)
        match = compiled.fullmatch(value, timeout=1)
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "captures": {}, "spans": [], "matched": "", "residual": value, "error": str(error)}
    if not match:
        return {
            "ok": False,
            "captures": {},
            "spans": [],
            "matched": "",
            "residual": value,
            "error": "no_match; pattern должен совпасть со всем входом слоя",
        }
    group_spans = {key: match.span(key) for key in match.groupdict()}
    return {
        "ok": True,
        "captures": {key: item for key, item in match.groupdict().items() if item is not None},
        "spans": [
            relative_span(key, value, group_spans[key][0], group_spans[key][1], "grok")
            for key, item in match.groupdict().items()
            if item is not None
        ],
        "matched": match.group(0),
        "residual": "",
        "error": None,
    }


def execute_pattern(pattern: str, input_value: str, patterns: dict[str, str]) -> dict[str, Any]:
    if pattern in GROK_PATTERNS or pattern in patterns:
        pattern = f"%{{{pattern}}}"
    return run_grok(pattern, input_value, patterns)


def validate_patterns(patterns: list[GrokPattern]) -> list[str]:
    definitions = {pattern.name: pattern.definition for pattern in patterns}
    issues: list[str] = []
    for pattern in patterns:
        try:
            compile_grok(f"%{{{pattern.name}}}", definitions)
        except ValueError as error:
            issues.append(f"invalid_pattern:{pattern.name}:{error}")
            continue
        if not pattern.positive_examples:
            issues.append(f"missing_positive_examples:{pattern.name}")
        if not pattern.negative_examples:
            issues.append(f"missing_negative_examples:{pattern.name}")
        for example in pattern.positive_examples:
            result = run_grok(f"%{{{pattern.name}}}", example, definitions)
            if not result["ok"]:
                issues.append(f"positive_example_failed:{pattern.name}:{example!r}:{result['error']}")
        for example in pattern.negative_examples:
            result = run_grok(f"%{{{pattern.name}}}", example, definitions)
            if result["ok"]:
                issues.append(f"negative_example_matched:{pattern.name}:{example!r}")
    return issues


def execute_parser(layers: list[GrokLayer], patterns: dict[str, str], raw: str) -> dict[str, Any]:
    stage_error = stage_count_error(len(layers))
    if stage_error:
        return {
            "ok": False,
            "captures": {},
            "spans": [],
            "trace": [],
            "failed_layer": None,
            "residual": raw,
            "error": stage_error,
        }
    if not layers:
        return {
            "ok": False,
            "captures": {},
            "spans": [],
            "trace": [],
            "failed_layer": None,
            "residual": raw,
            "error": "invalid_arguments: layers должен содержать хотя бы один слой",
        }
    captures: dict[str, str] = {}
    spans: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    value = raw
    char_offset = 0
    byte_offset = 0
    for index, layer in enumerate(layers):
        if index == 0 and layer.source != "raw":
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": layer.name,
                "residual": value,
                "error": f"invalid_source:{layer.source}; первый слой должен иметь source=raw",
            }
        result = run_grok(layer.pattern, value, patterns)
        layer_spans = absolute_spans(result["spans"], layer.name, char_offset, byte_offset)
        spans.extend(layer_spans)
        trace.append({"layer": layer.name, "input": value, **result})
        if not result["ok"]:
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": layer.name,
                "residual": value,
                "error": result["error"],
            }
        captures.update(result["captures"])
        if index < len(layers) - 1:
            next_source = layers[index + 1].source
            if next_source not in result["captures"]:
                return {
                    "ok": False,
                    "captures": captures,
                    "spans": spans,
                    "trace": trace,
                    "failed_layer": layers[index + 1].name,
                    "residual": value,
                    "error": (
                        f"missing_source_capture:{next_source}; предыдущий слой {layer.name} "
                        f"вернул captures: {sorted(result['captures'])}"
                    ),
                }
            source_span = next(span for span in layer_spans if span["field"] == next_source)
            char_offset = source_span["start"]
            byte_offset = source_span["byte_start"]
            value = result["captures"][next_source]
        else:
            value = result["residual"]
    return {
        "ok": not value,
        "captures": captures,
        "spans": spans,
        "trace": trace,
        "failed_layer": None if not value else layers[-1].name,
        "residual": value,
        "error": None if not value else "nonempty_residual",
    }


def validate_result(
    parser_result: ParserResult,
    record_schema: list[RecordField],
    constraints: list[FieldConstraint] | None = None,
) -> dict[str, Any]:
    issues: list[str] = []
    captures = dict(parser_result.captures)
    for field in record_schema:
        if field.category != "static" or field.name in captures:
            continue
        rule = next(
            (rule for rule in constraints or [] if rule.field == field.name and rule.equals is not None),
            None,
        )
        if rule is not None:
            captures[field.name] = str(rule.equals)
    if not parser_result.ok:
        issues.append(f"parser:{parser_result.error or 'failed'}")
    for field in record_schema:
        name = field.name
        if name in {"raw", "residual"}:
            continue
        value = captures.get(name)
        if field.required and (value is None or value == ""):
            issues.append(f"missing_required_field:{name}")
            continue
        if value is None:
            continue
        field_type = field.type.lower()
        if "int" in field_type:
            try:
                int(value)
            except (TypeError, ValueError):
                issues.append(f"invalid_integer:{name}:actual={value}")
        if field_type.startswith("ip") or "ipv4" in field_type:
            try:
                ipaddress.ip_address(value)
            except ValueError:
                issues.append(f"invalid_ip:{name}:actual={value}")
        if "int" in field_type:
            try:
                numeric = int(value)
                if name == "pri" and not 0 <= numeric <= 191:
                    issues.append(f"invalid_pri_range:{name}:actual={value}:expected=0..191")
                if (name in {"src_port", "dst_port"} or name.endswith("_port")) and not 0 <= numeric <= 65535:
                    issues.append(f"invalid_port_range:{name}:actual={value}:expected=0..65535")
            except (TypeError, ValueError):
                pass
    for constraint in constraints or []:
        value = captures.get(constraint.field)
        if constraint.equals is not None and value is not None and value != str(constraint.equals):
            issues.append(f"value_mismatch:{constraint.field}:expected={constraint.equals}:actual={value}")
        if value is not None:
            for condition_field, allowed in constraint.allowed_when.items():
                if captures.get(condition_field) not in allowed:
                    issues.append(
                        f"forbidden_field:{constraint.field}:when={condition_field}={captures.get(condition_field)}"
                    )
        if (
            constraint.required_when
            and all(captures.get(name) in allowed for name, allowed in constraint.required_when.items())
            and (value is None or value == "")
        ):
            issues.append(f"missing_conditional_field:{constraint.field}")
    if parser_result.residual:
        issues.append("nonempty_residual")
    return {"ok": not issues, "issues": issues, "captures": captures}


def evaluate_observations(
    layers: list[GrokLayer],
    patterns: dict[str, str],
    record_schema: list[RecordField],
    observations: list[Observation],
    constraints: list[FieldConstraint] | None = None,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for index, observation in enumerate(observations, 1):
        if not observation.raw:
            results.append(
                {
                    "observation": index,
                    "ok": False,
                    "issues": ["invalid_observation: raw не должен быть пустой строкой"],
                }
            )
            continue
        parser_result = ParserResult.model_validate(execute_parser(layers, patterns, observation.raw))
        validation = validate_result(parser_result, record_schema, constraints)
        issues = list(validation["issues"])
        for name, expected in observation.expected.items():
            actual = parser_result.captures.get(name)
            if actual != str(expected):
                issues.append(f"capture_mismatch:{name}:expected={expected}:actual={actual}")
        results.append(
            {
                "observation": index,
                "ok": not issues,
                "captures": parser_result.captures,
                "spans": [span.model_dump(mode="json") for span in parser_result.spans],
                "residual": parser_result.residual,
                "failed_layer": parser_result.failed_layer,
                "issues": issues,
            }
        )
    return {"ok": bool(results) and all(item["ok"] for item in results), "results": results}


def evaluate_candidate(
    layers: list[GrokLayer],
    patterns: dict[str, str],
    record_schema: list[RecordField],
    observations: list[Observation],
    baseline: ParserBaseline | None,
    constraints: list[FieldConstraint] | None = None,
) -> dict[str, Any]:
    candidate = evaluate_observations(layers, patterns, record_schema, observations, constraints)
    result = {"ok": candidate["ok"], "candidate": candidate}
    if baseline:
        if baseline.require_backward_compatibility:
            previous = evaluate_observations(
                layers,
                patterns,
                record_schema,
                baseline.observations,
                constraints,
            )
        else:
            previous = evaluate_observations(
                baseline.layers,
                baseline.patterns,
                baseline.record_schema or record_schema,
                baseline.observations,
                baseline.constraints,
            )
        result["baseline"] = previous
        result["ok"] = result["ok"] and previous["ok"]
    return result
