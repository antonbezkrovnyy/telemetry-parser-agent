import json
import re
from typing import Any

from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    CoverageBinding,
    CoverageIssue,
    CoverageReport,
    FieldConstraint,
    InitialInterpretation,
    Observation,
    ParserBaseline,
    ParserDefinition,
    ParserResult,
    RecordField,
    ValueOccurrence,
    VerificationReport,
)
from parser_agent.parsing import grok, pipeline
from parser_agent.provenance import span_issues


def locate_value(raw: str, value: str) -> list[ValueOccurrence]:
    occurrences = []
    position = raw.find(value)
    while position >= 0:
        occurrences.append(ValueOccurrence(start=position, end=position + len(value)))
        position = raw.find(value, position + len(value))
    return occurrences


def analysis_contract_issues(analysis: InitialInterpretation, raw: str) -> list[str]:
    issues = []
    names = set()
    for item in analysis.observed_values:
        if item.proposed_name in names:
            issues.append(f"duplicate_observed_field:{item.proposed_name}")
        names.add(item.proposed_name)
        if item.confidence == "observed" and item.value not in raw:
            issues.append(f"observed_value_not_in_raw:{item.proposed_name}")
    return issues


def confirm_analysis(analysis: InitialInterpretation, raw: str) -> InitialInterpretation:
    confirmed = analysis.model_copy(deep=True)
    for item in confirmed.observed_values:
        item.occurrences = locate_value(raw, item.value)
        item.ambiguous_location = len(item.occurrences) > 1
    return confirmed


def execute_parser(parser: ParserDefinition, raw: str) -> ParserResult:
    if parser.kind == "pipeline":
        return ParserResult.model_validate(pipeline.execute_pipeline(parser.stages, raw))
    patterns = {pattern.name: pattern.definition for pattern in parser.patterns}
    return ParserResult.model_validate(grok.execute_parser(parser.layers, patterns, raw))


def materialize_record(
    result: ParserResult,
    record_schema: list[RecordField],
    constraints: list[FieldConstraint],
    raw: str,
) -> dict[str, str]:
    record = {}
    for field in record_schema:
        if field.name == "residual":
            continue
        if field.name == "raw":
            record["raw"] = raw
            continue
        value = result.captures.get(field.name)
        if value is not None:
            record[field.name] = value
            continue
        if field.category == "static":
            constraint = next(
                (rule for rule in constraints if rule.field == field.name and rule.equals is not None), None
            )
            if constraint is not None:
                record[field.name] = str(constraint.equals)
    return record


_GROK_CAPTURE = re.compile(r"%\{([A-Za-z0-9_]+):([A-Za-z_][A-Za-z0-9_]*)\}")
_INLINE_CAPTURE = re.compile(r"\(\?<([A-Za-z_][A-Za-z0-9_]*)>([^)]*)\)")
_BROAD_REGEX = re.compile(r"(?<!\\)\.[*+]|\[(?:\\s\\S|\\d\\D|\\w\\W)\][*+]")
_IPV4_PORT = re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}:[0-9]{1,5}")


def _broad_capture_names(parser: ParserDefinition) -> set[str]:
    names = set()

    def inspect(pattern: str, definitions: dict[str, str]) -> None:
        for match in _GROK_CAPTURE.finditer(pattern):
            if _BROAD_REGEX.search(definitions.get(match.group(1), "")):
                names.add(match.group(2))
        for match in _INLINE_CAPTURE.finditer(pattern):
            if _BROAD_REGEX.search(match.group(2)):
                names.add(match.group(1))

    if parser.kind == "grok":
        definitions = {pattern.name: pattern.definition for pattern in parser.patterns}
        for layer in parser.layers:
            inspect(layer.pattern, definitions)
    else:
        for stage in parser.stages:
            if stage.codec == "grok":
                inspect(stage.params.get("pattern", ""), stage.params.get("patterns", {}))
    return names


def structured_value_probe(value: str) -> list[str]:
    formats = []
    stripped = value.strip()
    if stripped.startswith(("{", "[")):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            formats.append("json")
    formats.extend(candidate["format"] for candidate in pipeline.probe_format(value)["candidates"])
    if _IPV4_PORT.fullmatch(stripped):
        formats.append("ip:port")
    return list(dict.fromkeys(formats))


