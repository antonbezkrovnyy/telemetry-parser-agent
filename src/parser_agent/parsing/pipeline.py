import csv
import re
from typing import Any

from parser_agent.contracts import (
    FieldConstraint,
    Observation,
    ParserBaseline,
    ParserResult,
    PipelineStage,
    RecordField,
)
from parser_agent.limits import input_size_error, stage_count_error
from parser_agent.parsing import grok
from parser_agent.parsing.cee import parse_cee
from parser_agent.parsing.json_codec import parse_json
from parser_agent.parsing.leef import parse_leef
from parser_agent.parsing.syslog import parse_syslog
from parser_agent.parsing.transforms import decode_base64, decode_percent
from parser_agent.parsing.xml_codec import parse_xml
from parser_agent.provenance import absolute_spans, compose_input_map, relative_span

EXTENSION_KEY_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*)=")
CEF_HEADER_FIELDS = (
    "device_vendor",
    "device_product",
    "device_version",
    "signature_id",
    "name",
    "severity",
)


def failure(raw: str, error: str) -> dict[str, Any]:
    return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": error}


def split_cef_header_spans(raw: str) -> list[tuple[str, int, int]]:
    parts = []
    current: list[str] = []
    start = 0
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw):
            current.extend((char, raw[index + 1]))
            index += 2
            continue
        if char == "|":
            parts.append(("".join(current), start, index))
            current = []
            start = index + 1
        else:
            current.append(char)
        index += 1
    parts.append(("".join(current), start, len(raw)))
    return parts


def split_cef_header(raw: str) -> list[str]:
    return [part for part, _, _ in split_cef_header_spans(raw)]


def cef_unescape(value: str) -> str:
    escapes = {"n": "\n", "r": "\r", "=": "=", "\\": "\\", "|": "|", '"': '"'}
    result = []
    index = 0
    while index < len(value):
        if value[index] == "\\" and index + 1 < len(value):
            escaped = value[index + 1]
            if escaped in escapes:
                result.append(escapes[escaped])
            else:
                result.extend(("\\", escaped))
            index += 2
            continue
        result.append(value[index])
        index += 1
    return "".join(result)


def parse_cef_extension_details(extension: str) -> tuple[dict[str, str], list[tuple[str, int, int]]]:
    fields = {}
    spans = []
    position = 0
    while position < len(extension):
        while position < len(extension) and extension[position].isspace():
            position += 1
        if position == len(extension):
            break
        key_match = EXTENSION_KEY_RE.match(extension, position)
        if not key_match:
            raise ValueError(f"invalid_extension_key_at:{position}")
        key = key_match.group(1)
        if key in fields:
            raise ValueError(f"duplicate_extension_key:{key}")
        position = key_match.end()
        if position < len(extension) and extension[position] == '"':
            position += 1
            value_start = position
            while position < len(extension):
                if extension[position] == "\\" and position + 1 < len(extension):
                    position += 2
                    continue
                if extension[position] == '"':
                    break
                position += 1
            if position == len(extension):
                raise ValueError(f"unterminated_quoted_value:{key}")
            value_end = position
            value = extension[value_start:position]
            position += 1
            if position < len(extension) and not extension[position].isspace():
                raise ValueError(f"invalid_character_after_quoted_value:{key}:{extension[position]!r}")
        else:
            value_start = position
            value_end = len(extension)
            next_key = len(extension)
            while position < len(extension):
                if extension[position] == "\\" and position + 1 < len(extension):
                    position += 2
                    continue
                if extension[position].isspace():
                    boundary = position
                    while position < len(extension) and extension[position].isspace():
                        position += 1
                    if EXTENSION_KEY_RE.match(extension, position):
                        value_end = boundary
                        next_key = position
                        break
                    continue
                position += 1
            value = extension[value_start:value_end]
            position = next_key
        fields[key] = cef_unescape(value)
        spans.append((key, value_start, value_end))
    return fields, spans


