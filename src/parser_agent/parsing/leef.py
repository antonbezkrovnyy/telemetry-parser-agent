import re
from typing import Any

from parser_agent.limits import MAX_CODEC_FIELDS, input_size_error
from parser_agent.provenance import relative_span

LEEF_KEY = re.compile(r"([A-Za-z][A-Za-z0-9_]*)=")
LEEF_HEADER_FIELDS = (
    "device_vendor",
    "device_product",
    "device_version",
    "event_id",
)


def leef_unescape(value: str, delimiter: str) -> str:
    escapes = {"n": "\n", "r": "\r", "t": "\t", "=": "=", "\\": "\\", "|": "|"}
    if delimiter and delimiter.isprintable():
        escapes[delimiter] = delimiter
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


def parse_leef_extension(extension: str, delimiter: str) -> tuple[dict[str, str], list[dict[str, Any]]]:
    fields: dict[str, str] = {}
    spans: list[dict[str, Any]] = []
    position = 0
    while position < len(extension):
        while position < len(extension) and extension[position].isspace():
            position += 1
        if position == len(extension):
            break
        key_match = LEEF_KEY.match(extension, position)
        if not key_match:
            raise ValueError(f"invalid_leef_extension_key:{position}")
        key = key_match.group(1)
        if key in fields:
            raise ValueError(f"duplicate_leef_extension_key:{key}")
        position = key_match.end()
        value_start = position
        value_end = len(extension)
        next_pair = len(extension)
        while position < len(extension):
            if extension[position] == "\\" and position + 1 < len(extension):
                position += 2
                continue
            if extension.startswith(delimiter, position):
                value_end = position
                next_pair = position + len(delimiter)
                break
            position += 1
        fields[key] = leef_unescape(extension[value_start:value_end], delimiter)
        spans.append(relative_span(key, extension, value_start, value_end, "leef", False))
        position = next_pair
    return fields, spans


def delimiter_value(raw: str) -> str:
    if not raw:
        return "\t"
    if raw.startswith(("x", "X")) and len(raw) == 3:
        try:
            return chr(int(raw[1:], 16))
        except ValueError as error:
            raise ValueError("invalid_leef_delimiter_hex") from error
    if len(raw) == 1:
        return raw
    raise ValueError("invalid_leef_delimiter")


def parse_leef(raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    params = params or {}
    if params:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": f"unsupported_params:{sorted(params)}",
        }
    size_error = input_size_error(raw)
    if size_error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": size_error}
    from parser_agent.parsing.pipeline import split_cef_header_spans

    parts = split_cef_header_spans(raw)
    if not raw.startswith("LEEF:") or len(parts) not in {5, 6, 7}:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_leef_header",
        }
    version = parts[0][0][5:]
    if (
        (version == "1.0" and len(parts) not in {5, 6})
        or (version == "2.0" and len(parts) not in {6, 7})
        or version not in {"1.0", "2.0"}
    ):
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": f"unsupported_leef_version:{version}",
        }
    fields = {"leef_version": version}
    spans = [relative_span("leef_version", raw, 5, parts[0][2], "leef", False)]
    for name, (value, start, end) in zip(LEEF_HEADER_FIELDS, parts[1:5], strict=True):
        fields[name] = leef_unescape(value, "|")
        spans.append(relative_span(name, raw, start, end, "leef", False))
    try:
        delimiter = "\t" if version == "1.0" else delimiter_value(parts[5][0])
        has_extension = (version == "1.0" and len(parts) == 6) or (version == "2.0" and len(parts) == 7)
        extension_text = parts[-1][0] if has_extension else ""
        extension, extension_spans = parse_leef_extension(extension_text, delimiter)
    except ValueError as error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": str(error)}
    if fields.keys() & extension.keys():
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "leef_field_collision",
        }
    if len(fields) + len(extension) > MAX_CODEC_FIELDS:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "too_many_leef_fields",
        }
    fields.update(extension)
    spans.extend(
        relative_span(
            span["field"],
            raw,
            parts[-1][1] + span["start"],
            parts[-1][1] + span["end"],
            "leef",
            span["verbatim"],
            span.get("segments", []),
        )
        for span in extension_spans
    )
    return {"ok": True, "fields": fields, "spans": spans, "residual": "", "error": None}
