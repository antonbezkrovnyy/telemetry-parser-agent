import json
import re
from typing import Any, TypeAlias

from parser_agent.limits import (
    MAX_CODEC_FIELDS,
    MAX_STRUCTURE_DEPTH,
    input_size_error,
)
from parser_agent.provenance import relative_span

_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_CAPTURE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SIMPLE_ESCAPES = {'"', "\\", "/", "b", "f", "n", "r", "t"}

JsonLeaf: TypeAlias = tuple[list[str], Any, int, int, bool, list[dict[str, Any]]]


class JsonSpanParser:
    def __init__(self, raw: str):
        self.raw = raw
        self.position = 0
        self.leaves: list[JsonLeaf] = []

    def parse(self) -> tuple[Any, list[JsonLeaf]]:
        value = self._value([], 0)
        self._whitespace()
        if self.position != len(self.raw):
            raise ValueError(f"unexpected_trailing_content:{self.position}")
        return value, self.leaves

    def _whitespace(self) -> None:
        while self.position < len(self.raw) and self.raw[self.position] in " \t\r\n":
            self.position += 1

    def _value(self, path: list[str], depth: int) -> Any:
        if depth > MAX_STRUCTURE_DEPTH:
            raise ValueError(f"json_depth_exceeded:max={MAX_STRUCTURE_DEPTH}")
        self._whitespace()
        if self.position >= len(self.raw):
            raise ValueError("unexpected_end_of_json")
        char = self.raw[self.position]
        if char == "{":
            return self._object(path, depth)
        if char == "[":
            return self._array(path, depth)
        if char == '"':
            value, end = self._string(path)
            self.position = end
            return value
        number = _NUMBER.match(self.raw, self.position)
        if number:
            token = number.group(0)
            start = self.position
            self.position = number.end()
            value = json.loads(token)
            self.leaves.append((path, value, start, self.position, True, []))
            return value
        for literal, literal_value in (("true", True), ("false", False), ("null", None)):
            if self.raw.startswith(literal, self.position):
                start = self.position
                self.position += len(literal)
                self.leaves.append((path, literal_value, start, self.position, True, []))
                return literal_value
        raise ValueError(f"unexpected_json_token:{self.position}")

    def _object(self, path: list[str], depth: int) -> dict[str, Any]:
        self.position += 1
        result: dict[str, Any] = {}
        keys: set[str] = set()
        self._whitespace()
        if self.position < len(self.raw) and self.raw[self.position] == "}":
            self.position += 1
            return result
        while True:
            self._whitespace()
            if self.position >= len(self.raw) or self.raw[self.position] != '"':
                raise ValueError(f"expected_json_object_key:{self.position}")
            key_start = self.position
            key, end = self._string(path, record_leaf=False)
            self.position = end
            if key in keys:
                raise ValueError(f"duplicate_json_key:{key_start}")
            keys.add(key)
            self._whitespace()
            if self.position >= len(self.raw) or self.raw[self.position] != ":":
                raise ValueError(f"expected_json_colon:{self.position}")
            self.position += 1
            result[key] = self._value([*path, key], depth + 1)
            self._whitespace()
            if self.position < len(self.raw) and self.raw[self.position] == ",":
                self.position += 1
                continue
            if self.position < len(self.raw) and self.raw[self.position] == "}":
                self.position += 1
                return result
            raise ValueError(f"expected_json_object_end:{self.position}")

    def _array(self, path: list[str], depth: int) -> list[Any]:
        self.position += 1
        result: list[Any] = []
        self._whitespace()
        if self.position < len(self.raw) and self.raw[self.position] == "]":
            self.position += 1
            return result
        while True:
            result.append(self._value([*path, str(len(result))], depth + 1))
            self._whitespace()
            if self.position < len(self.raw) and self.raw[self.position] == ",":
                self.position += 1
                continue
            if self.position < len(self.raw) and self.raw[self.position] == "]":
                self.position += 1
                return result
            raise ValueError(f"expected_json_array_end:{self.position}")

    def _string(self, path: list[str], record_leaf: bool = True) -> tuple[str, int]:
        start = self.position
        content_start = start + 1
        self.position = content_start
        segments: list[dict[str, Any]] = []
        decoded_index = 0
        run_decoded_start = 0
        run_raw_start = 0

        def flush(end: int) -> None:
            nonlocal run_decoded_start, run_raw_start
            if decoded_index > run_decoded_start:
                segments.append(
                    {
                        "input_start": run_decoded_start,
                        "input_end": decoded_index,
                        "output_start": run_raw_start,
                        "output_end": end - content_start,
                    }
                )
            run_decoded_start = decoded_index
            run_raw_start = end - content_start

        while self.position < len(self.raw):
            char = self.raw[self.position]
            if char == '"':
                flush(self.position)
                end = self.position + 1
                token = self.raw[start:end]
                value = json.loads(token)
                if len(value) != decoded_index:
                    raise ValueError("json_string_mapping_mismatch")
                if record_leaf:
                    self.leaves.append((path, value, content_start, self.position, False, segments))
                return value, end
            if char == "\\":
                escape_start = self.position
                if self.position + 1 >= len(self.raw):
                    raise ValueError("unterminated_json_escape")
                escape = self.raw[self.position + 1]
                if escape in _SIMPLE_ESCAPES:
                    flush(escape_start)
                    self.position += 2
                    decoded_index += 1
                    segments.append(
                        {
                            "input_start": decoded_index - 1,
                            "input_end": decoded_index,
                            "output_start": escape_start - content_start,
                            "output_end": self.position - content_start,
                        }
                    )
                    run_decoded_start = decoded_index
                    run_raw_start = self.position - content_start
                    continue
                if escape == "u":
                    if self.position + 6 > len(self.raw):
                        raise ValueError("unterminated_json_unicode_escape")
                    flush(escape_start)
                    code_unit = int(self.raw[self.position + 2 : self.position + 6], 16)
                    width = 6
                    if 0xD800 <= code_unit <= 0xDBFF and self.raw.startswith("\\u", self.position + 6):
                        low = int(self.raw[self.position + 8 : self.position + 12], 16)
                        if 0xDC00 <= low <= 0xDFFF:
                            width = 12
                    self.position += width
                    decoded_index += 1
                    segments.append(
                        {
                            "input_start": decoded_index - 1,
                            "input_end": decoded_index,
                            "output_start": escape_start - content_start,
                            "output_end": self.position - content_start,
                        }
                    )
                    run_decoded_start = decoded_index
                    run_raw_start = self.position - content_start
                    continue
                raise ValueError(f"invalid_json_escape:{self.position}")
            self.position += 1
            decoded_index += 1
        raise ValueError("unterminated_json_string")