def parse_cef_extension(extension: str) -> dict[str, str]:
    return parse_cef_extension_details(extension)[0]


def parse_cef(raw: str) -> dict[str, Any]:
    if not raw.startswith("CEF:"):
        return failure(raw, "invalid_cef_prefix: ожидается CEF:<version>")
    parts = split_cef_header_spans(raw)
    if len(parts) != 8:
        return failure(raw, f"invalid_cef_header:expected=7_unescaped_separators:actual={len(parts) - 1}")
    version = parts[0][0][4:]
    if not version:
        return failure(raw, "invalid_cef_version: пустая версия")
    fields = {"cef_version": cef_unescape(version)}
    spans = [relative_span("cef_version", raw, 4, parts[0][2], "cef", False)]
    for name, (value, start, end) in zip(CEF_HEADER_FIELDS, parts[1:7], strict=True):
        fields[name] = cef_unescape(value)
        spans.append(relative_span(name, raw, start, end, "cef", False))
    try:
        extension, extension_spans = parse_cef_extension_details(parts[7][0])
    except ValueError as error:
        return failure(raw, f"invalid_cef_extension:{error}")
    overlap = fields.keys() & extension.keys()
    if overlap:
        return failure(raw, f"cef_field_collision:{sorted(overlap)}")
    fields.update(extension)
    spans.extend(
        relative_span(name, raw, parts[7][1] + start, parts[7][1] + end, "cef", False)
        for name, start, end in extension_spans
    )
    return {"ok": True, "fields": fields, "spans": spans, "residual": "", "error": None}


def delimited_params(params: dict[str, Any], allowed: set[str]) -> str | None:
    unknown = set(params) - allowed
    if unknown:
        return f"unsupported_params:{sorted(unknown)}:allowed={sorted(allowed)}"
    for name in ("delimiter", "pair_separator"):
        if name in params and (not isinstance(params[name], str) or len(params[name]) != 1):
            return f"invalid_param:{name}:ожидается один символ"
    for name in ("quotechar", "escapechar"):
        if (
            name in params
            and params[name] is not None
            and (not isinstance(params[name], str) or len(params[name]) != 1)
        ):
            return f"invalid_param:{name}:ожидается один символ или null"
    for name in ("label_separator", "key_value_separator"):
        if name in params and params[name] is not None and (not isinstance(params[name], str) or not params[name]):
            return f"invalid_param:{name}:ожидается непустая строка или null"
    if "positional_prefix" in params and not isinstance(params["positional_prefix"], str):
        return "invalid_param:positional_prefix:ожидается строка"
    for name in (
        "doublequote",
        "skipinitialspace",
        "strict",
        "strip_keys",
        "strip_values",
        "allow_positionals",
        "allow_empty_keys",
        "allow_empty_fields",
        "allow_empty_values",
    ):
        if name in params and not isinstance(params[name], bool):
            return f"invalid_param:{name}:ожидается boolean"
    for name in ("expected_columns", "expected_pairs"):
        if name in params and (not isinstance(params[name], int) or isinstance(params[name], bool) or params[name] < 1):
            return f"invalid_param:{name}:ожидается целое число >= 1"
    if "duplicate_policy" in params and (
        not isinstance(params["duplicate_policy"], str) or params["duplicate_policy"] not in {"error", "first", "last"}
    ):
        return "invalid_param:duplicate_policy:ожидается error, first или last"
    if "positional_names" in params:
        names = params["positional_names"]
        if not isinstance(names, dict):
            return 'invalid_param:positional_names:ожидается объект {"1": "field_name"}'
        for index, field_name in names.items():
            if not isinstance(index, str) or not index.isdigit() or int(index) < 1:
                return "invalid_param:positional_names:ключи должны быть номерами колонок начиная с 1"
            if not isinstance(field_name, str) or not field_name:
                return "invalid_param:positional_names:имена полей должны быть непустыми строками"
    if "field_names" in params:
        names = params["field_names"]
        if not isinstance(names, list) or any(not isinstance(name, str) or not name for name in names):
            return "invalid_param:field_names:ожидается список непустых строк"
    return None


