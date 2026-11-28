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
    coverage: CoverageReport | None = None,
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

Для исходного RAW вычисляется CoverageReport. При создании каждое observed required/optional значение должно совпасть с same-named materialized record field. Для reuse и наследуемого variant/extension дополнительно допустимы заранее проверенные [CoverageBinding](03a-coverage.md): exact/contains/decomposes заново применяются к фактическому record. Verification нового candidate получает CoverageReport выбранного baseline через optional `coverage`.

Перед применением inherited bindings отбрасываются только те, у которых не все target fields существуют в новой schema. Это удаляет stale aliases после переименования. Оставшиеся bindings заново проходят value/required checks; если observed value осталось без binding, применяется обычное direct same-name правило. `evaluation["ok"]` пересчитывается после coverage; исходный parser ok не может перекрыть coverage failure.

### Дополнительные инварианты

- required — в каждом observation;
- optional — хотя бы в одном observation, но не обязательно в каждом;
- static values стабильны;
- expected captures совпадают;
- residual пуст;
- baseline независимо исполняется на собственных observations/schema/constraints;
- baseline kind обязан совпадать.

## `verification.reuse`

```python
reuse(
    observation: RawObservation,
    analysis: InitialInterpretation,
    reference: CandidateReference,
    coverage: CoverageReport | None = None,
) -> ReviewRequest
```

Reuse имеет собственный детерминированный путь:

1. Загрузить точную ревизию.
2. Восстановить parser, specification и descriptions.
3. Создать Observation из нового RAW. Expected captures не строятся по временным proposed_name: observed coverage является отдельным контрактом и поддерживает bindings.
4. Заново исполнить parser и проверить output contract.
5. Применить `coverage.bindings`, если workflow передал CoverageReport выбранного CandidateEvidence; direct same-name coverage сохраняется.
6. Записать новый CoverageReport внутрь `VerificationReport.candidate[].coverage` и вернуть ReviewRequest(reuse=true).

Сохранённый старый VerificationReport не подменяет проверку нового RAW. При rejected/false binding verification.ok=false, и reviewer не может принять reuse.

## Независимый review

`ReviewActivity` создаёт отдельный ReAct agent без истории конструктора. Вход — полный ReviewRequest. У reviewer 11 focused read/execute/evaluate tools, recursion_limit=12 и нет save/web/search tools.

### Фактический системный промпт

```text
Independently review a parser result or a proposed reuse. You did not construct the candidate. Find missing observed semantics, false reuse, catch-all coverage gaps, incorrect static/dynamic classification, unsupported values, optional-field mistakes and baseline regressions. Coverage bindings are evidence claims, not proof: verify their relation against actual values and observed/stored meanings. Different names are acceptable; value-only or ambiguous mappings are not. Only confidence=observed values with required_output/optional_output require deterministic coverage; hypothesis/inferred values remain uncertainties and are not missing-coverage proof by themselves. Baseline observations are historical regression evidence and are expected to differ from the current RAW; never reject solely because baseline and current observations are not identical. Parser scope is exact syntax extraction, not normalization: do not require derived fields, arithmetic relations or semantic consistency gates that are unnecessary for parsing the observed record. Use only the supplied request and the focused read/execution tools to reproduce claims. Do not perform open-ended research, registry exploration or web search. Re-execute the supplied candidate at most once, then return the review with the evidence already available. Never trust prose or search scores. You cannot override a deterministic verification failure and cannot save anything. accepted=true is allowed only when verification.ok=true and every confidence=observed required_output/optional_output value is covered. If rejected, assign every issue to analysis, specification, parser or candidate_selection and provide concrete evidence. Return unknown rather than guessing when evidence is insufficient.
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

Особый порядок rejected alias reuse: если перепроверенный VerificationReport содержит binding, чьё observed_name отсутствует в старой record_schema, workflow сначала вызывает specification.run с прежней specification и review, затем обнуляет previous candidate/verification и только потом вызывает construction. Это предотвращает поздний отдельный specification repair после первого construction и сохраняет budget для финального review. Прямые same-named значения и отсутствие bindings такого вызова не инициируют.

После accepted нового кандидата `decision.classify` вычисляет окончательный extend_layer/new_variant/new_family по diff. После accepted reuse acceptance записывает evidence ledger. При исчерпании лимитов ревизия не создаётся.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