def _capture_name(path: list[str]) -> str:
    name = "_".join(path) if path else "value"
    name = re.sub(r"[^A-Za-z0-9_]", "_", name).strip("_")
    if not name or name[0].isdigit():
        name = f"_{name}"
    return name


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def parse_json(raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    params = params or {}
    if set(params) - {"fields"}:
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": f"unsupported_params:{sorted(set(params) - {'fields'})}",
        }
    size_error = input_size_error(raw)
    if size_error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": size_error}
    try:
        _value, leaves = JsonSpanParser(raw).parse()
        if not leaves:
            raise ValueError("json_contains_no_scalar_fields")
        selected = params.get("fields")
        if selected is not None and (
            not isinstance(selected, dict)
            or any(
                not isinstance(path, str) or not isinstance(name, str) or not _CAPTURE_NAME.fullmatch(name)
                for path, name in selected.items()
            )
        ):
            raise ValueError("invalid_json_fields_mapping")
        if selected is None:
            selected = {".".join(path): _capture_name(path) for path, *_ in leaves}
        if len(selected) > MAX_CODEC_FIELDS:
            raise ValueError(f"too_many_json_fields:count={len(selected)}:max={MAX_CODEC_FIELDS}")
        by_path = {".".join(path): leaf for leaf in leaves for path in [leaf[0]]}
        fields: dict[str, str] = {}
        spans: list[dict[str, Any]] = []
        for path, name in selected.items():
            if path not in by_path:
                if any(candidate == path or candidate.startswith(f"{path}.") for candidate in by_path):
                    raise ValueError(f"non_scalar_json_field:{path}")
                raise ValueError(f"missing_json_field:{path}")
            if name in fields:
                raise ValueError(f"json_field_collision:{name}")
            _leaf_path, leaf_value, start, end, verbatim, segments = by_path[path]
            fields[name] = _text(leaf_value)
            spans.append(relative_span(name, raw, start, end, "json", verbatim, segments))
        return {"ok": True, "fields": fields, "spans": spans, "residual": "", "error": None}
    except (ValueError, json.JSONDecodeError, RecursionError) as error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": f"invalid_json:{error}"}
