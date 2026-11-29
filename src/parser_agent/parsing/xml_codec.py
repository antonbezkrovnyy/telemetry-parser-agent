import re
from typing import Any, NoReturn, TypeAlias
from xml.parsers import expat

from parser_agent.limits import MAX_CODEC_FIELDS, MAX_STRUCTURE_DEPTH, input_size_error
from parser_agent.parsing.json_codec import _capture_name
from parser_agent.provenance import relative_span

_NAME = re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*")
_CAPTURE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
XmlLeaf: TypeAlias = tuple[str, str, int, int, bool, list[dict[str, Any]]]

_ENTITIES = {
    "lt": "<",
    "gt": ">",
    "amp": "&",
    "apos": "'",
    "quot": '"',
}


def local_name(name: str) -> str:
    return name.rsplit(":", 1)[-1]


def decode_xml_text(raw: str, start: int, end: int) -> tuple[str, list[dict[str, Any]]]:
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

    position = start
    while position < end:
        if raw.startswith("<![CDATA[", position):
            flush(position)
            content_start = position + 9
            content_end = raw.find("]]>", content_start, end)
            if content_end < 0:
                raise ValueError("unterminated_xml_cdata")
            content = raw[content_start:content_end]
            value.append(content)
            decoded_index += len(content)
            segments.append(
                {
                    "input_start": decoded_index - len(content),
                    "input_end": decoded_index,
                    "output_start": content_start - start,
                    "output_end": content_end - start,
                }
            )
            position = content_end + 3
            run_decoded_start = decoded_index
            run_raw_start = position
            continue
        if raw.startswith("<!--", position):
            flush(position)
            comment_end = raw.find("-->", position + 4, end)
            if comment_end < 0:
                raise ValueError("unterminated_xml_comment")
            position = comment_end + 3
            run_decoded_start = decoded_index
            run_raw_start = position
            continue
        if raw.startswith("<?", position):
            flush(position)
            instruction_end = raw.find("?>", position + 2, end)
            if instruction_end < 0:
                raise ValueError("unterminated_xml_processing_instruction")
            position = instruction_end + 2
            run_decoded_start = decoded_index
            run_raw_start = position
            continue
        if raw[position] != "&":
            value.append(raw[position])
            position += 1
            decoded_index += 1
            continue
        entity_end = raw.find(";", position + 1, end)
        if entity_end < 0:
            raise ValueError("unterminated_xml_entity")
        entity_start = position
        flush(entity_start)
        entity = raw[position + 1 : entity_end]
        if entity.startswith("#x"):
            decoded = chr(int(entity[2:], 16))
        elif entity.startswith("#"):
            decoded = chr(int(entity[1:], 10))
        elif entity in _ENTITIES:
            decoded = _ENTITIES[entity]
        else:
            raise ValueError(f"unknown_xml_entity:{entity}")
        position = entity_end + 1
        value.append(decoded)
        decoded_index += 1
        segments.append(
            {
                "input_start": decoded_index - 1,
                "input_end": decoded_index,
                "output_start": entity_start - start,
                "output_end": position - start,
            }
        )
        run_decoded_start = decoded_index
        run_raw_start = position
    flush(end)
    return "".join(value), segments


