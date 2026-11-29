# 3a. Семантическая привязка coverage — `coverage.bind`

Код: `src/parser_agent/activities/coverage.py`, `src/parser_agent/evaluation.py`.

## Назначение

Отделить смысл поля от произвольного capture-safe имени, которое analysis присваивает заново при каждом запуске. Например, observed `access_decision=denied` может быть связано с materialized `action=denied`, если смысл и фактическое значение подтверждены. Жёсткого глобального словаря aliases нет.

Activity не исправляет несовпавший parser и не заменяет отсутствующий capture. Оно разрешает только доказанное расхождение имён или явное представление составного observed value отдельными record fields.

## Место в workflow

```text
execution.run
  → coverage.bind, только если parser_result.ok=true,
    validation_issues=[] и coverage.ok=false
  → decision.run
```

Пустой evidence список и успешный direct coverage пропускают activity. При parser failure или validation issues binding запрещён: такой кандидат должен идти по обычной ветке correction/unknown, а не маскироваться alias.

## Вход и выход

```python
CoverageActivity(model, registry).bind(
    observation: RawObservation,
    interpretation: InitialInterpretation,
    evidence: CandidateEvidence,
) -> CandidateEvidence
```

Принимается один кандидат, а не весь CandidateSet. Registry читает точную `family_id/revision`, parser, constraints и record_schema. Если сохранённый coverage уже успешен, вход возвращается без LLM. На одну evaluation workflow выбирает не более двух кандидатов с наибольшими scores: это ограничивает расход общего model budget при росте реестра. Остальные кандидаты проходят обычный decision без искусственных bindings.

Выход сохраняет исходные parser_result, record и candidate, но заново вычисляет:

- `coverage` с bindings, covered_fields и issues;
- `matched = parser_result.ok and not validation_issues and coverage.ok`;
- `issues = validation_issues + coverage issue messages`.

Изолированный запуск использует имена аргументов `observation`, `interpretation`, `evidence`.

## Что получает модель

System prompt:

```text
Resolve observed-value coverage bindings for exactly one already executed parser candidate. Different proposed and stored field names are acceptable only when the observed meaning and stored field semantics justify the mapping. Never bind by value alone, especially when values repeat. Use only the supplied candidate and focused read/execution tools; no web, save, feedback or open search. Do not change the parser, schema, required flags or observed values and do not decide acceptance. Return bindings only for values that did not already match a same-named field exactly. Each observed value and each record field may occur in at most one binding. Use exact for one equal materialized value, contains for one explicitly justified component of a composite observed value, and decomposes for at least two distinct materialized components. Omit any mapping that cannot be proven; an incomplete plan is safer than a guessed binding. The runner checks actual values and rejects undeclared, duplicate, optional-for-required and value-mismatched bindings.
```

HumanMessage — один JSON с полями:

| Поле | Содержимое |
|---|---|
| `observation` | Исходный RAW и SourceConfig. |
| `observed_values` | Только observed required/optional values со значением, именем, meaning, requirement и offsets. |
| `candidate` | Точная ссылка на исполненную ревизию. |
| `parser` | ParserDefinition для воспроизведения результата. |
| `record_schema` | Схема именно этой ревизии. |
| `parser_result` | ok/captures/residual/error/failed_layer; объёмный trace исключён. |
| `record` | Materialized record без дублирующего `raw`. |
| `coverage` | Результат прямой name/value проверки до binding. |

Полная InitialInterpretation, другие кандидаты, specification/construction/review history и прошлые workflow сюда не передаются. При необходимости модель читает точную сохранённую спецификацию через focused tool.

## Tools

Ровно восемь: `locate_value`, `execute_grok`, `execute_grok_parser`, `validate_grok_result`, `execute_pipeline_parser`, `validate_pipeline_result`, `get_parser_family`, `get_parser_research`.

Нет web, semantic/list search, save_grok_pattern, report_feedback или сохранения Family. Recursion limit — общие 30 ReAct steps; невалидный финальный JSON имеет три попытки. Semantic validator возвращает модели ошибки предложенных bindings, не требуя выдумывать связь для каждого непокрытого значения.

## CoverageBindingPlan

```json
{
  "bindings": [
    {
      "observed_name": "access_decision",
      "record_fields": ["action"],
      "relation": "exact",
      "reason": "Both fields denote the access-control decision"
    }
  ]
}
```

- `observed_name` — capture-safe имя существующего ObservedValue;
- `record_fields` — имена полей сохранённой record_schema;
- `relation` — проверяемое отношение;
- `reason` — обязательное смысловое обоснование для reviewer, не заменяет вычисление.

Пустой `bindings` штатно означает, что безопасная связь не доказана. Это не исключение и не Temporal retry.

## Детерминированная проверка

До применения плана `assess_coverage` заново материализует record из фактического ParserResult.

- **Без binding:** прежнее правило — same-named field должен существовать, иметь подходящий required flag и точно равняться observed value.
- **`exact`:** ровно одно record field; его materialized value равно observed value.
- **`contains`:** ровно одно record field; его непустое materialized value является компонентом составного observed value. Явное relation не доказывает смысл автоматически: его проверяет independent review.
- **`decomposes`:** минимум два record fields; каждое непустое materialized value присутствует в составном observed value. Одинаковые actual values для нескольких компонентов отклоняются как `binding_ambiguous_values`.

Дополнительные инварианты:

- одно observed name и одно record field нельзя использовать в нескольких bindings;
- поле, уже доказавшее другое observed value, не переиспользуется;
- неизвестные observed/record names и bindings к free_text/unknown запрещены;
- required observed value нельзя привязать к optional record field;
- same-named direct exact match не нуждается в binding; избыточная связь отклоняется;
- любой mismatch оставляет `coverage.ok=false` и `matched=false`.

Список `covered_fields` содержит фактические record field names, например `action`, а не временный analysis alias `access_decision`.

## Повторная проверка и сохранение доказательств

При выборе reuse workflow передаёт CoverageReport выбранного CandidateEvidence в `verification.reuse`. Тот заново исполняет parser на новом RAW и применяет `coverage.bindings` через `evaluate_candidate`. Поэтому первичный успех binding нельзя подменить сохранённым старым VerificationReport.

Reviewer получает перепроверенный `candidate[].coverage.bindings` внутри ReviewRequest. Он обязан проверить смысл и relation; runner запрещает accepted при `verification.ok=false`. При accepted reuse весь новый VerificationReport, включая bindings, попадает в `parser_evidence.coverage_json`.

## Побочные эффекты и наблюдение

Activity читает SQLite и вызывает LLM, но ничего не сохраняет. Каждый вызов входит в общий лимит восьми model activity invocations workflow. При включённом Phoenix создаются обычные CHAIN/LLM/TOOL spans и фактические token usage; отсутствие usage не заменяется нулём.
