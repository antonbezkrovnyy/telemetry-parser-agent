import json

from parser_agent.parsing.json_codec import parse_json
from parser_agent.provenance import absolute_spans


CEE_PREFIX = "@cee:"
CEE_FLAT_KEYS = {
    "pri", "id", "appname", "pid", "host", "time", "action", "domain", "object", "status",
}


def parse_cee(raw: str, params: dict | None = None) -> dict:
    prefix_length = len(CEE_PREFIX) if raw.startswith(CEE_PREFIX) else 0
    payload = raw[prefix_length:]
    result = parse_json(payload, params)
    if not result["ok"]:
        return result
    try:
        document = json.loads(payload)
    except json.JSONDecodeError as error:
        return {"ok": False, "fields": {}, "spans": [], "residual": raw, "error": str(error)}
    if not isinstance(document, dict):
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "invalid_cee_event_root: expected object",
        }
    if "Event" in document:
        if not isinstance(document["Event"], dict):
            return {
                "ok": False,
                "fields": {},
                "spans": [],
                "residual": raw,
                "error": "invalid_cee_event: expected object",
            }
    elif not CEE_FLAT_KEYS.intersection(document):
        return {
            "ok": False,
            "fields": {},
            "spans": [],
            "residual": raw,
            "error": "missing_cee_event_identity",
        }
    return {
        **result,
        "spans": absolute_spans(result["spans"], "cee", prefix_length, prefix_length),
    }
