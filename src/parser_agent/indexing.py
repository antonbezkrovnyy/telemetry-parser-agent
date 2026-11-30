import hashlib
import json
import math
import os
import re
import sqlite3
from typing import Any

from openai import OpenAI

from parser_agent.contracts import CandidateReference, CandidateSet


class SemanticIndex:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS semantic_embeddings (
                entity_id TEXT PRIMARY KEY,
                model_name TEXT NOT NULL,
                content TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                vector_json TEXT NOT NULL
            )
        """)

    @property
    def configured(self) -> bool:
        return bool(os.getenv("EMBED_API_MODEL") and os.getenv("EMBED_API_BASE_URL") and os.getenv("EMBED_API_KEY"))

    def ensure(self, entity_id: str, content: str) -> bool:
        if not self.configured:
            return False
        model = os.environ["EMBED_API_MODEL"]
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        existing = self.connection.execute(
            "SELECT content_hash FROM semantic_embeddings WHERE entity_id=? AND model_name=?",
            (entity_id, model),
        ).fetchone()
        if existing and existing[0] == content_hash:
            return True
        vector = self._encode(content)
        self.connection.execute(
            "INSERT INTO semantic_embeddings(entity_id, model_name, content, content_hash, vector_json) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(entity_id) DO UPDATE SET model_name=excluded.model_name, "
            "content=excluded.content, content_hash=excluded.content_hash, vector_json=excluded.vector_json",
            (entity_id, model, content, content_hash, json.dumps(vector)),
        )
        return True

    def search(self, query: str, entity_type: str = "family") -> CandidateSet:
        rows = self.connection.execute(
            "SELECT family_id, revision, family_description_json, parser_description_json "
            "FROM parser_families AS current WHERE revision = ("
            "SELECT MAX(revision) FROM parser_families WHERE family_id = current.family_id"
            ") ORDER BY revision DESC"
        ).fetchall()
        if not self.configured:
            terms = self._terms(query)
            candidates = []
            for family_id, revision, family_description, parser_description in rows:
                text = f"{family_id} {family_description} {parser_description}".casefold()
                score = self._lexical_score(terms, text)
                if score > 0:
                    candidates.append(
                        CandidateReference(
                            family_id=family_id,
                            revision=revision,
                            score=float(score),
                        )
                    )
            return self._sorted_candidates(query, candidates)
        query_vector = self._encode(query)
        results = []
        for family_id, revision, _, _ in rows:
            entity_id = f"{entity_type}:{family_id}@{revision}"
            row = self.connection.execute(
                "SELECT vector_json FROM semantic_embeddings WHERE entity_id=? AND model_name=?",
                (entity_id, os.environ["EMBED_API_MODEL"]),
            ).fetchone()
            if not row:
                continue
            score = self._dot(query_vector, json.loads(row[0]))
            results.append(CandidateReference(family_id=family_id, revision=revision, score=score))
        return self._sorted_candidates(query, results)

    def search_grok(self, query: str) -> dict[str, Any]:
        rows = self.connection.execute(
            "SELECT name, definition, description, positive_examples_json, negative_examples_json FROM grok_patterns"
        ).fetchall()
        if self.configured:
            query_vector = self._encode(query)
            patterns = []
            for name, definition, description, positive, negative in rows:
                content = self.grok_text(name, definition, description)
                self.ensure(f"grok:{name}", content)
                row = self.connection.execute(
                    "SELECT vector_json FROM semantic_embeddings WHERE entity_id=? AND model_name=?",
                    (f"grok:{name}", os.environ["EMBED_API_MODEL"]),
                ).fetchone()
                score = self._dot(query_vector, json.loads(row[0]))
                patterns.append(self._grok_result(name, definition, description, positive, negative, score))
        else:
            terms = self._terms(query)
            patterns = []
            for name, definition, description, positive, negative in rows:
                score = self._lexical_score(
                    terms,
                    f"{name} {definition} {description}".casefold(),
                )
                if score > 0:
                    patterns.append(self._grok_result(name, definition, description, positive, negative, score))
        patterns.sort(key=lambda item: item["score"], reverse=True)
        return {
            "ok": True,
            "model": os.getenv("EMBED_API_MODEL") if self.configured else None,
            "patterns": patterns,
        }

    @staticmethod
    def grok_text(name: str, definition: str, description: str) -> str:
        return f"Grok pattern: {name}\nDefinition: {definition}\nDescription: {description}"

    @staticmethod
    def _grok_result(
        name: str,
        definition: str,
        description: str,
        positive: str,
        negative: str,
        score: float,
    ) -> dict[str, Any]:
        return {
            "name": name,
            "definition": definition,
            "description": description,
            "positive_examples": json.loads(positive),
            "negative_examples": json.loads(negative),
            "dependencies": sorted(
                {
                    match
                    for match in re.findall(
                        r"%\{([A-Za-z0-9_]+)(?::[A-Za-z_][A-Za-z0-9_]*)?\}",
                        definition,
                    )
                }
            ),
            "score": score,
        }

    @staticmethod
    def _terms(query: str) -> set[str]:
        return {term.casefold() for term in query.split() if term.strip()}

    @staticmethod
    def _lexical_score(terms: set[str], text: str) -> float:
        return sum(term in text for term in terms) / max(1, len(terms))

    @staticmethod
    def _dot(left: list[float], right: list[float]) -> float:
        if len(left) != len(right):
            raise ValueError("embedding_dimension_mismatch")
        return sum(left_value * right_value for left_value, right_value in zip(left, right, strict=True))

    @staticmethod
    def _sorted_candidates(query: str, candidates: list[CandidateReference]) -> CandidateSet:
        candidates.sort(key=lambda item: item.score or 0, reverse=True)
        return CandidateSet(query=query, candidates=candidates)

    def _encode(self, text: str) -> list[float]:
        client = OpenAI(
            base_url=os.environ["EMBED_API_BASE_URL"],
            api_key=os.environ["EMBED_API_KEY"],
            timeout=120.0,
            max_retries=2,
        )
        response = client.embeddings.create(model=os.environ["EMBED_API_MODEL"], input=text)
        vector = list(response.data[0].embedding)
        norm = math.sqrt(sum(value * value for value in vector))
        if not norm:
            raise ValueError("embedding_provider_returned_zero_vector")
        return [value / norm for value in vector]
