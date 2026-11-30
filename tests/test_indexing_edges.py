import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from parser_agent.indexing import SemanticIndex


def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMBED_API_MODEL", "model")
    monkeypatch.setenv("EMBED_API_BASE_URL", "http://unused")
    monkeypatch.setenv("EMBED_API_KEY", "unused")


def unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def index() -> SemanticIndex:
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE parser_families (family_id TEXT, revision INTEGER, "
        "family_description_json TEXT, parser_description_json TEXT)"
    )
    connection.execute(
        "CREATE TABLE grok_patterns (name TEXT, definition TEXT, description TEXT, "
        "positive_examples_json TEXT, negative_examples_json TEXT)"
    )
    return SemanticIndex(connection)


def test_ensure_disabled_deduplicated_and_updated_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    unconfigured(monkeypatch)
    semantic = index()
    assert semantic.ensure("family:one@1", "content") is False
    configured(monkeypatch)
    monkeypatch.setattr(semantic, "_encode", lambda text: [1.0, 0.0])
    assert semantic.ensure("family:one@1", "content") is True
    monkeypatch.setattr(
        semantic,
        "_encode",
        lambda text: (_ for _ in ()).throw(AssertionError("deduplicated content must not be encoded")),
    )
    assert semantic.ensure("family:one@1", "content") is True
    monkeypatch.setattr(semantic, "_encode", lambda text: [0.0, 1.0])
    assert semantic.ensure("family:one@1", "changed") is True
    row = semantic.connection.execute(
        "SELECT content, vector_json FROM semantic_embeddings WHERE entity_id='family:one@1'"
    ).fetchone()
    assert row == ("changed", "[0.0, 1.0]")
    semantic.connection.close()


def test_lexical_and_semantic_family_search_include_and_skip_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    semantic = index()
    semantic.connection.execute("INSERT INTO parser_families VALUES ('match', 1, 'access event', 'grok')")
    semantic.connection.execute("INSERT INTO parser_families VALUES ('skip', 1, 'other event', 'json')")
    unconfigured(monkeypatch)
    result = semantic.search("access")
    assert [candidate.family_id for candidate in result.candidates] == ["match"]
    assert semantic.search("missing").candidates == []
    configured(monkeypatch)
    monkeypatch.setattr(semantic, "_encode", lambda text: [1.0, 0.0])
    semantic.connection.execute(
        "INSERT INTO semantic_embeddings VALUES ('family:match@1', 'model', '', '', ?)",
        (json.dumps([1.0, 0.0]),),
    )
    result = semantic.search("vector")
    assert [(candidate.family_id, candidate.score) for candidate in result.candidates] == [("match", 1.0)]
    semantic.connection.close()


def test_grok_search_semantic_and_lexical_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    semantic = index()
    semantic.connection.execute(
        "INSERT INTO grok_patterns VALUES ('WORD', '%{ATOM}', 'word atom', '[\"event\"]', '[\"123\"]')"
    )
    semantic.connection.execute("INSERT INTO grok_patterns VALUES ('SKIP', 'other', 'other', '[]', '[]')")
    unconfigured(monkeypatch)
    lexical = semantic.search_grok("word")
    assert lexical["model"] is None
    assert lexical["patterns"][0]["dependencies"] == ["ATOM"]
    assert len(lexical["patterns"]) == 1
    configured(monkeypatch)
    monkeypatch.setattr(semantic, "_encode", lambda text: [1.0, 0.0])
    semantic.connection.execute(
        "INSERT INTO semantic_embeddings VALUES ('grok:WORD', 'model', '', '', ?)",
        (json.dumps([1.0, 0.0]),),
    )
    semantic.connection.execute(
        "INSERT INTO semantic_embeddings VALUES ('grok:SKIP', 'model', '', '', ?)",
        (json.dumps([0.0, 1.0]),),
    )
    semantic_result = semantic.search_grok("vector")
    assert semantic_result["model"] == "model"
    assert len(semantic_result["patterns"]) == 2
    semantic.connection.close()


def test_embedding_encoder_normalizes_and_rejects_zero_vector(monkeypatch: pytest.MonkeyPatch) -> None:
    configured(monkeypatch)
    semantic = index()
    response = SimpleNamespace(data=[SimpleNamespace(embedding=[3.0, 4.0])])
    with patch("parser_agent.indexing.OpenAI") as client:
        client.return_value.embeddings.create.return_value = response
        assert semantic._encode("text") == [0.6, 0.8]
    zero = SimpleNamespace(data=[SimpleNamespace(embedding=[0.0, 0.0])])
    with patch("parser_agent.indexing.OpenAI") as client:
        client.return_value.embeddings.create.return_value = zero
        with pytest.raises(ValueError, match="zero_vector"):
            semantic._encode("text")
    semantic.connection.close()


def test_family_search_returns_only_latest_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    semantic = index()
    semantic.connection.execute("INSERT INTO parser_families VALUES ('match', 1, 'access old', 'grok')")
    semantic.connection.execute("INSERT INTO parser_families VALUES ('match', 2, 'access new', 'grok')")
    unconfigured(monkeypatch)
    assert [(item.family_id, item.revision) for item in semantic.search("access").candidates] == [("match", 2)]
    configured(monkeypatch)
    monkeypatch.setattr(semantic, "_encode", lambda text: [1.0, 0.0])
    for revision in (1, 2):
        semantic.connection.execute(
            "INSERT INTO semantic_embeddings VALUES (?, 'model', '', '', ?)",
            (f"family:match@{revision}", json.dumps([1.0, 0.0])),
        )
    assert [(item.family_id, item.revision) for item in semantic.search("vector").candidates] == [("match", 2)]
    semantic.connection.close()