def read_delimited_row(raw: str, delimiter: str, params: dict[str, Any]) -> list[str]:
    quotechar = params.get("quotechar", '"')
    rows = list(
        csv.reader(
            [raw],
            delimiter=delimiter,
            quotechar=quotechar,
            escapechar=params.get("escapechar"),
            doublequote=params.get("doublequote", True),
            skipinitialspace=params.get("skipinitialspace", False),
            strict=params.get("strict", True),
            quoting=csv.QUOTE_NONE if quotechar is None else csv.QUOTE_MINIMAL,
        )
    )
    if len(rows) != 1:
        raise ValueError(f"expected_one_record:actual={len(rows)}")
    return rows[0]


def read_delimited_cells(raw: str, delimiter: str, params: dict[str, Any]) -> tuple[list[str], list[tuple[int, int]]]:
    row = read_delimited_row(raw, delimiter, params)
    quotechar = params.get("quotechar", '"')
    escapechar = params.get("escapechar")
    doublequote = params.get("doublequote", True)
    skipinitialspace = params.get("skipinitialspace", False)
    spans = []
    cell_start = 0
    in_quotes = False
    index = 0
    while index <= len(raw):
        if index == len(raw) or (raw[index] == delimiter and not in_quotes):
            start = cell_start
            end = index
            if skipinitialspace:
                while start < end and raw[start] == " ":
                    start += 1
            if quotechar and start < end and raw[start] == quotechar:
                start += 1
                if end > start and raw[end - 1] == quotechar:
                    end -= 1
            spans.append((start, end))
            cell_start = index + 1
            index += 1
            continue
        char = raw[index]
        if escapechar and char == escapechar and index + 1 < len(raw):
            index += 2
            continue
        if quotechar and char == quotechar:
            if in_quotes and doublequote and index + 1 < len(raw) and raw[index + 1] == quotechar:
                index += 2
                continue
            in_quotes = not in_quotes
        index += 1
    if len(spans) != len(row):
        raise ValueError(f"span_cell_count_mismatch:expected={len(row)}:actual={len(spans)}")
    return row, spans


def value_span(raw: str, start: int, end: int, strip: bool, quotechar: str | None = None) -> tuple[int, int]:
    if quotechar and start < end and raw[start] == quotechar:
        start += 1
        if end > start and raw[end - 1] == quotechar:
            end -= 1
    if strip:
        while start < end and raw[start].isspace():
            start += 1
        while end > start and raw[end - 1].isspace():
            end -= 1
    return start, end


def labeled_value_start(raw: str, start: int, end: int, separator: str, escapechar: str | None) -> int:
    index = start
    while index < end:
        if escapechar and raw[index] == escapechar and index + 1 < end:
            index += 2
            continue
        if raw.startswith(separator, index):
            return index + len(separator)
        index += 1
    raise ValueError("span_label_not_found")


def decode_labeled_value(value: str, separator: str, params: dict[str, Any]) -> str:
    quotechar = params.get("quotechar", '"')
    if not quotechar or not value.startswith(quotechar):
        return value
    decoded = read_delimited_row(value, separator, params)
    if len(decoded) != 1:
        raise ValueError("quoted_labeled_value_must_contain_one_field")
    return decoded[0]


def positional_key(params: dict[str, Any], index: int) -> str:
    if str(index) in params.get("positional_names", {}):
        return str(params["positional_names"][str(index)])
    if "field_names" in params:
        return str(params["field_names"][index - 1])
    return f"{params.get('positional_prefix', 'column_')}{index}"