def extraction_quality_issues(
    parser: ParserDefinition,
    analysis: InitialInterpretation,
    result: ParserResult,
    record_schema: list[RecordField],
    constraints: list[FieldConstraint],
    raw: str,
    bindings: list[CoverageBinding] | None = None,
) -> list[CoverageIssue]:
    if not result.ok:
        return []
    issues = []
    roles = {item.proposed_name: item.parser_requirement for item in analysis.observed_values}
    if not any(
        item.confidence == "observed" and item.parser_requirement in {"required_output", "optional_output"}
        for item in analysis.observed_values
    ):
        issues.append(
            CoverageIssue(
                code="opaque_analysis",
                message="No observed required/optional value provides a coverage trust anchor",
            )
        )
    bound_roles = dict(roles)
    for binding in bindings or []:
        role = roles.get(binding.observed_name)
        if role is not None:
            for field_name in binding.record_fields:
                bound_roles[field_name] = role
    record = materialize_record(result, record_schema, constraints, raw)
    internal = _internal_captures(parser)
    for field_name in sorted(_broad_capture_names(parser) & record.keys()):
        if field_name in internal or field_name in {"raw", "residual"} or record[field_name] == raw:
            continue
        if field_name not in bound_roles:
            issues.append(
                CoverageIssue(
                    code="broad_capture_without_role",
                    field=field_name,
                    message="A broad capture has no observed semantic role",
                )
            )
    for field_name, value in record.items():
        if field_name in internal or field_name in {"raw", "residual"} or value == raw or len(value) * 4 <= len(raw):
            continue
        formats = structured_value_probe(value)
        if formats:
            issues.append(
                CoverageIssue(
                    code="structured_terminal_value",
                    field=field_name,
                    message=f"Terminal value contains nested structure: {','.join(formats)}",
                )
            )
    return issues


