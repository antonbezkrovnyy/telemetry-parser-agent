import re
from typing import Any

from parser_agent.limits import input_size_error
from parser_agent.parsing.json_codec import _capture_name
from parser_agent.provenance import relative_span

RFC3164 = re.compile(
    r"^<([0-9]{1,3})>([A-Z][a-z]{2} (?: [1-9]|[0-3][0-9])(?: [0-9]{4})? [0-9]{2}:[0-9]{2}:[0-9]{2}) "
    r"(\S+)(?: ([A-Za-z0-9_./-]+)(?:\[([0-9]+)\])?)?\s*: ?(.*)$",
    re.DOTALL,
)
SD_PARAM_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")


def decode_sd_value(raw: str, start: int, end: int) -> tuple[str, list[dict[str, Any]]]:
    value: list[str] = []
    segments: list[dict[str, Any]] = []
    decoded_index = 0
    run_decoded_start = 0
    run_raw_start = start

    def flush(end_position: int) -> None:
        nonlocal run_decoded_start, run_raw_start
        if decoded_index > run_decoded_start:
            segments.append(
                {
                    "input_start": run_decoded_start,
                    "input_end": decoded_index,
                    "output_start": run_raw_start - start,
                    "output_end": end_position - start,
                }
            )
        run_decoded_start = decoded_index
        run_raw_start = end_position

    escapes = {"]": "]", '"': '"', "\\": "\\"}
    position = start
    while position < end:
        if raw[position] != "\\" or position + 1 >= end:
            value.append(raw[position])
            position += 1
            decoded_index += 1
            continue
        escape_start = position
        escaped = raw[position + 1]
        if escaped not in escapes:
            value.append(raw[position])
            position += 1
            decoded_index += 1
            continue
        flush(escape_start)
        value.append(escapes[escaped])
        position += 2
        decoded_index += 1
        segments.append(
            {
                "input_start": decoded_index - 1,
                "input_end": decoded_index,
                "output_start": escape_start - start,
                "output_end": position - start,
            }
        )
        run_decoded_start = decoded_index
        run_raw_start = position
    flush(end)
    return "".join(value), segments


def priority(value: str) -> int:
    number = int(value)
    if not 0 <= number <= 191:
        raise ValueError("invalid_syslog_priority")
    return number


def parse_rfc3164(raw: str) -> dict[str, Any]:
    match = RFC3164.fullmatch(raw)
    if not match:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": "invalid_rfc3164"}
    try:
        priority(match.group(1))
    except ValueError as error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": str(error)}
    fields = {
        "syslog_priority": match.group(1),
        "event_timestamp": match.group(2),
        "syslog_host": match.group(3),
        "payload": match.group(6),
    }
    spans = [
        relative_span("syslog_priority", raw, 1, 1 + len(match.group(1)), "syslog"),
        relative_span("event_timestamp", raw, *match.span(2), "syslog"),
        relative_span("syslog_host", raw, *match.span(3), "syslog"),
        relative_span("payload", raw, *match.span(6), "syslog"),
    ]
    if match.group(4) is not None:
        fields["syslog_app"] = match.group(4)
        spans.append(relative_span("syslog_app", raw, *match.span(4), "syslog"))
    if match.group(5) is not None:
        fields["syslog_pid"] = match.group(5)
        spans.append(relative_span("syslog_pid", raw, *match.span(5), "syslog"))
    return {"ok": True, "fields": fields, "spans": spans, "residual": "", "error": None}


def token(raw: str, position: int, name: str) -> tuple[str, int, int, int]:
    end = raw.find(" ", position)
    if end < 0:
        raise ValueError(f"missing_rfc5424_{name}")
    if end == position:
        raise ValueError(f"empty_rfc5424_{name}")
    return raw[position:end], position, end, end + 1


