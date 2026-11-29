import base64
import re
from collections.abc import Callable
from functools import partial
from typing import Any

from parser_agent.limits import input_size_error
from parser_agent.provenance import relative_span

BASE64_STANDARD = re.compile(r"[A-Za-z0-9+/]*={0,2}")
BASE64_URLSAFE = re.compile(r"[A-Za-z0-9_-]*={0,2}")
HEX = frozenset("0123456789abcdefABCDEF")


def codepoint_segments(text: str, group_for_byte: Callable[[int, int], tuple[int, int]]) -> list[dict[str, int]]:
    segments: list[dict[str, int]] = []
    byte_position = 0
    for index, char in enumerate(text):
        byte_end = byte_position + len(char.encode("utf-8"))
        output_start, output_end = group_for_byte(byte_position, byte_end - 1)
        segments.append(
            {
                "input_start": index,
                "input_end": index + 1,
                "output_start": output_start,
                "output_end": output_end,
            }
        )
        byte_position = byte_end
    return segments


def base64_group(byte_start: int, byte_end: int) -> tuple[int, int]:
    start = (byte_start // 3) * 4
    return start, start + 4


def decode_base64(raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    params = params or {"variant": "standard"}
    variant = params.get("variant", "standard")
    if set(params) - {"variant"} or variant not in {"standard", "urlsafe"}:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_base64_variant",
        }
    size_error = input_size_error(raw)
    if size_error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": size_error}
    pattern = BASE64_STANDARD if variant == "standard" else BASE64_URLSAFE
    if not pattern.fullmatch(raw) or len(raw) % 4:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_base64",
        }
    try:
        data = base64.urlsafe_b64decode(raw) if variant == "urlsafe" else base64.b64decode(raw, validate=True)
        text = data.decode("utf-8")
    except (ValueError, UnicodeDecodeError) as error:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": f"invalid_base64:{type(error).__name__}",
        }
    return {
        "ok": True,
        "fields": {"payload": text},
        "spans": [relative_span("payload", raw, 0, len(raw), "base64", False, codepoint_segments(text, base64_group))],
        "residual": "",
        "error": None,
    }


def percent_groups(raw: str, plus_as_space: bool) -> tuple[bytes, list[tuple[int, int]] | None]:
    data = bytearray()
    groups: list[tuple[int, int]] = []
    position = 0
    while position < len(raw):
        char = raw[position]
        if char == "%":
            if position + 2 >= len(raw) or raw[position + 1] not in HEX or raw[position + 2] not in HEX:
                return b"", None
            data.append(int(raw[position + 1 : position + 3], 16))
            groups.append((position, position + 3))
            position += 3
            continue
        if char == "+" and plus_as_space:
            data.append(32)
            encoded_width = 1
        else:
            encoded = char.encode("utf-8")
            data.extend(encoded)
            encoded_width = len(encoded)
        groups.extend([(position, position + 1)] * encoded_width)
        position += 1
    return bytes(data), groups


def decode_percent(raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    params = params or {}
    if set(params) - {"plus_as_space"} or not isinstance(params.get("plus_as_space", False), bool):
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_percent_params",
        }
    size_error = input_size_error(raw)
    if size_error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": size_error}
    plus_as_space = params.get("plus_as_space", False)
    data, groups = percent_groups(raw, plus_as_space)
    if groups is None:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_percent_encoding",
        }
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": f"invalid_utf8:{error}",
        }
    return {
        "ok": True,
        "fields": {"payload": text},
        "spans": [
            relative_span(
                "payload",
                raw,
                0,
                len(raw),
                "percent",
                False,
                codepoint_segments(text, partial(percent_group, groups)),
            )
        ],
        "residual": "",
        "error": None,
    }


def percent_group(groups: list[tuple[int, int]], start: int, end: int) -> tuple[int, int]:
    return groups[start][0], groups[end][1]
