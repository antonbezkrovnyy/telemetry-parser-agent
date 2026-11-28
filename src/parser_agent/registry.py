import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
from typing import Any

from parser_agent.contracts import CandidateSet, GrokPattern, RevisionPlan, StoredRevision
from parser_agent.indexing import SemanticIndex


SCHEMA = """
CREATE TABLE IF NOT EXISTS grok_patterns (
    name TEXT PRIMARY KEY,
    definition TEXT NOT NULL,
    description TEXT NOT NULL,
    positive_examples_json TEXT NOT NULL,
    negative_examples_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS parser_families (
    family_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    parser_json TEXT NOT NULL,
    specification_json TEXT NOT NULL,
    record_schema_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    family_description_json TEXT NOT NULL,
    parser_description_json TEXT NOT NULL,
    verification_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (family_id, revision)
);
CREATE TABLE IF NOT EXISTS parser_evidence (
    family_id TEXT NOT NULL,
    parser_revision INTEGER NOT NULL,
    raw_hash TEXT NOT NULL,
    raw TEXT NOT NULL,
    research_id INTEGER,
    coverage_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (family_id, parser_revision, raw_hash)
);
CREATE TABLE IF NOT EXISTS research_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT UNIQUE,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT UNIQUE,
    stage TEXT NOT NULL,
    category TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class Registry:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.lock = RLock()
        self.connection.executescript(SCHEMA)
        self.connection.commit()
        self.index = SemanticIndex(self.connection)

    def close(self) -> None:
        with self.lock:
            self.connection.close()

    def search(self, query: str) -> CandidateSet:
        with self.lock:
            return self.index.search(query, "family")

    def search_parsers(self, query: str) -> CandidateSet:
        with self.lock:
            return self.index.search(query, "parser")

    def search_grok(self, query: str, semantic: bool = False) -> dict:
        with self.lock:
            if semantic:
                result = self.index.search_grok(query)
                self.connection.commit()
                return result
            like = f"%{query}%"
            rows = self.connection.execute(
                "SELECT name, definition, description, positive_examples_json, negative_examples_json "
                "FROM grok_patterns WHERE name LIKE ? OR definition LIKE ? OR description LIKE ? "
                "LIMIT 20",
                (like, like, like),
            ).fetchall()
            return {"ok": True, "patterns": [self._grok_record(row) for row in rows]}

    def save_grok(self, pattern: GrokPattern) -> dict:
        with self.lock:
            payload = (
                pattern.definition,
                pattern.description,
                json.dumps(pattern.positive_examples, ensure_ascii=False),
                json.dumps(pattern.negative_examples, ensure_ascii=False),
            )
            existing = self.connection.execute(
                "SELECT definition, description, positive_examples_json, negative_examples_json "
                "FROM grok_patterns WHERE name=?",
                (pattern.name,),
            ).fetchone()
            if existing and existing != payload:
                return {
                    "ok": False,
                    "error": "pattern_exists_with_different_definition",
                    "message": "Use the existing complete definition or choose a new pattern name",
                    "name": pattern.name,
                }
            status = "unchanged" if existing else "saved"
            if not existing:
                self.connection.execute(
                    "INSERT INTO grok_patterns(name, definition, description, "
                    "positive_examples_json, negative_examples_json) VALUES (?, ?, ?, ?, ?)",
                    (pattern.name, *payload),
                )
                self.connection.commit()
            indexed = self.index.ensure(
                f"grok:{pattern.name}",
                self.index.grok_text(pattern.name, pattern.definition, pattern.description),
            )
            self.connection.commit()
            return {
                "ok": True,
                "name": pattern.name,
                "status": status,
                "indexed": indexed,
            }

    def get_grok(self, name: str) -> dict:
        with self.lock:
            row = self.connection.execute(
                "SELECT name, definition, description, positive_examples_json, negative_examples_json "
                "FROM grok_patterns WHERE name=?",
                (name,),
            ).fetchone()
            if not row:
                return {"ok": False, "error": "not_found", "name": name}
            return {"ok": True, "pattern": self._grok_record(row)}

    def latest(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.connection.execute("""
                SELECT family_id, revision, parser_json, specification_json, record_schema_json,
                       evidence_json, family_description_json, parser_description_json, verification_json
                FROM parser_families AS current
                WHERE revision = (
                    SELECT MAX(revision) FROM parser_families
                    WHERE family_id = current.family_id
                ) ORDER BY family_id
            """).fetchall()
            return [self._record(row) for row in rows]

    def get(self, family_id: str, revision: int | None = None) -> dict[str, Any] | None:
        with self.lock:
            if revision is None:
                row = self.connection.execute(
                    "SELECT family_id, revision, parser_json, specification_json, record_schema_json, "
                    "evidence_json, family_description_json, parser_description_json, verification_json "
                    "FROM parser_families WHERE family_id=? ORDER BY revision DESC LIMIT 1",
                    (family_id,),
                ).fetchone()
            else:
                row = self.connection.execute(
                    "SELECT family_id, revision, parser_json, specification_json, record_schema_json, "
                    "evidence_json, family_description_json, parser_description_json, verification_json "
                    "FROM parser_families WHERE family_id=? AND revision=?",
                    (family_id, revision),
                ).fetchone()
            return self._record(row) if row else None

    def save_revision(self, plan: RevisionPlan) -> StoredRevision:
        content = self._plan_content(plan)
        serialized = tuple(json.dumps(value, ensure_ascii=False) for value in content.values())
        with self.lock:
            existing = self.connection.execute(
                "SELECT parser_json, specification_json, record_schema_json, evidence_json, "
                "family_description_json, parser_description_json, verification_json FROM parser_families "
                "WHERE family_id=? AND revision=?",
                (plan.family_id, plan.revision),
            ).fetchone()
            if existing is not None and existing != serialized:
                raise ValueError("revision_exists_with_different_content")
            status = "unchanged" if existing else "saved"
            if not existing:
                self.connection.execute(
                    "INSERT INTO parser_families(family_id, revision, parser_json, specification_json, "
                    "record_schema_json, evidence_json, family_description_json, parser_description_json, "
                    "verification_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (plan.family_id, plan.revision, *serialized),
                )
                self.connection.commit()
            for pattern in plan.parser.patterns:
                existing_pattern = self.get_grok(pattern.name)
                if existing_pattern["ok"]:
                    if existing_pattern["pattern"]["definition"] != pattern.definition:
                        raise ValueError(f"grok_registry_conflict:{pattern.name}")
                    continue
                saved = self.save_grok(pattern)
                if not saved["ok"]:
                    raise ValueError(f"grok_registry_conflict:{pattern.name}")
            family_indexed = self.index.ensure(
                f"family:{plan.family_id}@{plan.revision}",
                self._index_text(plan),
            )
            parser_indexed = self.index.ensure(
                f"parser:{plan.family_id}@{plan.revision}",
                self._parser_index_text(plan),
            )
            self.connection.commit()
        return StoredRevision(
            family_id=plan.family_id,
            revision=plan.revision,
            status=status,
            content=content,
            indexed=family_indexed and parser_indexed,
        )

    def record_evidence(
        self,
        family_id: str,
        revision: int,
        raw: str,
        research_id: int,
        coverage: dict[str, Any],
    ) -> str:
        raw_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        with self.lock:
            self.connection.execute(
                "INSERT INTO parser_evidence(family_id, parser_revision, raw_hash, raw, research_id, coverage_json) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(family_id, parser_revision, raw_hash) DO NOTHING",
                (family_id, revision, raw_hash, raw, research_id, json.dumps(coverage, ensure_ascii=False)),
            )
            self.connection.commit()
        return raw_hash

    def evidence_for(self, family_id: str, revision: int) -> list[str]:
        with self.lock:
            record = self.get(family_id, revision)
            if record is None:
                return []
            rows = self.connection.execute(
                "SELECT raw FROM parser_evidence WHERE family_id=? AND parser_revision=? "
                "ORDER BY created_at, raw_hash",
                (family_id, revision),
            ).fetchall()
            return list(dict.fromkeys([*record["evidence"], *(row[0] for row in rows)]))

    def save_research(self, response: dict[str, Any], operation_id: str | None = None) -> int:
        payload = json.dumps(response, ensure_ascii=False)
        with self.lock:
            if operation_id is not None:
                existing = self.connection.execute(
                    "SELECT id, response_json FROM research_results WHERE operation_id=?",
                    (operation_id,),
                ).fetchone()
                if existing:
                    if existing[1] != payload:
                        raise ValueError("research_operation_exists_with_different_content")
                    return int(existing[0])
            cursor = self.connection.execute(
                "INSERT INTO research_results(operation_id, response_json) VALUES (?, ?)",
                (operation_id, payload),
            )
            self.connection.commit()
            return int(cursor.lastrowid)

    def report_feedback(
        self,
        stage: str,
        category: str,
        summary: str,
        evidence: list[str],
        operation_id: str | None = None,
    ) -> int:
        payload = json.dumps(evidence, ensure_ascii=False)
        with self.lock:
            if operation_id is not None:
                existing = self.connection.execute(
                    "SELECT id FROM feedback WHERE operation_id=?",
                    (operation_id,),
                ).fetchone()
                if existing:
                    return int(existing[0])
            cursor = self.connection.execute(
                "INSERT INTO feedback(operation_id, stage, category, summary, evidence_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (operation_id, stage, category, summary, payload),
            )
            self.connection.commit()
            return int(cursor.lastrowid)

    def list_feedback(self, status: str | None = "open", limit: int = 50) -> dict:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.lock:
            if status is None:
                rows = self.connection.execute(
                    "SELECT id, stage, category, summary, evidence_json, status, created_at "
                    "FROM feedback ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = self.connection.execute(
                    "SELECT id, stage, category, summary, evidence_json, status, created_at "
                    "FROM feedback WHERE status=? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            return {"ok": True, "feedback": [self._feedback_record(row) for row in rows]}

    def get_feedback(self, feedback_id: int) -> dict:
        with self.lock:
            row = self.connection.execute(
                "SELECT id, stage, category, summary, evidence_json, status, created_at "
                "FROM feedback WHERE id=?",
                (feedback_id,),
            ).fetchone()
            if not row:
                return {"ok": False, "error": "not_found", "id": feedback_id}
            return {"ok": True, "feedback": self._feedback_record(row)}

    def _grok_record(self, row) -> dict[str, Any]:
        name, definition, description, positive, negative = row
        return {
            "name": name,
            "definition": definition,
            "description": description,
            "positive_examples": json.loads(positive),
            "negative_examples": json.loads(negative),
            "dependencies": sorted({
                match[0] for match in re.findall(
                    r"%\{([A-Za-z0-9_]+)(?::[A-Za-z_][A-Za-z0-9_]*)?\}",
                    definition,
                )
            }),
        }

    def _feedback_record(self, row) -> dict[str, Any]:
        return {
            "id": row[0],
            "stage": row[1],
            "category": row[2],
            "summary": row[3],
            "evidence": json.loads(row[4]),
            "status": row[5],
            "created_at": row[6],
        }

    def _record(self, row) -> dict[str, Any]:
        keys = (
            "family_id", "revision", "parser", "specification", "record_schema", "evidence",
            "family_description", "parser_description", "verification",
        )
        values = list(row)
        for index in range(2, 9):
            values[index] = json.loads(values[index])
        return dict(zip(keys, values, strict=True))

    def _plan_content(self, plan: RevisionPlan) -> dict[str, Any]:
        return {
            "parser": plan.parser.model_dump(mode="json"),
            "specification": plan.specification.model_dump(mode="json"),
            "record_schema": [field.model_dump(mode="json") for field in plan.record_schema],
            "evidence": plan.evidence,
            "family_description": plan.family_description.model_dump(mode="json"),
            "parser_description": plan.parser_description.model_dump(mode="json"),
            "verification": plan.verification.model_dump(mode="json"),
        }

    def _index_text(self, plan: RevisionPlan) -> str:
        return "\n".join([
            plan.family_id,
            plan.specification.model_dump_json(),
            plan.family_description.model_dump_json(),
        ])

    def _parser_index_text(self, plan: RevisionPlan) -> str:
        return "\n".join([
            plan.family_id,
            plan.parser_description.model_dump_json(),
            plan.parser.model_dump_json(),
        ])