def assign_field(fields: dict[str, str], key: str, value: str, policy: str) -> str | None:
    if key not in fields:
        fields[key] = value
        return None
    if policy == "error":
        return f"duplicate_field:{key}:используйте duplicate_policy=first|last при допустимых дублях"
    if policy == "last":
        fields[key] = value
    return None


def parse_csv(raw: str, params: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "delimiter",
        "quotechar",
        "escapechar",
        "doublequote",
        "skipinitialspace",
        "strict",
        "label_separator",
        "positional_prefix",
        "positional_names",
        "field_names",
        "strip_keys",
        "strip_values",
        "allow_positionals",
        "allow_empty_keys",
        "allow_empty_fields",
        "expected_columns",
        "duplicate_policy",
    }
    param_error = delimited_params(params, allowed)
    if param_error:
        return failure(raw, param_error)
    if not raw:
        return failure(raw, "empty_csv_record")
    delimiter = params.get("delimiter", ",")
    label_separator = params.get("label_separator")
    strip_keys = params.get("strip_keys", True)
    strip_values = params.get("strip_values", False)
    allow_positionals = params.get("allow_positionals", True)
    allow_empty_keys = params.get("allow_empty_keys", False)
    allow_empty_fields = params.get("allow_empty_fields", True)
    duplicate_policy = params.get("duplicate_policy", "error")
    try:
        row, cell_spans = read_delimited_cells(raw, delimiter, params)
    except (csv.Error, ValueError) as error:
        return failure(raw, f"invalid_csv:{error}")
    if "expected_columns" in params and len(row) != params["expected_columns"]:
        return failure(raw, f"unexpected_columns:expected={params['expected_columns']}:actual={len(row)}")
    if "field_names" in params and len(row) != len(params["field_names"]):
        return failure(raw, f"field_names_mismatch:expected={len(params['field_names'])}:actual={len(row)}")
    fields: dict[str, str] = {}
    field_spans: dict[str, dict[str, Any]] = {}
    labeled = 0
    for index, cell in enumerate(row, 1):
        key = positional_key(params, index)
        value = cell
        value_start, value_end = cell_spans[index - 1]
        if label_separator and label_separator in cell:
            key, value = cell.split(label_separator, 1)
            value_start = labeled_value_start(raw, value_start, value_end, label_separator, params.get("escapechar"))
            try:
                value = decode_labeled_value(value, delimiter, params)
            except (csv.Error, ValueError) as error:
                return failure(raw, f"invalid_quoted_value:{key}:{error}")
            labeled += 1
        elif label_separator and not allow_positionals:
            return failure(raw, f"missing_csv_label:column={index}:value={cell!r}")
        key = key.strip() if strip_keys else key
        value = value.strip() if strip_values else value
        if not key and not allow_empty_keys:
            return failure(raw, f"empty_csv_key:column={index}:используйте allow_empty_keys=true при необходимости")
        if not value and not allow_empty_fields:
            return failure(raw, f"empty_csv_field:{key}:используйте allow_empty_fields=true при необходимости")
        duplicate_error = assign_field(fields, key, value, duplicate_policy)
        if duplicate_error:
            return failure(raw, duplicate_error)
        value_start, value_end = value_span(raw, value_start, value_end, strip_values, params.get("quotechar", '"'))
        if key not in field_spans or duplicate_policy == "last":
            field_spans[key] = relative_span(key, raw, value_start, value_end, "csv", False)
    return {
        "ok": True,
        "fields": fields,
        "spans": list(field_spans.values()),
        "residual": "",
        "error": None,
        "evidence": {"columns": len(row), "labeled_fields": labeled, "positional_fields": len(row) - labeled},
    }


