# 4a. ReAct baseline research — `research.run`

Код: `src/parser_agent/activities/research.py`.

## Назначение

Восстанавливает автономное исследование неоднозначных строк: модель может загрузить и исполнить существующие ревизии, выбрать baseline и построить новый parser вместо детерминированной эвристики. Решение модели является гипотезой: сохранение возможно только после независимых verification/review/classify/registry.save.

Вызывается только когда `decision.run` вернул `kind=research`. Для ясного reuse, required-contract variant и одиночной ветки без uncertainties этап не нужен.

## Вход и выход

```python
ResearchActivity(model, registry).run(
    observation: RawObservation,
    interpretation: InitialInterpretation,
    evidence: list[CandidateEvidence],
) -> ResearchProposal
```

Human input — последовательность JSON observation, interpretation и компактных CandidateEvidence. В них сохраняются candidate/matched, ok/captures/residual/error/failed_layer, coverage, record и validation_issues. Дублирующие RAW trace/spans и объединённый issues не передаются; независимая provenance проверка выполняется позже в verification.

Actionable output:

```json
{
  "decision": {
    "kind": "new_variant",
    "family_id": "existing-family",
    "revision": 1,
    "baseline": {"family_id": "existing-family", "revision": 1},
    "reason": "Observed grammar evidence"
  },
  "specification": {"...": "SemanticSpecification"},
  "candidate": {"...": "ParserCandidate"}
}
```

Допустимы `extend_layer`, `new_variant`, `new_family`. При недостатке доказательств возвращается только `decision.kind=unknown` без specification/candidate. `reuse` и повторный `research` запрещены контрактом.

## Промпт

```text
Resolve ambiguous existing candidates and construct a parser as a tool-using ReAct agent. Return a complete ResearchProposal or unknown when evidence is insufficient. Do not save Families or Grok definitions. Use only the supplied CandidateEvidence as the candidate set; do not enumerate the whole registry. Use exact get_parser_baseline/get_parser_research reads for those references. Semantic scores only rank candidates; inspect and execute every plausible baseline unchanged before choosing it. Select a baseline from actual grammar and observed evidence, never from score or static identifier similarity alone. Use extend_layer for a minimal layer change, new_variant for the same event class with a different grammar, and new_family only for a genuinely new event class. Cover every observed required_output and optional_output with exact schema names and values. The first candidate observation must contain observation.raw verbatim; never invent observations. Build a complete Grok or pipeline candidate without catch-all acceptance, execute and validate it, then evaluate it on all observations and the selected baseline evidence. For extend_layer the returned candidate itself must fullmatch every historical observation under the returned schema. For new_variant evaluate the returned candidate on new observations and the previous parser on the selected baseline evidence: a specialized variant need not parse historical variants because historical fallback preserves them. Correct every tool-reported failure before returning. Baseline selection is a hypothesis until independent verification, review and content classification; do not claim that a search result proves reuse.
```

После этого runner добавляет требование вернуть только JSON по `ResearchProposal.model_json_schema()`.

## Tools

Research получает 15 focused tools: `locate_value`, `probe_format`, `try_parse`, все Grok/pipeline execute/validate/evaluate, `get_parser_baseline`, `get_parser_research`, `get_grok_pattern`, `search_grok_patterns` и `semantic_search_grok_patterns`. Разрешены только candidates из входного CandidateEvidence, без `list_parser_families`, semantic Family search, feedback, web и registry-wide исследования. Точная матрица: [tools.md](../tools.md).

Отсутствуют `save_grok_pattern` и любой tool сохранения Family. Глобальные Grok definitions сохраняются позже через `registry.save` вместе с принятой ревизией.

## Детерминированная validation ответа

Pydantic проверяет структуру ResearchProposal. Затем `proposal_issues` проверяет:

- semantic/output specification через `SpecificationActivity.analysis_issues`;
- наличие baseline для `extend_layer/new_variant` — `research_baseline_required`;
- совпадение decision family/revision с reference — `research_baseline_decision_mismatch`;
- существование точной ревизии в SQLite — `research_baseline_not_found`;
- запрет baseline у `new_family` — `research_new_family_baseline_forbidden`;
- дословное совпадение первой candidate observation с исходной RAW — `research_raw_mismatch`.

При issues финальный JSON отклоняется, и модель получает до трёх response attempts для исправления без повторного открытого исследования. Общие лимиты: recursion 30, три response attempts, Temporal retry по настройкам workflow, не более восьми model invocations на весь основной workflow.

## Продолжение workflow

Actionable proposal заменяет `specification.run` и `construction.run` только на текущей итерации:

```text
research.run
→ registry.baseline, если proposal содержит reference
→ verification.run с coverage выбранного evidence
→ review.run
→ decision.classify по фактическому diff
→ revision.run
→ registry.save
→ acceptance.create
```

Unknown сразу направляется в `acceptance.unknown` без создания ревизии.

Если verification/review отклоняет parser, следующая итерация использует обычный `construction.run` с предыдущим candidate/verification/review. Повторный research выполняется только при issues владельца analysis/candidate_selection после новой интерпретации и повторной оценки кандидатов. Specification issues используют обычный `specification.run`, затем construction.