def assess_coverage(
    analysis: InitialInterpretation,
    result: ParserResult,
    record_schema: list[RecordField],
    constraints: list[FieldConstraint],
    raw: str,
    bindings: list[CoverageBinding] | None = None,
) -> CoverageReport:
    proposed_bindings = bindings or []
    schema = {field.name: field for field in record_schema}
    record = materialize_record(result, record_schema, constraints, raw)
    observed_names = {item.proposed_name for item in analysis.observed_values}
    applicable_names = {
        item.proposed_name
        for item in analysis.observed_values
        if item.confidence == "observed" and item.parser_requirement in {"required_output", "optional_output"}
    }
    bindings_by_observed = {}
    bound_fields = {}
    covered = set()
    issues = []
    for proposed_binding in proposed_bindings:
        name = proposed_binding.observed_name
        if name in bindings_by_observed:
            issues.append(
                CoverageIssue(
                    code="duplicate_coverage_binding",
                    field=name,
                    message="An observed value has more than one coverage binding",
                )
            )
        else:
            bindings_by_observed[name] = proposed_binding
        if name not in observed_names:
            issues.append(
                CoverageIssue(
                    code="binding_unknown_observed_value",
                    field=name,
                    message="A coverage binding references an unknown observed value",
                )
            )
        elif name not in applicable_names:
            issues.append(
                CoverageIssue(
                    code="binding_not_applicable",
                    field=name,
                    message="Only observed required or optional values can have coverage bindings",
                )
            )
        if (proposed_binding.relation == "decomposes") != (len(proposed_binding.record_fields) > 1):
            issues.append(
                CoverageIssue(
                    code="binding_arity_mismatch",
                    field=name,
                    message="Exact/contains require one field; decomposes requires at least two fields",
                )
            )
        for field_name in proposed_binding.record_fields:
            if field_name not in schema:
                issues.append(
                    CoverageIssue(
                        code="binding_field_not_declared",
                        field=field_name,
                        evidence_value=name,
                        message="A coverage binding references a field outside the record schema",
                    )
                )
            if field_name in bound_fields:
                issues.append(
                    CoverageIssue(
                        code="binding_field_reused",
                        field=field_name,
                        evidence_value=name,
                        message="A record field cannot prove multiple observed values",
                    )
                )
            else:
                bound_fields[field_name] = name
    for item in analysis.observed_values:
        if item.proposed_name not in applicable_names:
            continue
        name = item.proposed_name
        field = schema.get(name)
        if field is not None and item.parser_requirement == "required_output" and not field.required:
            issues.append(
                CoverageIssue(
                    code="required_output_contract_mismatch",
                    field=name,
                    evidence_value=item.value,
                    message="A required observed value is declared optional",
                )
            )
            continue
        actual = record.get(name)
        binding = bindings_by_observed.get(name)
        if field is not None and actual == item.value:
            if binding is not None:
                issues.append(
                    CoverageIssue(
                        code="binding_redundant_exact_match",
                        field=name,
                        evidence_value=item.value,
                        message="A directly matched observed value does not need a binding",
                    )
                )
            elif name in covered:
                issues.append(
                    CoverageIssue(
                        code="binding_field_reused",
                        field=name,
                        evidence_value=item.value,
                        message="A record field cannot prove multiple observed values",
                    )
                )
            else:
                covered.add(name)
            continue
        if binding is None:
            if field is None:
                issues.append(
                    CoverageIssue(
                        code="observed_field_not_declared",
                        field=name,
                        evidence_value=item.value,
                        message="An observed value has no field in the record schema",
                    )
                )
            else:
                issues.append(
                    CoverageIssue(
                        code="uncovered_observed_field",
                        field=name,
                        evidence_value=item.value,
                        message=f"Observed value is not materialized; actual={actual!r}",
                    )
                )
            continue
        if (
            name not in applicable_names
            or any(field_name not in schema for field_name in binding.record_fields)
            or (binding.relation == "decomposes") != (len(binding.record_fields) > 1)
        ):
            continue
        required_mismatch = False
        for field_name in binding.record_fields:
            target = schema[field_name]
            if item.parser_requirement == "required_output" and not target.required:
                issues.append(
                    CoverageIssue(
                        code="required_output_contract_mismatch",
                        field=field_name,
                        evidence_value=item.value,
                        message=f"Required observed value {name} is bound to optional field {field_name}",
                    )
                )
                required_mismatch = True
        if required_mismatch:
            continue
        actual_values = [record.get(field_name) for field_name in binding.record_fields]
        if binding.relation == "decomposes":
            present_values = [value for value in actual_values if value]
            if len(present_values) != len(set(present_values)):
                issues.append(
                    CoverageIssue(
                        code="binding_ambiguous_values",
                        field=name,
                        evidence_value=item.value,
                        message="A decomposition cannot reuse one identical value for multiple fields",
                    )
                )
                continue
            matched = len(actual_values) > 1 and all(value and value in item.value for value in actual_values)
        else:
            bound_value = actual_values[0]
            matched = (
                bound_value is not None
                and bound_value != ""
                and (bound_value == item.value if binding.relation == "exact" else bound_value in item.value)
            )
        if not matched:
            issues.append(
                CoverageIssue(
                    code="binding_value_mismatch",
                    field=name,
                    evidence_value=item.value,
                    message=(
                        f"Coverage binding {binding.relation} to {binding.record_fields} "
                        f"does not match actual values {actual_values!r}"
                    ),
                )
            )
            continue
        if any(field_name in covered for field_name in binding.record_fields):
            issues.append(
                CoverageIssue(
                    code="binding_field_reused",
                    field=name,
                    evidence_value=item.value,
                    message="A record field cannot prove multiple observed values",
                )
            )
            continue
        covered.update(binding.record_fields)
    return CoverageReport(
        ok=not issues,
        covered_fields=sorted(covered),
        issues=issues,
        bindings=proposed_bindings,
    )


def _internal_captures(parser: ParserDefinition) -> set[str]:
    if parser.kind == "grok":
        return {layer.source for layer in parser.layers[1:]}
    internal = set()
    for stage in parser.stages[1:]:
        if ".fields." in stage.source:
            internal.add(stage.source.rsplit(".fields.", 1)[1])
    return internal