def parse_kv(raw: str, params: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "pair_separator",
        "key_value_separator",
        "quotechar",
        "escapechar",
        "doublequote",
        "skipinitialspace",
        "strict",
        "positional_prefix",
        "positional_names",
        "strip_keys",
        "strip_values",
        "allow_positionals",
        "allow_empty_keys",
        "allow_empty_values",
        "expected_pairs",
        "duplicate_policy",
    }
    param_error = delimited_params(params, allowed)
    if param_error:
        return failure(raw, param_error)
    if not raw:
        return failure(raw, "empty_kv_record")
    pair_separator = params.get("pair_separator", ",")
    key_value_separator = params.get("key_value_separator", "=")
    strip_keys = params.get("strip_keys", True)
    strip_values = params.get("strip_values", False)
    allow_positionals = params.get("allow_positionals", False)
    allow_empty_keys = params.get("allow_empty_keys", False)
    allow_empty_values = params.get("allow_empty_values", True)
    duplicate_policy = params.get("duplicate_policy", "error")
    try:
        row, cell_spans = read_delimited_cells(raw, pair_separator, params)
    except (csv.Error, ValueError) as error:
        return failure(raw, f"invalid_kv:{error}")
    if "expected_pairs" in params and len(row) != params["expected_pairs"]:
        return failure(raw, f"unexpected_pairs:expected={params['expected_pairs']}:actual={len(row)}")
    fields: dict[str, str] = {}
    field_spans: dict[str, dict[str, Any]] = {}
    positional = 0
    for index, cell in enumerate(row, 1):
        value_start, value_end = cell_spans[index - 1]
        if key_value_separator not in cell:
            if not allow_positionals:
                return failure(raw, f"missing_kv_separator:column={index}:value={cell!r}")
            key = positional_key(params, index)
            value = cell
            positional += 1
        else:
            key, value = cell.split(key_value_separator, 1)
            value_start = labeled_value_start(
                raw, value_start, value_end, key_value_separator, params.get("escapechar")
            )
            try:
                value = decode_labeled_value(value, pair_separator, params)
            except (csv.Error, ValueError) as error:
                return failure(raw, f"invalid_quoted_value:{key}:{error}")
        key = key.strip() if strip_keys else key
        value = value.strip() if strip_values else value
        if not key and not allow_empty_keys:
            return failure(raw, f"empty_kv_key:column={index}:используйте allow_empty_keys=true при необходимости")
        if not value and not allow_empty_values:
            return failure(raw, f"empty_kv_value:{key}:используйте allow_empty_values=true при необходимости")
        duplicate_error = assign_field(fields, key, value, duplicate_policy)
        if duplicate_error:
            return failure(raw, duplicate_error)
        value_start, value_end = value_span(raw, value_start, value_end, strip_values, params.get("quotechar", '"'))
        if key not in field_spans or duplicate_policy == "last":
            field_spans[key] = relative_span(key, raw, value_start, value_end, "kv", False)
    return {
        "ok": True,
        "fields": fields,
        "spans": list(field_spans.values()),
        "residual": "",
        "error": None,
        "evidence": {"pairs": len(row), "positional_fields": positional},
    }


