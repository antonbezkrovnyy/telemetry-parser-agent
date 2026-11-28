# 8. Проверка кандидата и reuse — `verification.*`, `review.run`

## `verification.run`

### Вход

```python
run(
    observation: RawObservation,
    analysis: InitialInterpretation,
    candidate: ParserCandidate,
    specification: SemanticSpecification,
    baseline: ParserBaseline | None = None,
) -> VerificationReport
```

### Предварительные проверки

До observations:

- dynamic source ∈ structure.paths;
- каждое observed required/optional value объявлено;
- required_output имеет required=true;
- Grok definitions и positive/negative examples проходят validate_patterns;
- существующие Grok names не конфликтуют по definition.

### Исполнение и materialized record

Для каждого Observation parser заново исполняется. Каждый результат содержит captures, residual, failed_layer, issues и `record`.

Record материализует:

- captures;
- исходный raw;
- static equals, даже если static literal не является capture.

Dynamic-поле без capture и static без capture/equals являются ошибками. Captures, не объявленные в schema, допустимы только как source следующего слоя/стадии.

### Coverage

Для исходного RAW вычисляется CoverageReport. Каждое observed required/optional значение должно совпасть с materialized record. `evaluation["ok"]` пересчитывается после coverage; исходный parser ok не может перекрыть coverage failure.

### Дополнительные инварианты

- required — в каждом observation;
- optional — хотя бы в одном observation, но не обязательно в каждом;
- static values стабильны;
- expected captures совпадают;
- residual пуст;
- baseline независимо исполняется на собственных observations/schema/constraints;
- baseline kind обязан совпадать.

## `verification.reuse`

Reuse имеет собственный детерминированный путь:

1. Загрузить точную ревизию.
2. Восстановить parser, specification и descriptions.
3. Создать Observation из нового RAW и expected observed values.
4. Исполнить и проверить coverage на новом RAW.
5. Вернуть ReviewRequest(reuse=true).

Сохранённый старый VerificationReport не подменяет проверку нового RAW.

## Независимый review

`ReviewActivity` создаёт отдельный ReAct agent без истории конструктора. Вход — полный ReviewRequest. У reviewer 11 focused read/execute/evaluate tools, recursion_limit=12 и нет save/web/search tools.

### Фактический системный промпт

```text
Independently review a parser result or a proposed reuse. You did not construct the candidate. Find missing observed semantics, false reuse, catch-all coverage gaps, incorrect static/dynamic classification, unsupported values, optional-field mistakes and baseline regressions. Use only the supplied request and the focused read/execution tools to reproduce claims. Do not perform open-ended research, registry exploration or web search. Re-execute the supplied candidate at most once, then return the review with the evidence already available. Never trust prose or search scores. You cannot override a deterministic verification failure and cannot save anything. accepted=true is allowed only when verification.ok=true and every observed value is covered. If rejected, assign every issue to analysis, specification, parser or candidate_selection and provide concrete evidence. Return unknown rather than guessing when evidence is insufficient.
```

### Runner review

Отклоняются:

- accepted=true при verification.ok=false;
- accepted=true с issues;
- accepted=false без issues.

### Маршрутизация

- analysis/candidate_selection → interpretation → search/execution/decision;
- specification → specification;
- parser → construction.

После accepted нового кандидата `decision.classify` вычисляет окончательный extend_layer/new_variant/new_family по diff. После accepted reuse acceptance записывает evidence ledger. При исчерпании лимитов ревизия не создаётся.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
