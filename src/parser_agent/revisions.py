import hashlib
import json
from typing import Any


REVISION_CONTENT_KEYS = (
    "parser",
    "specification",
    "record_schema",
    "family_description",
    "parser_description",
)


def canonical_revision_id(content: dict[str, Any]) -> str:
    identity = {key: content[key] for key in REVISION_CONTENT_KEYS}
    canonical = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