def _contract_issues(
    parser: ParserDefinition,
    record_schema: list[RecordField],
    candidate_results: list[dict[str, Any]],
) -> list[str]:
    issues = []
    internal = _internal_captures(parser)
    schema_names = {field.name for field in record_schema}
    for result in candidate_results:
        for capture in result.get("captures", {}):
            if capture not in schema_names and capture not in internal:
                issues.append(f"undeclared_output_capture:{capture}")
    for field in record_schema:
        if field.name in {"raw", "residual"}:
            continue
        values = [result.get("record", {}).get(field.name) for result in candidate_results]
        present = [value for value in values if value is not None and value != ""]
        captured = any(field.name in result.get("captures", {}) for result in candidate_results)
        if field.category == "dynamic" and not captured:
            issues.append(f"unmaterialized_dynamic_field:{field.name}")
        if field.category == "static" and not captured:
            constraint = next(
                (rule for rule in parser.constraints if rule.field == field.name and rule.equals is not None),
                None,
            )
            if constraint is None:
                issues.append(f"unmaterialized_static_field:{field.name}")
        if field.category == "static" and len(set(present)) > 1:
            issues.append(f"unstable_static_field:{field.name}")
        if not field.required and not present:
            issues.append(f"unproven_optional_field:{field.name}")
    return list(dict.fromkeys(issues))


def evaluate_candidate(
    parser: ParserDefinition,
    record_schema: list[RecordField],
    observations: list[Observation],
    baseline: ParserBaseline | None = None,
    analysis: InitialInterpretation | None = None,
    analysis_raw: str | None = None,
    coverage_bindings: list[CoverageBinding] | None = None,
) -> VerificationReport:
    if coverage_bindings is not None:
        schema_names = {field.name for field in record_schema}
        coverage_bindings = [
            binding
            for binding in coverage_bindings
            if all(field_name in schema_names for field_name in binding.record_fields)
        ]
    if parser.kind == "pipeline":
        evaluation = pipeline.evaluate_observations(parser.stages, record_schema, observations, parser.constraints)
    else:
        evaluation = grok.evaluate_observations(
            parser.layers,
            {pattern.name: pattern.definition for pattern in parser.patterns},
            record_schema,
            observations,
            parser.constraints,
        )
    quality_issues: list[str] = []
    for observation, result in zip(observations, evaluation["results"], strict=True):
        parser_result = execute_parser(parser, observation.raw)
        detected_spans = span_issues(parser_result, observation.raw, require_complete=parser_result.ok)
        result["issues"].extend(detected_spans)
        result["ok"] = result["ok"] and not detected_spans
        result["record"] = materialize_record(parser_result, record_schema, parser.constraints, observation.raw)
        if analysis is not None and observation.raw == analysis_raw:
            applicable_bindings = coverage_bindings
            if applicable_bindings is not None:
                applicable_bindings = [
                    binding
                    for binding in applicable_bindings
                    if not any(
                        item.proposed_name == binding.observed_name
                        and result["record"].get(binding.observed_name) == item.value
                        for item in analysis.observed_values
                    )
                ]
            coverage = assess_coverage(
                analysis,
                parser_result,
                record_schema,
                parser.constraints,
                observation.raw,
                applicable_bindings,
            )
            detected = extraction_quality_issues(
                parser,
                analysis,
                parser_result,
                record_schema,
                parser.constraints,
                observation.raw,
                applicable_bindings,
            )
            coverage.issues.extend(detected)
            coverage.ok = not coverage.issues
            quality_issues.extend(f"extraction_quality:{issue.code}:{issue.field or ''}" for issue in detected)
            result["coverage"] = coverage.model_dump(mode="json")
            result["ok"] = result["ok"] and coverage.ok
    issues = [*quality_issues, *_contract_issues(parser, record_schema, evaluation["results"])]
    candidate_ok = bool(evaluation["results"]) and all(result["ok"] for result in evaluation["results"])
    report = VerificationReport(ok=candidate_ok and not issues, candidate=evaluation["results"], issues=issues)
    if baseline is not None:
        if baseline.kind != parser.kind:
            report.ok = False
            report.issues.append("baseline_kind_mismatch")
            return report
        if baseline.require_backward_compatibility:
            if baseline.kind == "pipeline":
                previous = pipeline.evaluate_observations(
                    parser.stages,
                    record_schema,
                    baseline.observations,
                    parser.constraints,
                )
            else:
                previous = grok.evaluate_observations(
                    parser.layers,
                    {pattern.name: pattern.definition for pattern in parser.patterns},
                    record_schema,
                    baseline.observations,
                    parser.constraints,
                )
        elif baseline.kind == "pipeline":
            previous = pipeline.evaluate_observations(
                baseline.stages,
                baseline.record_schema or record_schema,
                baseline.observations,
                baseline.constraints,
            )
        else:
            previous = grok.evaluate_observations(
                baseline.layers,
                baseline.patterns,
                baseline.record_schema or record_schema,
                baseline.observations,
                baseline.constraints,
            )
        report.baseline = previous["results"]
        report.ok = report.ok and previous["ok"]
        if not previous["ok"]:
            report.issues.append("baseline_regression_failed")
    if not report.ok and not report.issues:
        report.issues.append("candidate_validation_failed")
    return report