def try_parse(codec: str, raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    size_error = input_size_error(raw)
    if size_error:
        return failure(raw, size_error)
    params = params or {}
    if codec == "grok":
        if set(params) != {"pattern", "patterns"}:
            return failure(raw, "invalid_grok_params: ожидаются pattern и patterns")
        if not isinstance(params["pattern"], str) or not isinstance(params["patterns"], dict):
            return failure(raw, "invalid_grok_params: pattern — строка, patterns — объект ИМЯ → regex")
        result = grok.execute_pattern(params["pattern"], raw, params["patterns"])
        return {
            "ok": result["ok"],
            "fields": result["captures"],
            "spans": result["spans"],
            "residual": result["residual"],
            "error": result["error"],
        }
    if codec == "json":
        return parse_json(raw, params)
    if codec == "xml":
        return parse_xml(raw, params)
    if codec == "leef":
        return parse_leef(raw, params)
    if codec == "cee":
        return parse_cee(raw, params)
    if codec == "syslog":
        return parse_syslog(raw, params)
    if codec == "base64":
        return decode_base64(raw, params)
    if codec == "percent":
        return decode_percent(raw, params)
    if codec == "cef":
        if params:
            return failure(raw, f"unsupported_params:{sorted(params)}:для cef параметры не требуются")
        return parse_cef(raw)
    if codec == "csv":
        return parse_csv(raw, params)
    if codec == "kv":
        return parse_kv(raw, params)
    return failure(raw, f"unsupported_codec:{codec}:expected=grok|cef|csv|kv|json|xml|leef|cee|syslog|base64|percent")


def source_value(
    stages: list[PipelineStage],
    index: int,
    raw: str,
    context: dict[str, str],
) -> tuple[str | None, str | None]:
    stage = stages[index]
    if index == 0:
        if stage.source != "raw":
            return None, f"invalid_source:{stage.source}:первая стадия должна использовать raw"
        return raw, None
    prefix = f"stages.{stages[index - 1].name}.fields."
    if not stage.source.startswith(prefix):
        return None, f"invalid_source:{stage.source}:ожидается {prefix}<field>"
    field = stage.source[len(prefix) :]
    if not field or "." in field:
        return None, f"invalid_source_field:{field}:укажите непосредственное поле предыдущей стадии"
    value = context.get(field)
    if not isinstance(value, str):
        return None, f"missing_source_field:{stage.source}:доступны {sorted(context)}"
    return value, None


def execute_pipeline(stages: list[PipelineStage], raw: str) -> dict[str, Any]:
    stage_error = stage_count_error(len(stages))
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
    size_error = input_size_error(raw)
    if size_error:
        return {
            "ok": False,
            "captures": {},
            "spans": [],
            "trace": [],
            "failed_layer": None,
            "residual": raw,
            "error": size_error,
        }
    if not stages:
        return {
            "ok": False,
            "captures": {},
            "spans": [],
            "trace": [],
            "failed_layer": None,
            "residual": raw,
            "error": "invalid_arguments: stages должен содержать хотя бы одну стадию",
        }
    captures: dict[str, str] = {}
    spans: list[dict[str, Any]] = []
    context: dict[str, str] = {}
    context_spans: list[dict[str, Any]] = []
    context_map: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    current = raw
    char_offset = 0
    byte_offset = 0
    stage_names = set()
    for index, stage in enumerate(stages):
        if stage.name in stage_names:
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": stage.name,
                "residual": current,
                "error": f"duplicate_stage_name:{stage.name}",
            }
        stage_names.add(stage.name)
        source_input, source_error = source_value(stages, index, raw, context)
        if source_error:
            trace.append({"stage": stage.name, "codec": stage.codec, "status": "error", "error": source_error})
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": stage.name,
                "residual": source_input or raw,
                "error": source_error,
            }
        current = source_input or ""
        source_span = None
        if index > 0:
            source_field = stage.source.rsplit(".fields.", 1)[1]
            source_span = next(
                (span for span in context_spans if span["field"] == source_field),
                None,
            )
            if source_span is None:
                return {
                    "ok": False,
                    "captures": captures,
                    "spans": spans,
                    "trace": trace,
                    "failed_layer": stage.name,
                    "residual": current or raw,
                    "error": f"missing_source_span:{source_field}",
                }
            char_offset = source_span["start"]
            byte_offset = source_span["byte_start"]
        input_map = compose_input_map(source_span, context_map, char_offset, current)
        result = try_parse(stage.codec, current, stage.params)
        stage_spans = absolute_spans(
            result.get("spans", []),
            stage.name,
            char_offset,
            byte_offset,
            source_span,
            current,
            raw,
            input_map,
        )
        trace.append(
            {
                "stage": stage.name,
                "codec": stage.codec,
                "source": stage.source,
                "status": "ok" if result["ok"] else "error",
                "fields_extracted": len(result["fields"]),
                "error": result["error"],
            }
        )
        if not result["ok"]:
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": stage.name,
                "residual": result["residual"],
                "error": result["error"],
            }
        spans.extend(stage_spans)
        collision = {
            name for name in captures.keys() & result["fields"].keys() if captures[name] != result["fields"][name]
        }
        shadowed_source_field = stage.source.rsplit(".fields.", 1)[-1] if index > 0 else None
        blocking_collision = collision - {shadowed_source_field}
        if blocking_collision:
            error = f"stage_field_collision:{stage.name}:{sorted(blocking_collision)}"
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": stage.name,
                "residual": current,
                "error": error,
            }
        captures.update(result["fields"])
        context = result["fields"]
        context_spans = stage_spans
        context_map = input_map
        if result["residual"]:
            return {
                "ok": False,
                "captures": captures,
                "spans": spans,
                "trace": trace,
                "failed_layer": stage.name,
                "residual": result["residual"],
                "error": "nonempty_stage_residual",
            }
    return {
        "ok": True,
        "captures": captures,
        "spans": spans,
        "trace": trace,
        "failed_layer": None,
        "residual": "",
        "error": None,
    }


