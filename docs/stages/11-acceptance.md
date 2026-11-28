# 11. Формирование результата — `acceptance.*`

Код: `src/parser_agent/activities/acceptance.py`.

## Назначение

Сформировать единый публичный `ResearchOutcome` для трёх завершений: reuse, создание ревизии и unknown. Acceptance не изменяет parser и не вызывает модель.

## Общее преобразование Response

Для reuse/create:

1. `record["specification"]` валидируется как `SemanticSpecification`.
2. `record["parser"]` валидируется как `ParserDefinition`.
3. Создаётся `Response(**specification.model_dump(), parser=parser)`.

Таким образом сохранённая спецификация возвращается целиком, включая structure, strategy, record_schema, features и pitfalls.

## `acceptance.reuse`

### Вход

`CandidateReference` и `ReviewRequest` после успешных verification.reuse и independent review.

### Алгоритм

1. Повторно читается точная ревизия из реестра.
2. Если она отсутствует — `StageFailure(code=revision_not_found)`.
3. Формируется Response.
4. Response сохраняется в `research_results`.
5. Новый RAW и VerificationReport записываются в `parser_evidence` по `(family_id, revision, raw_hash)`.
6. Возвращается:

```text
status=reused
response=<сохранённый Response>
family_id/revision=<выбранная ревизия>
research_id=<id результата исследования>
```

Новая parser revision не создаётся. Спецификация и конструирование повторно не вызываются. Старая ревизия не мутирует, а evidence ledger пополняется каждым принятым reuse.

## `acceptance.create`

### Вход

`StoredRevision`, полученный из `registry.save`.

### Алгоритм

1. Response создаётся из `StoredRevision.content`.
2. Response сохраняется в `research_results`.
3. Каждая исходная evidence ревизии записывается в `parser_evidence` с research_id и VerificationReport.
4. Возвращается status=`created`, family/revision/research_id.

Даже `StoredRevision.status=unchanged` превращается в `created`: этот статус обозначает результат исследования workflow, а не факт нового INSERT.

## `acceptance.unknown`

### Вход

RawObservation, InitialInterpretation и ResearchDecision.

### Алгоритм

Формируется evidence:

```python
[observation.raw, decision.reason, *interpretation.uncertainties]
```

Затем записывается feedback:

- stage=`decision`;
- category=`insufficient_evidence`;
- summary=`decision.reason`;
- operation_id=`<workflow_run_id>:feedback`.

Возвращается только:

```text
status=unknown
reason=decision.reason
```

Response, family/revision и research_id равны null. Parser revision и research result не создаются.

## Идемпотентность результатов

Для reuse/create operation_id = `<workflow_run_id>:research`.

При повторе acceptance в рамках того же workflow run:

- существующий id возвращается повторно;
- если по тому же operation_id сохранён другой Response, выбрасывается `ValueError("research_operation_exists_with_different_content")`;
- дубликат строки не создаётся.

Для другого запуска с новым run id создаётся отдельный research result, включая повторный reuse той же записи.

Unknown feedback аналогично идемпотентен по `<workflow_run_id>:feedback`. Метод реестра при существующем operation_id возвращает прежний id без проверки изменившегося содержимого.

## Ошибки и повторы

- Отсутствие reuse revision → StageFailure;
- ошибки валидации сохранённого content → исключение activity;
- SQLite ошибки → исключение;
- Temporal может повторить activity три раза; operation_id предотвращает дубли.

## Наблюдение

Worker логирует конкретное имя `acceptance.reuse/create/unknown`. После успеха workflow устанавливает `current_stage=completed`; CLI логирует итоговый status и выводит ResearchOutcome JSON.

## Полный реальный пример

Все фактические результаты цепочки и их поля: [Cisco ASA по этапам](../example-asa.md).
