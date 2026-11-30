# 4. Выбор решения — `decision.run`

Код: `src/parser_agent/activities/decision.py`.

## Назначение

Детерминированно выбрать предварительную ветку по интерпретации и фактическим результатам существующих парсеров. LLM и tools на этом этапе не используются. Перед decision workflow при необходимости вызывает [coverage.bind](03a-coverage.md).

Этап не выбирает baseline по static-token similarity или highest semantic score. Если доступных доказательств недостаточно для ясной ветки, возвращается внутренний `kind=research`, после которого [ReAct research](04a-research.md) исследует кандидатов и возвращает структурированный proposal.

## Вход и выход

```python
DecisionActivity().run(
    observation: RawObservation,
    interpretation: InitialInterpretation,
    evidence: list[CandidateEvidence],
) -> ResearchDecision
```

## Точный порядок правил

### 1. Несколько matched Family → `unknown`

Если `item.matched=true` более чем у одной Family, возвращается `unknown` с причиной `Multiple families accepted the same record; manual disambiguation is required`. Совпадение нескольких ревизий одной Family не считается ambiguous.

### 2. Есть matched → `reuse`

Выбираются family_id/revision первого matched evidence. Workflow выполняет `verification.reuse`, independent review и только затем `acceptance.reuse`.

### 3. Нет evidence → `new_family`

Пустой список evidence означает отсутствие кандидатов. Возвращается `new_family` без baseline, uncertainties не проверяются.

### 4. Доказанный grammar + required-contract conflict → `new_variant`

Для одного кандидата проверяются одновременно:

- `parser_result.ok=true`;
- пустые `validation_issues`;
- непустой `coverage.covered_fields`;
- все coverage issues имеют код `required_output_contract_mismatch`.

При успехе возвращается `new_variant` с baseline. Unrelated uncertainties не блокируют это доказанное правило. Дополнительные coverage codes его отключают.

### 5. Один кандидат без uncertainties

Для одного кандидата при пустом `interpretation.uncertainties` применяются последовательно:

1. Точное совпадение `candidate.family_id` с одним из `interpretation.identifiers` → `new_variant` с baseline.
2. Непустые captures или `failed_layer` → `extend_layer` с baseline.
3. Ни captures, ни failed_layer → `new_family` без baseline.

### 6. Остальные несовпадения → `research`

Несколько несовпавших кандидатов, uncertainties, partial captures без ясной одиночной ветки и другие неоднозначные случаи возвращают:

```json
{
  "kind": "research",
  "family_id": null,
  "revision": null,
  "baseline": null,
  "reason": "Existing candidates require ReAct baseline and grammar research"
}
```

`research` не является терминальным статусом и не передаётся в acceptance. Workflow вызывает `research.run`, после чего использует decision из ResearchProposal.

## Таблица последствий

| Kind | family/revision | baseline | Следующий этап |
|---|---|---|---|
| `reuse` | Выбранной ревизии | null | `verification.reuse` → review → `acceptance.reuse` |
| `unknown` | null | null | `acceptance.unknown` |
| `research` | null | null | `research.run` |
| `new_family` | null | null | `specification.run` |
| `new_variant` | Существующей Family | CandidateReference | `registry.baseline` → specification |
| `extend_layer` | Существующей Family | CandidateReference | `registry.baseline` → specification |

## Rejected reuse и окончательный diff

`decision.from_reuse_review` превращает отклонённый reviewer reuse в предварительный `extend_layer` с baseline. Это ещё не окончательная классификация.

После успешного construction или ResearchProposal, verification и review `decision.classify` вызывает `classify_change`. Одно изменённое Grok definition, один layer или одна pipeline stage при неизменных schema/constraints дают `extend_layer`; более широкий diff или schema/constraints changes дают `new_variant`; без baseline — `new_family`.

## Наблюдение

Workflow записывает предварительный kind в `WorkflowProgress.decision`. CLI показывает его при следующем изменении прогресса. Reason доступен в Temporal history.
