# 3. Исполнение кандидатов — `execution.run`

Код: `src/parser_agent/activities/execution.py`, `evaluation.py`.

## Назначение

Проверить каждую найденную ревизию фактическим полным разбором исходной записи. Это главный переход от поисковой гипотезы к доказательству совпадения.

## Вход и выход

```python
ExecutionActivity(registry).run(
    observation: RawObservation,
    interpretation: InitialInterpretation,
    candidates: CandidateSet,
) -> list[CandidateEvidence]
```

Для каждого результата сохраняются ссылка, matched, полный ParserResult и issues. Порядок соответствует порядку candidates.

## Алгоритм на кандидата

1. `registry.get(family_id, revision)` читает точную строку.
2. Если записи нет, кандидат silently пропускается.
3. `record["parser"]` валидируется как `ParserDefinition`.
4. Каждый dict схемы явно превращается в `RecordField`.
5. `assess_candidate` исполняет parser на `observation.raw`.
6. Результат проверяется `grok.validate_result` для обоих kind.
7. Вычисляется CoverageReport по observed values интерпретации.
8. Materialized record содержит captures, RAW и static equals.
9. `matched = result.ok and validation["ok"] and coverage.ok`.

## Grok

`ParserDefinition.patterns` преобразуется в `dict name→definition`. `grok.execute_parser` исполняет layers и возвращает ParserResult. Неизвестные паттерны, неверный source, no_match и residual приводят к `ok=false`, а не к исключению activity.

## Pipeline

`pipeline.execute_pipeline` исполняет stages. Source-связи, collision, кодеки и residual отражаются в ParserResult.

## Проверка результата

Независимо от kind проверяются:

- `parser_result.ok`;
- обязательные captures, кроме специальных полей `raw` и `residual`;
- integer-подобные типы;
- IP/IPv4-подобные типы;
- диапазоны `pri=0..191` и портов `0..65535`;
- `equals`, `allowed_when`, `required_when`;
- пустой residual.

`CandidateEvidence.validation_issues` содержит только parser/schema/constraints/residual ошибки. `issues` объединяет их с coverage messages. Разделение не даёт coverage.bind маскировать parser failure. Само наличие captures при неуспехе важно для последующего `extend_layer`.

Если parser и validation успешны, но coverage неуспешен, workflow вызывает [coverage.bind](03a-coverage.md) до decision.

## Побочные эффекты и повторы

Только чтение SQLite и локальные вычисления. LLM и embeddings не вызываются. Ошибки сериализации сохранённой записи и неожиданные исключения приводят к Temporal retry. Обычный parser mismatch является штатным результатом и не вызывает retry.

## Что доказывает matched

`matched=true` означает, что ревизия приняла RAW, прошла схему/constraints и покрыла все observed required/optional values. Это не доказывает корректность на всех возможных вариантах Family, поэтому перед reuse дополнительно выполняются verification.reuse и independent review.

## Наблюдение

В worker-логе видны старт и завершение всего этапа. Детальные captures и RAW в технический лог не пишутся; полный список `CandidateEvidence` доступен как результат activity в Temporal history.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
