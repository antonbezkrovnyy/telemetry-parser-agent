# 5. Загрузка baseline — `registry.baseline`

Код: `src/parser_agent/activities/registry.py`.

## Назначение

Получить неизменяемую прежнюю ревизию для `extend_layer` или `new_variant`. Baseline нужен двум потребителям:

- конструктору — как исходная грамматика и доказательства;
- независимой проверке — как регрессионный эталон.

## Вход и выход

```python
RegistryActivity(registry).baseline(
    reference: CandidateReference,
) -> ParserBaseline
```

Reference содержит точные family_id и revision, выбранные `decision.run` или ReAct `research.run`.

## Чтение и преобразование

1. Вызывается `registry.get(family_id, revision)`.
2. Если записи нет, выбрасывается `StageFailure(code=baseline_not_found)` с сериализованным reference в evidence.
3. `record["parser"]` валидируется как `ParserDefinition`.
4. Формируется новый `ParserBaseline`:

| Baseline | Источник |
|---|---|
| `kind` | `parser.kind` |
| `require_backward_compatibility` | `true` только для extend_layer; для new_variant false |
| `layers` | `parser.layers` |
| `patterns` | Список GrokPattern преобразуется в `name → definition` |
| `stages` | `parser.stages` |
| `record_schema` | Сохранённая схема ревизии |
| `observations` | Для extend_layer `baseline_evidence(include_history=true)` объединяет всю историю Family; для new_variant только evidence выбранной ревизии; при >100 сохраняется равномерная выборка с первой и последней |
| `constraints` | `parser.constraints` |

Expected captures прежних исследований не сохраняются и потому в baseline observations пусты. Для extend_layer verification и model-facing evaluate tools исполняют новый candidate на всей истории с его schema/constraints. Для new_variant прежний parser исполняется только на evidence выбранной ревизии, а candidate — на новых observations: специализированные ревизии совместно покрывают corpus через historical fallback.

## Побочные эффекты

Только чтение SQLite. Ни parser, ни исходная ревизия не изменяются. LLM и embeddings не вызываются.

## Ошибки

- Отсутствие записи → `baseline_not_found`;
- несовместимый сохранённый parser/schema → ValidationError или другое исключение;
- Temporal повторяет activity максимум три раза.

## Дальнейший путь

Полученный объект передаётся в каждую итерацию `construction.run` и `verification.run`. При корректировках baseline не меняется. Ветки `reuse`, `unknown`, `new_family` этот этап не выполняют.

## Полный реальный пример

В этой цепочке baseline не вызывался из-за new_family. Все фактические результаты: [Cisco ASA по этапам](../example-asa.md).