class XmlSpanParser:
    def __init__(self, raw: str):
        self.raw = raw
        self.leaves: list[XmlLeaf] = []
        self.stack: list[dict[str, Any]] = []
        self.counters: list[dict[str, int]] = []
        self.parser = expat.ParserCreate()
        self.parser.StartElementHandler = self._start_element
        self.parser.EndElementHandler = self._end_element
        self.parser.StartDoctypeDeclHandler = self._doctype
        self.parser.ExternalEntityRefHandler = lambda *args: 0

    def parse(self) -> list[XmlLeaf]:
        self.parser.Parse(self.raw, True)
        return self.leaves

    def _char_index(self, byte_index: int) -> int:
        return len(self.raw.encode("utf-8")[:byte_index].decode("utf-8"))

    def _doctype(self, *args: Any) -> NoReturn:
        raise ValueError("xml_doctype_forbidden")

    def _tag_end(self, start: int) -> int:
        quote = None
        position = start
        while position < len(self.raw):
            char = self.raw[position]
            if quote:
                if char == quote:
                    quote = None
            elif char in {'"', "'"}:
                quote = char
            elif char == ">":
                return position + 1
            position += 1
        raise ValueError("unterminated_xml_start_tag")

    def _path(self, tag: str) -> str:
        if not self.stack:
            return local_name(tag)
        parent = self.stack[-1]["path"]
        counters = self.counters[-1]
        index = counters.get(tag, 0)
        counters[tag] = index + 1
        return f"{parent}.{local_name(tag)}[{index}]"

    def _attributes(self, tag_start: int, name_end: int, tag_end: int, path: str) -> None:
        position = name_end
        seen: set[str] = set()
        while position < tag_end:
            while position < tag_end and self.raw[position].isspace():
                position += 1
            if position >= tag_end or self.raw[position] in "/>":
                break
            match = _NAME.match(self.raw, position)
            if not match:
                raise ValueError(f"invalid_xml_attribute:{position}")
            name = match.group(0)
            if name in seen:
                raise ValueError(f"duplicate_xml_attribute:{name}")
            seen.add(name)
            position = match.end()
            while position < tag_end and self.raw[position].isspace():
                position += 1
            if position >= tag_end or self.raw[position] != "=":
                raise ValueError(f"expected_xml_attribute_equals:{position}")
            position += 1
            while position < tag_end and self.raw[position].isspace():
                position += 1
            if position >= tag_end or self.raw[position] not in {'"', "'"}:
                raise ValueError(f"expected_xml_attribute_quote:{position}")
            quote = self.raw[position]
            value_start = position + 1
            value_end = self.raw.find(quote, value_start, tag_end)
            if value_end < 0:
                raise ValueError("unterminated_xml_attribute")
            value, segments = decode_xml_text(self.raw, value_start, value_end)
            self.leaves.append(
                (
                    f"{path}.@{local_name(name)}",
                    value,
                    value_start,
                    value_end,
                    False,
                    segments,
                )
            )
            position = value_end + 1

    def _start_element(self, name: str, attrs: dict[str, str]) -> None:
        if len(self.stack) >= MAX_STRUCTURE_DEPTH:
            raise ValueError(f"xml_depth_exceeded:max={MAX_STRUCTURE_DEPTH}")
        tag_start = self._char_index(self.parser.CurrentByteIndex)
        name_match = _NAME.match(self.raw, tag_start + 1)
        if not name_match:
            raise ValueError(f"invalid_xml_tag:{tag_start}")
        tag_end = self._tag_end(name_match.end())
        path = self._path(name)
        self._attributes(tag_start, name_match.end(), tag_end, path)
        if self.stack:
            self.stack[-1]["has_children"] = True
        self.stack.append(
            {
                "path": path,
                "content_start": tag_end,
                "has_children": False,
                "self_closing": self.raw[tag_end - 2 : tag_end] == "/>",
            }
        )
        self.counters.append({})

    def _end_element(self, name: str) -> None:
        element = self.stack.pop()
        self.counters.pop()
        if element["has_children"]:
            return
        if element["self_closing"]:
            start = end = element["content_start"]
            value = ""
            segments: list[dict[str, Any]] = []
        else:
            start = element["content_start"]
            end = self._char_index(self.parser.CurrentByteIndex)
            value, segments = decode_xml_text(self.raw, start, end)
        self.leaves.append((element["path"], value, start, end, not segments, segments))


def parse_xml(raw: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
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
        leaves = XmlSpanParser(raw).parse()
        selected = params.get("fields")
        if selected is not None and (
            not isinstance(selected, dict)
            or any(
                not isinstance(path, str) or not isinstance(name, str) or not _CAPTURE_NAME.fullmatch(name)
                for path, name in selected.items()
            )
        ):
            raise ValueError("invalid_xml_fields_mapping")
        if selected is None:
            selected = {path: _capture_name(path.split(".")) for path, *_ in leaves}
        if len(selected) > MAX_CODEC_FIELDS:
            raise ValueError(f"too_many_xml_fields:count={len(selected)}:max={MAX_CODEC_FIELDS}")
        by_path = {leaf[0]: leaf for leaf in leaves}
        fields: dict[str, str] = {}
        spans: list[dict[str, Any]] = []
        for path, name in selected.items():
            if path not in by_path:
                raise ValueError(f"missing_xml_field:{path}")
            if name in fields:
                raise ValueError(f"xml_field_collision:{name}")
            _, value, start, end, verbatim, segments = by_path[path]
            fields[name] = value
            spans.append(relative_span(name, raw, start, end, "xml", verbatim, segments))
        return {"ok": True, "fields": fields, "spans": spans, "residual": "", "error": None}
    except (ValueError, expat.ExpatError) as error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": f"invalid_xml:{error}"}