def assess_candidate(
    reference: CandidateReference,
    parser: ParserDefinition,
    record_schema: list[RecordField],
    raw: str,
    analysis: InitialInterpretation,
) -> CandidateEvidence:
    result = execute_parser(parser, raw)
    validation = grok.validate_result(result, record_schema, parser.constraints)
    validation["issues"].extend(span_issues(result, raw, require_complete=result.ok))
    validation["ok"] = not validation["issues"]
    coverage = assess_coverage(analysis, result, record_schema, parser.constraints, raw)
    record = materialize_record(result, record_schema, parser.constraints, raw)
    issues = [*validation["issues"], *(issue.message for issue in coverage.issues)]
    return CandidateEvidence(
        candidate=reference,
        matched=result.ok and validation["ok"] and coverage.ok,
        parser_result=result,
        coverage=coverage,
        record=record,
        validation_issues=validation["issues"],
        issues=issues,
    )


def apply_coverage_bindings(
    evidence: CandidateEvidence,
    analysis: InitialInterpretation,
    record_schema: list[RecordField],
    constraints: list[FieldConstraint],
    raw: str,
    bindings: list[CoverageBinding],
) -> CandidateEvidence:
    coverage = assess_coverage(
        analysis,
        evidence.parser_result,
        record_schema,
        constraints,
        raw,
        bindings,
    )
    return evidence.model_copy(
        update={
            "matched": (evidence.parser_result.ok and not evidence.validation_issues and coverage.ok),
            "coverage": coverage,
            "issues": [
                *evidence.validation_issues,
                *(issue.message for issue in coverage.issues),
            ],
        }
    )


def classify_change(
    candidate: ParserDefinition,
    record_schema: list[RecordField],
    baseline: ParserBaseline | None,
) -> str:
    if baseline is None:
        return "new_family"
    if baseline.kind != candidate.kind or baseline.record_schema != record_schema:
        return "new_variant"
    if candidate.constraints != baseline.constraints:
        return "new_variant"
    if candidate.kind == "grok":
        baseline_patterns = baseline.patterns
        candidate_patterns = {pattern.name: pattern.definition for pattern in candidate.patterns}
        if baseline.layers == candidate.layers and baseline_patterns.keys() == candidate_patterns.keys():
            changed = [name for name in candidate_patterns if candidate_patterns[name] != baseline_patterns[name]]
            if len(changed) == 1:
                return "extend_layer"
        if baseline.patterns == candidate_patterns and len(baseline.layers) == len(candidate.layers):
            changed_layers = [
                index
                for index, (previous, current) in enumerate(zip(baseline.layers, candidate.layers, strict=True))
                if previous != current
            ]
            if len(changed_layers) == 1:
                previous = baseline.layers[changed_layers[0]]
                current = candidate.layers[changed_layers[0]]
                if previous.name == current.name and previous.source == current.source:
                    return "extend_layer"
        return "new_variant"
    if len(baseline.stages) == len(candidate.stages):
        changed_stages = [
            index
            for index, (previous, current) in enumerate(zip(baseline.stages, candidate.stages, strict=True))
            if previous != current
        ]
        if len(changed_stages) == 1:
            previous_stage = baseline.stages[changed_stages[0]]
            current_stage = candidate.stages[changed_stages[0]]
            if (
                previous_stage.name == current_stage.name
                and previous_stage.source == current_stage.source
                and previous_stage.codec == current_stage.codec
            ):
                return "extend_layer"
    return "new_variant"