def parse_structured_data(raw: str, position: int) -> tuple[dict[str, str], list[dict[str, Any]], int]:
    fields: dict[str, str] = {}
    spans: list[dict[str, Any]] = []
    if raw[position] == "-":
        end = position + 1
        if end < len(raw) and raw[end] == " ":
            end += 1
        return fields, spans, end
    while position < len(raw) and raw[position] == "[":
        position += 1
        id_end = position
        while id_end < len(raw) and raw[id_end] not in {" ", "]"}:
            id_end += 1
        if id_end == position or id_end == len(raw):
            raise ValueError("invalid_syslog_sd_id")
        sd_id = raw[position:id_end]
        position = id_end
        while position < len(raw) and raw[position] == " ":
            position += 1
        while position < len(raw) and raw[position] != "]":
            if raw[position] == "-":
                raise ValueError("unterminated_syslog_sd")
            name_match = SD_PARAM_NAME.match(raw, position)
            if not name_match:
                raise ValueError(f"invalid_syslog_sd_param:{position}")
            name = name_match.group(0)
            position = name_match.end()
            if position >= len(raw) or raw[position] != "=":
                raise ValueError("invalid_syslog_sd_param_equals")
            position += 1
            if position >= len(raw) or raw[position] != '"':
                raise ValueError("invalid_syslog_sd_param_quote")
            value_start = position + 1
            position = value_start
            while position < len(raw):
                if raw[position] == "\\" and position + 1 < len(raw):
                    position += 2
                    continue
                if raw[position] == '"':
                    break
                position += 1
            if position >= len(raw):
                raise ValueError("unterminated_syslog_sd_value")
            value_end = position
            value, segments = decode_sd_value(raw, value_start, value_end)
            field = _capture_name(["sd", sd_id, name])
            spans.append(relative_span(field, raw, value_start, value_end, "syslog", False, segments))
            fields[field] = value
            position += 1
            if position < len(raw) and raw[position] == " ":
                position += 1
        if position >= len(raw) or raw[position] != "]":
            raise ValueError("unterminated_syslog_sd")
        position += 1
        if position < len(raw) and raw[position] == " ":
            position += 1
    return fields, spans, position


def parse_rfc5424(raw: str) -> dict[str, Any]:
    if not raw.startswith("<"):
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": "invalid_rfc5424"}
    pri_end = raw.find(">")
    if pri_end < 0:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": "invalid_rfc5424"}
    try:
        priority(raw[1:pri_end])
        position = pri_end + 1
        if position >= len(raw) or raw[position] != "1" or position + 1 >= len(raw) or raw[position + 1] != " ":
            raise ValueError("unsupported_rfc5424_version")
        version_start = position
        position += 2
        fields = {"syslog_version": "1", "syslog_priority": raw[1:pri_end]}
        spans = [relative_span("syslog_priority", raw, 1, pri_end, "syslog")]
        spans.append(relative_span("syslog_version", raw, version_start, version_start + 1, "syslog"))
        for name in ("event_timestamp", "syslog_host", "syslog_app", "syslog_procid", "syslog_msgid"):
            value, start, end, position = token(raw, position, name)
            fields[name] = value
            spans.append(relative_span(name, raw, start, end, "syslog"))
        sd_fields, sd_spans, position = parse_structured_data(raw, position)
        payload_start = position
        if payload_start < len(raw) and raw[payload_start] == "\ufeff":
            payload_start += 1
        fields.update(sd_fields)
        if payload_start < len(raw):
            fields["payload"] = raw[payload_start:]
            spans.append(relative_span("payload", raw, payload_start, len(raw), "syslog"))
        spans.extend(sd_spans)
        return {"ok": True, "fields": fields, "spans": spans, "residual": "", "error": None}
    except ValueError as error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": str(error)}


def parse_syslog(raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    params = params or {"variant": "auto"}
    if set(params) - {"variant"} or params.get("variant", "auto") not in {"auto", "rfc3164", "rfc5424"}:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_syslog_variant",
        }
    size_error = input_size_error(raw)
    if size_error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": size_error}
    variant = params.get("variant", "auto")
    if variant == "rfc3164":
        return parse_rfc3164(raw)
    if variant == "rfc5424":
        return parse_rfc5424(raw)
    if re.match(r"^<[0-9]{1,3}>[0-9] ", raw):
        return parse_rfc5424(raw)
    return parse_rfc3164(raw)