def evaluate_observations(
    stages: list[PipelineStage],
    record_schema: list[RecordField],
    observations: list[Observation],
    constraints: list[FieldConstraint] | None = None,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for index, observation in enumerate(observations, 1):
        parser_result = ParserResult.model_validate(execute_pipeline(stages, observation.raw))
        validation = grok.validate_result(parser_result, record_schema, constraints)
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
    stages: list[PipelineStage],
    record_schema: list[RecordField],
    observations: list[Observation],
    baseline: ParserBaseline | None,
    constraints: list[FieldConstraint] | None = None,
) -> dict[str, Any]:
    candidate = evaluate_observations(stages, record_schema, observations, constraints)
    result = {"ok": candidate["ok"], "candidate": candidate}
    if baseline:
        if baseline.kind != "pipeline":
            previous = {"ok": False, "issues": ["baseline_kind_must_be_pipeline"]}
        elif baseline.require_backward_compatibility:
            previous = evaluate_observations(
                stages,
                record_schema,
                baseline.observations,
                constraints,
            )
        else:
            previous = evaluate_observations(
                baseline.stages,
                baseline.record_schema or record_schema,
                baseline.observations,
                baseline.constraints,
            )
        result["baseline"] = previous
        result["ok"] = result["ok"] and previous["ok"]
    return result


def probe_format(raw: str) -> dict[str, Any]:
    size_error = input_size_error(raw)
    if size_error:
        return {"ok": False, "candidates": [], "evidence": {"error": size_error}}
    candidates: list[dict[str, Any]] = []
    errors: dict[str, Any] = {}
    cef = parse_cef(raw)
    if cef["ok"]:
        candidates.append(
            {
                "format": "cef",
                "evidence": {"cef_header_and_extension_valid": True, "fields": len(cef["fields"])},
            }
        )
    else:
        errors["cef_error"] = cef["error"]
    csv_params = {"delimiter": ",", "quotechar": '"', "label_separator": ":", "strip_values": True}
    csv_result = parse_csv(raw, csv_params)
    if csv_result["ok"] and len(csv_result["fields"]) > 1:
        candidates.append(
            {
                "format": "csv",
                "params": csv_params,
                "evidence": csv_result["evidence"],
            }
        )
    else:
        errors["csv_error"] = csv_result["error"]
    kv_params = {
        "pair_separator": ",",
        "key_value_separator": ":",
        "quotechar": '"',
        "allow_positionals": True,
        "strip_values": True,
    }
    kv_result = parse_kv(raw, kv_params)
    if kv_result["ok"] and len(kv_result["fields"]) > 1:
        candidates.append(
            {
                "format": "kv",
                "params": kv_params,
                "evidence": kv_result["evidence"],
            }
        )
    else:
        errors["kv_error"] = kv_result["error"]
    return {"ok": True, "candidates": candidates, "evidence": {} if candidates else errors}
