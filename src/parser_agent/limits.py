MAX_RAW_BYTES = 1_000_000
MAX_PIPELINE_STAGES = 8
MAX_STRUCTURE_DEPTH = 16
MAX_CODEC_FIELDS = 1024


def input_size_error(raw: str) -> str | None:
    size = len(raw.encode("utf-8"))
    if size > MAX_RAW_BYTES:
        return f"input_too_large:bytes={size}:max={MAX_RAW_BYTES}"
    return None


def stage_count_error(count: int) -> str | None:
    if count > MAX_PIPELINE_STAGES:
        return f"too_many_stages:count={count}:max={MAX_PIPELINE_STAGES}"
    return None
