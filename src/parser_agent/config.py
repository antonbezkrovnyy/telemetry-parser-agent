from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    temporal_address: str
    temporal_namespace: str
    task_queue: str
    database: Path
    model_name: str
    model_base_url: str
    model_api_key: str | None
    model_timeout_seconds: float
    activity_timeout_seconds: float
    max_stage_attempts: int
    phoenix_enabled: bool = False
    phoenix_project: str = "parser-agent"
    phoenix_collector_endpoint: str = "http://127.0.0.1:6006"
    phoenix_api_key: str | None = None


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        temporal_address=os.getenv("TEMPORAL_ADDRESS", "127.0.0.1:7233"),
        temporal_namespace=os.getenv("TEMPORAL_NAMESPACE", "default"),
        task_queue=os.getenv("PARSER_AGENT_TASK_QUEUE", "parser-agent"),
        database=Path(os.getenv("PARSER_AGENT_DB", "parser_agent.db")),
        model_name=os.getenv("PARSER_AI_MODEL", "gpt-jet"),
        model_base_url=os.getenv("PARSER_AI_BASE_URL", "https://api.neuraldeep.ru/v1"),
        model_api_key=os.getenv("PARSER_AI_API_KEY"),
        model_timeout_seconds=float(os.getenv("PARSER_AI_TIMEOUT_SECONDS", "120")),
        activity_timeout_seconds=float(os.getenv("PARSER_AGENT_ACTIVITY_TIMEOUT_SECONDS", "180")),
        max_stage_attempts=int(os.getenv("PARSER_AGENT_MAX_STAGE_ATTEMPTS", "3")),
        phoenix_enabled=os.getenv("PHOENIX_ENABLED", "false").strip().casefold() in {
            "1", "true", "yes", "on"
        },
        phoenix_project=os.getenv("PHOENIX_PROJECT", "parser-agent"),
        phoenix_collector_endpoint=os.getenv(
            "PHOENIX_COLLECTOR_ENDPOINT", "http://127.0.0.1:6006"
        ),
        phoenix_api_key=os.getenv("PHOENIX_API_KEY"),
    )
